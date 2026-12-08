"""Read-only daily ETF flows computed from exchange shares and same-day unit NAV."""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from collections import OrderedDict
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from itertools import pairwise
from statistics import mean
from threading import Lock

import httpx

from . import market_thermometer, public_network
from .market.clock import MARKET_TZ
from .market.sensor_args import EtfShareFlowArgs
from .market.swr_cache import AsyncSWRCache
from .market.tencent_provider import _SINA_KLINE_URL
from .source_urls import public_source_url, redact_source_text

BULLISH_TAG = "缩量期价格回落但份额连续净申购（底背离）"
BEARISH_TAG = "价格冲高但份额连续净赎回（顶背离）"

_SSE_API = "https://query.sse.com.cn/commonQuery.do"
_SSE_PAGE = "https://www.sse.com.cn/market/funddata/volumn/etfvolumn/"
_SZSE_API = "https://fund.szse.cn/api/report/ShowReport/data"
_SZSE_PAGE = "https://fund.szse.cn/"
_NAV_API = "https://api.fund.eastmoney.com/f10/lsjz"
_NAV_PAGE = "https://fundf10.eastmoney.com/jjjz_{symbol}.html"
_NAV_TREND = "https://fund.eastmoney.com/pingzhongdata/{symbol}.js"
_KLINE_API = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
_USER_AGENT = "Mozilla/5.0"
_NAV_SOURCE = "天天基金历史净值"
# F10 reports yield per 100/10,000 units for exchange-traded money funds.
_MONEY_FUNDS = {
    "511620",
    "511650",
    "511660",
    "511670",
    "511680",
    "511690",
    "511700",
    "511760",
    "511770",
    "511800",
    "511810",
    "511820",
    "511830",
    "511850",
    "511860",
    "511880",
    "511890",
    "511900",
    "511910",
    "511920",
    "511930",
    "511960",
    "511970",
    "511980",
    "511990",
    "159001",
    "159003",
    "159005",
}
_PREVIEW_TTL = 900
_CACHE_LIMIT = 96
_RESULT_CHAR_LIMIT = 115_000
_SOURCE_BATCH_SECONDS = 4.0
_HISTORY_HEAD_START_SECONDS = 0.05
_CACHE: OrderedDict[tuple, tuple[float, object]] = OrderedDict()
_CACHE_LOCK = Lock()
_RESULT_CACHE = AsyncSWRCache()
_PUBLIC_ASYNC_CLIENT = public_network.async_client


def _cache(key: tuple, value, ttl=_PREVIEW_TTL):
    with _CACHE_LOCK:
        _CACHE[key] = (time.monotonic() + ttl, deepcopy(value))
        _CACHE.move_to_end(key)
        if len(_CACHE) > _CACHE_LIMIT:
            _CACHE.popitem(last=False)


def peek_cached_flow_summary() -> dict[str, dict]:
    """Return current per-symbol previews without making a network request."""
    with _CACHE_LOCK:
        now = time.monotonic()
        return {
            key[1]: deepcopy(value)
            for key, (expires, value) in _CACHE.items()
            if key[0] == "latest" and now < expires
        }


def _day(raw) -> str | None:
    if not isinstance(raw, str):
        return None
    try:
        return date.fromisoformat(raw[:10]).isoformat()
    except ValueError:
        return None


def _positive(raw) -> Decimal | None:
    try:
        value = Decimal(str(raw).replace(",", ""))
    except InvalidOperation:
        return None
    return value if value.is_finite() and 0 < value < 10**16 else None


def _volume(raw) -> float | None:
    try:
        value = float(raw)
    except (ValueError, TypeError):
        return None
    return value if math.isfinite(value) and 0 <= value < 10**16 else None


def _shares(raw) -> Decimal | None:
    # Both exchange reports express shares outstanding in units of 10,000.
    value = _positive(raw)
    return value * 10000 if value is not None else None


async def _get(client, slots, url, referer, params=None, *, cap=1_500_000) -> bytes:
    async with (
        slots,
        asyncio.timeout(2.75),
        client.stream("GET", url, headers={"Referer": referer}, params=params) as response,
    ):
        response.raise_for_status()
        body = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=65536):
            if len(body) + len(chunk) > cap:
                raise ValueError("response_too_large")
            body.extend(chunk)
    return bytes(body)


async def _read_json(client, slots, url, referer, params) -> dict | list | None:
    try:
        payload = json.loads(await _get(client, slots, url, referer, params))
        return payload if isinstance(payload, (dict, list)) else None
    except (httpx.HTTPError, ValueError, TimeoutError):
        return None


async def _gather_bounded(coroutines, seconds, fallback):
    tasks = [asyncio.create_task(coroutine) for coroutine in coroutines]
    if not tasks:
        return []
    try:
        done, _ = await asyncio.wait(tasks, timeout=seconds)
        return [task.result() if task in done else fallback for task in tasks]
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _nav_history(client, slots, symbol, start, end, depth):
    page_url = _NAV_PAGE.format(symbol=symbol)

    async def page(index):
        payload = await _read_json(
            client,
            slots,
            _NAV_API,
            page_url,
            {"fundCode": symbol, "pageIndex": index, "pageSize": 20, "startDate": start, "endDate": end},
        )
        if not isinstance(payload, dict):
            return [], None
        data = payload.get("Data")
        rows = data.get("LSJZList") if isinstance(data, dict) else None
        return rows if isinstance(rows, list) else [], payload.get("TotalCount")

    first, total = await page(1)
    try:
        count = min(depth, int(total))
    except (ValueError, TypeError):
        count = min(depth, len(first))
    pages = math.ceil(count / len(first)) if first else 0
    extra = await asyncio.gather(*(page(index) for index in range(2, min(15, pages) + 1)))
    results = {}
    for rows in [first, *(rows for rows, _ in extra)]:
        for row in rows:
            if not isinstance(row, dict):
                continue
            day, nav = _day(row.get("FSRQ")), _positive(row.get("DWJZ"))
            if day and start <= day <= end and nav is not None:
                results[day] = nav

    if results and all(rows for rows, _ in extra):
        return results
    # The fund profile exposes the actual unit NAV series as a JSON array.
    # Parse only the array as data and keep already verified observations.
    try:
        body = await _get(client, slots, _NAV_TREND.format(symbol=symbol), page_url, cap=2_000_000)
        match = re.search(rb"\bData_netWorthTrend\s*=\s*(\[.*?\])\s*;", body, flags=re.DOTALL)
        history = json.loads(match.group(1)) if match else []
        for row in history:
            if not isinstance(row, dict):
                continue
            timestamp = row.get("x")
            if type(timestamp) not in (int, float) or not 0 < timestamp < 5 * 10**12:
                continue
            day = datetime.fromtimestamp(timestamp / 1000, MARKET_TZ).date().isoformat()
            nav = _positive(row.get("y"))
            if start <= day <= end and nav is not None:
                results.setdefault(day, nav)
    except (httpx.HTTPError, ValueError, TimeoutError):
        pass
    return results


async def _price_history(client, slots, symbol, start, end, depth):
    market = "0" if symbol.startswith("15") else "1"
    payload = await _read_json(
        client,
        slots,
        _KLINE_API,
        "https://quote.eastmoney.com/",
        {
            "secid": f"{market}.{symbol}",
            "klt": 101,
            "fqt": 0,
            "beg": start.replace("-", ""),
            "end": end.replace("-", ""),
            "lmt": depth,
            "fields1": "f57,f58",
            "fields2": "f51,f52,f53,f54,f55,f56",
        },
    )
    block = payload.get("data") if isinstance(payload, dict) else None
    prices = {}
    if isinstance(block, dict) and block.get("code") == symbol:
        for row in block.get("klines") or []:
            cells = row.split(",") if isinstance(row, str) else []
            if len(cells) < 6:
                continue
            day, close = _day(cells[0]), _positive(cells[2])
            if day and start <= day <= end and close is not None:
                prices[day] = (float(close), _volume(cells[5]))
    if prices:
        return prices
    prefix = "sz" if market == "0" else "sh"
    fallback = await _read_json(
        client,
        slots,
        _SINA_KLINE_URL,
        "https://finance.sina.com.cn/",
        {"symbol": prefix + symbol, "scale": 240, "ma": "no", "datalen": min(1023, depth + 60)},
    )
    for row in fallback if isinstance(fallback, list) else ():
        if not isinstance(row, dict):
            continue
        day, close = _day(row.get("day")), _positive(row.get("close"))
        if day and start <= day <= end and close is not None:
            prices[day] = (float(close), _volume(row.get("volume")))
    return prices


async def _sse_shares(client, slots, days, symbols):
    async def daily(day):
        payload = await _read_json(
            client,
            slots,
            _SSE_API,
            _SSE_PAGE,
            {
                "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
                "STAT_DATE": day,
                "isPagination": "true",
                "pageHelp.pageSize": 10000,
                "pageHelp.pageNo": 1,
                "pageHelp.beginPage": 1,
                "pageHelp.endPage": 1,
            },
        )
        rows = payload.get("result") if isinstance(payload, dict) else None
        result = {}
        for row in rows if isinstance(rows, list) else ():
            if not isinstance(row, dict) or _day(row.get("STAT_DATE")) != day:
                continue
            symbol = row.get("SEC_CODE")
            if isinstance(symbol, str) and symbol in symbols:
                shares = _shares(row.get("TOT_VOL"))
                if shares is not None:
                    result[symbol] = (shares, row.get("SEC_NAME"))
        return result

    result = {symbol: {} for symbol in symbols}
    responses = await _gather_bounded((daily(day) for day in days), _SOURCE_BATCH_SECONDS, {})
    for day, rows in zip(days, responses, strict=True):
        for symbol, row in rows.items():
            result[symbol][day] = row
    return result


async def _szse_shares(client, slots, symbol, days):
    async def page(start, end, index):
        payload = await _read_json(
            client,
            slots,
            _SZSE_API,
            _SZSE_PAGE,
            {
                "SHOWTYPE": "JSON",
                "CATALOGID": "fund_jjgm",
                "TABKEY": "tab1",
                "txtDm": symbol,
                "txtStart": start,
                "txtEnd": end,
                "PAGENO": index,
            },
        )
        block = payload[0] if isinstance(payload, list) and payload else {}
        if not isinstance(block, dict):
            return [], 0
        metadata = block.get("metadata")
        pages = metadata.get("pagecount", 1) if isinstance(metadata, dict) else 1
        rows = block.get("data")
        try:
            return rows if isinstance(rows, list) else [], max(1, min(15, int(pages)))
        except (ValueError, TypeError):
            return [], 0

    async def window(start, end):
        first, pages = await page(start, end, 1)
        extra = await asyncio.gather(*(page(start, end, index) for index in range(2, pages + 1)))
        return [*first, *(row for rows, _ in extra for row in rows)]

    if not days:
        return {}
    windows = [days[index : index + 80] for index in range(0, len(days), 80)]
    responses = await asyncio.gather(*(window(group[-1], group[0]) for group in windows))
    result = {}
    for rows in responses:
        for row in rows:
            if not isinstance(row, dict):
                continue
            row_code = row.get("fund_code") or row.get("fundCode")
            if row_code is not None and str(row_code).strip() != symbol:
                continue
            day = _day(row.get("size_date"))
            shares = _shares(row.get("current_size"))
            if day and days[-1] <= day <= days[0] and shares is not None:
                result[day] = (shares, None)
    return result


def _price_metrics(prices, day):
    now = prices.get(day)
    if now is None:
        return None, None, None, None
    earlier = [value for date_key, value in sorted(prices.items()) if date_key < day]
    close, volume = now
    change_1d = 100 * (close / earlier[-1][0] - 1) if earlier else None
    change_5d = 100 * (close / earlier[-5][0] - 1) if len(earlier) >= 5 else None
    drawdown = (
        100 * max(0, 1 - close / max(value[0] for value in earlier[-20:])) if len(earlier) >= 20 else None
    )
    volumes = [value[1] for value in earlier[-5:]]
    ratio = (
        volume / mean(volumes)
        if len(volumes) == 5 and volume is not None and all(v is not None and v > 0 for v in volumes)
        else None
    )
    return change_1d, change_5d, ratio, drawdown


def _divergence(rows, change_1d, change_5d, ratio, drawdown):
    last_two = [row["net_creation_shares"] for row in rows[-2:]]
    last_four = rows[-4:]
    latest_delta = last_two[-1] if last_two else 0
    cumulative = sum(row["net_creation_cny"] for row in last_four)
    pulling_back = (change_5d is not None and change_5d < 0) or (
        change_1d is not None and change_1d < 0 and drawdown is not None and drawdown >= 1.5
    )
    inflow = len(last_two) == 2 and all(change > 0 for change in last_two)
    inflow = inflow or (
        len(last_four) == 4
        and sum(row["net_creation_shares"] > 0 for row in last_four) >= 3
        and cumulative > 0
    )
    if latest_delta > 0 and pulling_back and (ratio is None or ratio < 1.05) and inflow:
        return "bullish_share_divergence", BULLISH_TAG
    rising = change_5d > 0 if change_5d is not None else change_1d is not None and change_1d > 0
    if latest_delta < 0 and rising and len(last_two) == 2 and last_two[0] < 0:
        return "bearish_redemption_divergence", BEARISH_TAG
    return None, None


def _flow_rows(symbol, name, shares, navs, prices, quote, start, end):
    if not navs:
        return [], "missing_nav_history"
    if len(shares) < 2:
        return [], "insufficient_share_history"

    last_share = max(shares)
    quote_date = max(filter(None, (_day(quote.get("data_as_of")), max(prices, default=None))), default=None)
    if quote_date and quote_date > end:
        quote_date = max(prices, default=None)
    sse = not symbol.startswith("15")
    exchange, source_url = ("上交所", _SSE_PAGE) if sse else ("深交所", _SZSE_PAGE)
    # A known trading/NAV date between share disclosures is a missing observation.
    days = sorted(set(shares) | set(prices) | {day for day in navs if date.fromisoformat(day).weekday() < 5})
    rows = []
    streak = []
    for prev, day in pairwise(days):
        if prev not in shares or day not in shares or prev not in navs or day not in navs:
            streak.clear()
            continue
        outstanding, exchange_name = shares[day]
        nav = navs[day]
        delta = outstanding - shares[prev][0]
        change_1d, change_5d, ratio, drawdown = _price_metrics(prices, day)
        label = next(
            item for item in (exchange_name, quote.get("name"), name) if isinstance(item, str) and item
        )
        label = redact_source_text(label[:100].encode("utf-8", errors="replace").decode())[:32]
        stale = day == last_share and quote_date is not None and quote_date > day
        row = {
            "symbol": symbol,
            "name": label,
            "date": day,
            "shares_outstanding": float(outstanding),
            "net_creation_shares": float(delta),
            "nav_per_share": float(nav),
            "net_creation_cny": float(round(delta * nav, 2)),
            "price_change_pct": round(change_1d, 4) if change_1d is not None else None,
            "price_change_5d_pct": round(change_5d, 4) if change_5d is not None else None,
            "vol_ratio_5d": round(ratio, 4) if ratio is not None else None,
            "flow_status": "update_lag" if stale else "zero_change" if delta == 0 else "available",
            "latest_quote_date": quote_date,
            "source": f"{exchange}份额 · {_NAV_SOURCE}",
            "source_url": public_source_url(source_url),
            "stale": stale,
        }
        streak.append(row)
        streak = streak[-4:]
        row["divergence_code"], row["divergence_tag"] = _divergence(
            streak, change_1d, change_5d, ratio, drawdown
        )
        if start <= day <= end:
            rows.append(row)

    if last_share not in navs:
        return rows, "missing_same_day_nav"
    if rows and rows[-1]["date"] < last_share:
        return rows, "missing_consecutive_observations"
    return rows, None if rows else "missing_consecutive_observations"


def _public_rows(series, limit, budget):
    # Give each requested ETF's most recent observation a slot before adding older rows.
    latest = [rows[-1] for rows in series]
    older = sorted(
        (row for rows in series for row in rows[:-1]),
        key=lambda row: (row["date"], row["symbol"]),
        reverse=True,
    )
    selected = []
    for row in [*latest, *older][:limit]:
        budget -= len(json.dumps(row, ensure_ascii=False)) + 2
        if budget < 0:
            break
        selected.append(row)
    return sorted(selected, key=lambda row: (row["date"], row["symbol"]))


def _earlier(day: date, days: int) -> date:
    return date.fromordinal(max(1, day.toordinal() - days))


async def fetch_etf_share_flows(
    symbols: list[str] | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int = 30,
) -> dict:
    """Return up to `limit` observations total, ordered chronologically by date and symbol."""
    args = EtfShareFlowArgs(symbols=symbols, start_date=start_date, end_date=end_date, limit=limit)
    names = {code: name for code, name, _ in market_thermometer.ETF_POOL}
    codes = list(dict.fromkeys(args.symbols if args.symbols is not None else names))
    today = datetime.now(MARKET_TZ).date()
    anchor = min(date.fromisoformat(end_date), today) if end_date else today
    end = anchor.isoformat()
    start = start_date or _earlier(anchor, limit * 2 + 40).isoformat()
    sources = (
        public_network.async_client,
        httpx.AsyncClient,
        market_thermometer.fetch_autopilot_quotes,
        market_thermometer.classify_ashare_instrument,
        _nav_history,
        _price_history,
        _sse_shares,
        _szse_shares,
    )
    return await _RESULT_CACHE.get_or_fetch(
        (tuple(codes), start_date, start, end, today, limit, sources),
        fresh_ttl=900.0,
        swr_ttl=7200.0,
        loader=lambda: _collect_etf_share_flows(codes, names, start_date, start, end, anchor, today, limit),
        allow_background_refresh=public_network.async_client is _PUBLIC_ASYNC_CLIENT,
        can_cache=lambda result: all(
            reason in {"not_etf_instrument", "unit_nav_unavailable_for_money_etf"}
            for reason in result["unavailable_reasons"].values()
        ),
    )


async def _collect_etf_share_flows(codes, names, start_date, start, end, anchor, today, limit):
    reasons = {}
    etfs = []
    for code in codes:
        if market_thermometer.classify_ashare_instrument(code)["asset_kind"] not in {"etf", "t0_etf"}:
            reasons[code] = "not_etf_instrument"
        elif code in _MONEY_FUNDS:
            reasons[code] = "unit_nav_unavailable_for_money_etf"
        else:
            etfs.append(code)
    series = []
    nav_source_urls = {}
    if etfs and start <= end:
        start_day = date.fromisoformat(start)
        if start_date is None:
            per_etf = math.ceil(limit / len(etfs))
            share_depth = min(290, max(8, per_etf + 6))
            price_depth = min(290, max(25, per_etf + 22))
        else:
            share_depth = price_depth = min(290, max(25, (anchor - start_day).days + 10, limit + 15))
        history_start = _earlier(start_day, 40).isoformat()
        candidate_days = [
            day.isoformat()
            for offset in range(min(anchor.toordinal(), share_depth * 2 + 12))
            if (day := _earlier(anchor, offset)).weekday() < 5
        ][:share_depth]
        # A stalled endpoint must leave connections available for the other feeds.
        nav_slots = asyncio.Semaphore(6)
        price_slots = asyncio.Semaphore(6)
        sse_slots = asyncio.Semaphore(8)
        szse_slots = asyncio.Semaphore(4)
        async with (
            public_network.async_client(
                timeout=2.5,
                headers={"User-Agent": _USER_AGENT},
            ) as client,
            asyncio.TaskGroup() as readers,
        ):
            nav_reads = readers.create_task(
                _gather_bounded(
                    (_nav_history(client, nav_slots, code, history_start, end, share_depth) for code in etfs),
                    _SOURCE_BATCH_SECONDS,
                    {},
                )
            )
            price_reads = readers.create_task(
                _gather_bounded(
                    (
                        _price_history(client, price_slots, code, history_start, end, price_depth)
                        for code in etfs
                    ),
                    _SOURCE_BATCH_SECONDS,
                    {},
                )
            )

            async def exchange_shares():
                # Quickly resolved histories can avoid requests on holidays or before listing.
                _, pending = await asyncio.wait((nav_reads, price_reads), timeout=_HISTORY_HEAD_START_SECONDS)
                share_days = dict.fromkeys(etfs, candidate_days)
                if not pending:
                    for code, nav, prices in zip(etfs, nav_reads.result(), price_reads.result(), strict=True):
                        days = set(prices)
                        days.update(day for day in nav if date.fromisoformat(day).weekday() < 5)
                        share_days[code] = sorted(days, reverse=True)[:share_depth]
                sse_codes = {code for code in etfs if code.startswith("5")}
                szse_codes = [code for code in etfs if code.startswith("15")]
                sse_days = sorted({day for code in sse_codes for day in share_days[code]}, reverse=True)
                async with asyncio.TaskGroup() as exchanges:
                    sse = exchanges.create_task(
                        _sse_shares(client, sse_slots, sse_days[:share_depth], sse_codes)
                    )
                    szse = exchanges.create_task(
                        _gather_bounded(
                            (_szse_shares(client, szse_slots, code, share_days[code]) for code in szse_codes),
                            _SOURCE_BATCH_SECONDS,
                            {},
                        )
                    )
                return {**sse.result(), **dict(zip(szse_codes, szse.result(), strict=True))}

            quote_tasks = [market_thermometer.fetch_autopilot_quotes(etfs)] if anchor == today else []
            quote_reads = readers.create_task(_gather_bounded(quote_tasks, _SOURCE_BATCH_SECONDS, {}))
            share_reads = readers.create_task(exchange_shares())
            navs, price_series, quotes_by_batch, shares = await asyncio.gather(
                nav_reads, price_reads, quote_reads, share_reads
            )
            quotes = quotes_by_batch[0] if quotes_by_batch else {}
        for code, nav, prices in zip(etfs, navs, price_series, strict=True):
            rows, reason = _flow_rows(
                code,
                names.get(code, code),
                shares.get(code, {}),
                nav,
                prices,
                quotes.get(code, {}),
                start,
                end,
            )
            if reason:
                reasons[code] = reason
            if rows:
                nav_source_urls[code] = public_source_url(_NAV_PAGE.format(symbol=code))
                series.append(rows)
                if not reason and anchor == today:
                    _cache(("latest", code), rows[-1])
    else:
        reasons.update(dict.fromkeys(etfs, "no_observations_in_range"))
    signals = [
        rows[-1]
        for rows in series
        if rows[-1]["divergence_code"] == "bullish_share_divergence" and rows[-1]["symbol"] not in reasons
    ]
    result = {
        "status": "partial" if series and reasons else "available" if series else "unavailable",
        "start_date": start,
        "end_date": end,
        "items": [],
        "summary_signals": signals,
        "nav_source_urls": nav_source_urls,
        "stale": any(rows[-1]["stale"] for rows in series),
        "unavailable_symbols": [code for code in codes if code in reasons],
        "unavailable_reasons": reasons,
    }
    # Keep large requests usable in the agent capability as well as on HTTP/MCP.
    budget = _RESULT_CHAR_LIMIT - len(json.dumps(result, ensure_ascii=False))
    result["items"] = _public_rows(series, limit, budget)
    if len(result["items"]) < min(limit, sum(map(len, series))):
        result["truncated"] = True
    return result
