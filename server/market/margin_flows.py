"""Published financing balances and date-matched capital flow observations."""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, datetime
from threading import Lock

import httpx

from .. import market_thermometer, public_network
from ..work_lifecycle import get_manager
from .clock import MARKET_TZ
from .swr_cache import AsyncSWRCache

_DATACENTER = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_MARKET_PAGE = "https://data.eastmoney.com/rzrq/total.html"
_DETAIL_PAGE = "https://data.eastmoney.com/rzrq/stock/{symbol}.html"
_FLOW_PAGE = "https://data.eastmoney.com/zjlx/{symbol}.html"
_FLOW_API = "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"
_PRICE_API = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
_SSE_PAGE = "https://www.sse.com.cn/services/tradingservice/margin/info/againstmargin/"
_SSE_LISTS = (_SSE_PAGE + "data_961.js", _SSE_PAGE + "data_962.js")
_SSE_LIST_ROW = re.compile(r"\[\s*'(\d+)'\s*,\s*'([0-9]{6})\s*'\s*,\s*'[^'\r\n]*'\s*]")
_SSE_PUBLISHED = re.compile(r'staticDate:\s*"(\d{4}-\d{2}-\d{2})')
_SSE_EFFECTIVE = re.compile(r"var showdate\s*=\s*'(\d{8})'")
_SZSE_API = "https://www.szse.cn/api/report/ShowReport/data"
_SZSE_PAGE = "https://www.szse.cn/disclosure/margin/object/index.html"
_CACHE_SECONDS = 900
_SSE_LIST_CACHE_SECONDS = 3600
_CACHE_LIMIT = 2048
_CACHE: OrderedDict[tuple, tuple[float, object]] = OrderedDict()
_CACHE_LOCK = Lock()
_MARKET_DISCLOSURE_CACHE = AsyncSWRCache()
_MISSING_TTL = 30.0
_UPSTREAM_ERRORS = (httpx.HTTPError, TimeoutError)
_SYMBOL_MARGIN_CACHE = AsyncSWRCache()
_PUBLIC_ASYNC_CLIENT = public_network.async_client


def _amount(value, *, signed=False):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and (signed or number >= 0) else None


def _day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


@dataclass
class _RequestBudget:
    slots: asyncio.Semaphore
    deadline: float


async def _read_payload(client, budget, url, referer, params):
    key = (public_network.async_client, httpx.AsyncClient, url, *params.items())
    ttl = _SSE_LIST_CACHE_SECONDS if url in _SSE_LISTS else _CACHE_SECONDS
    if url != _DATACENTER:
        with _CACHE_LOCK:
            cached = _CACHE.get(key)
            if cached is not None and time.monotonic() - cached[0] < ttl:
                _CACHE.move_to_end(key)
                return cached[1]
    try:
        async with (
            asyncio.timeout_at(budget.deadline),
            budget.slots,
            asyncio.timeout(2.75),
            client.stream("GET", url, params=params, headers={"Referer": referer}) as response,
        ):
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > 512 * 1024:
                    return None
            value = _parse_sse_list(body.decode("utf-8")) if url in _SSE_LISTS else json.loads(body)
    except (httpx.HTTPError, TimeoutError, ValueError):
        return None
    valid = (
        url == _DATACENTER
        and isinstance(value, dict)
        and value.get("success") is True
        or url in _SSE_LISTS
        and value is not None
        or url == _SZSE_API
        and isinstance(value, list)
        or url in {_FLOW_API, _PRICE_API}
        and isinstance(value, dict)
        and value.get("rc") == 0
    )
    if not valid:
        return None
    # Disclosure results are cached only after market or symbol availability is established.
    if url == _DATACENTER:
        return value
    with _CACHE_LOCK:
        _CACHE[key] = (time.monotonic(), value)
        _CACHE.move_to_end(key)
        if len(_CACHE) > _CACHE_LIMIT:
            _CACHE.popitem(last=False)
    return value


async def _current_quotes(codes):
    try:
        async with asyncio.timeout(1.5):
            return await market_thermometer.fetch_autopilot_quotes(codes)
    except _UPSTREAM_ERRORS:
        return {}


async def _disclosures(client, slots, *, symbol, size, today, bse_only=False):
    market = symbol is None
    field = "DIM_DATE" if market else "DATE"
    referer = _MARKET_PAGE if market else _DETAIL_PAGE.format(symbol=symbol)
    params = {
        "reportName": (
            "RPTA_WEB_RZRQ_LSSH" if bse_only else "RPTA_RZRQ_LSHJ" if market else "RPTA_WEB_RZRQ_GGMX"
        ),
        "columns": "DIM_DATE,SCDM,RZYE,RZRQYE"
        if bse_only
        else "DIM_DATE,RZYE,RZRQYE"
        if market
        else "DATE,SCODE,SECNAME,RZYE,RZMRE,RZCHE,RZJME",
        "sortColumns": field,
        "sortTypes": "-1",
        "pageNumber": 1,
        "pageSize": size,
        "source": "WEB",
        "client": "WEB",
    }
    if not market:
        params["filter"] = f'(SCODE="{symbol}")'
    if bse_only:
        params["filter"] = '(SCDM="002")'
    result = (await _read_payload(client, slots, _DATACENTER, referer, params) or {}).get("result")
    records = result.get("data") if isinstance(result, dict) else None
    rows = {}
    for row in records if isinstance(records, list) else ():
        if (
            not isinstance(row, dict)
            or (not market and row.get("SCODE") != symbol)
            or (bse_only and row.get("SCDM") != "002")
        ):
            continue
        day = _day(row.get(field))
        if day and day <= today and day.weekday() < 5:
            rows.setdefault(day, row)
    return sorted(rows.items(), reverse=True)[:size]


def _exchange(symbol):
    if symbol.startswith(("4", "8", "92")):
        return "BJ"
    return "SH" if symbol.startswith(("5", "6")) else "SZ"


def _parse_sse_list(content):
    published = _SSE_PUBLISHED.search(content)
    effective = _SSE_EFFECTIVE.search(content)
    rows = _SSE_LIST_ROW.findall(content)
    if not published or not rows or not content.rstrip().endswith("};"):
        return None
    if any(int(seq) != index for index, (seq, _) in enumerate(rows, start=1)):
        return None
    codes = {symbol for _, symbol in rows}
    if len(codes) != len(rows):
        return None
    effective_day = date.fromisoformat(effective[1]) if effective else None
    return date.fromisoformat(published[1]), effective_day, codes


async def _shanghai_eligibility(client, slots, today):
    financing, lending = await asyncio.gather(
        *(_read_payload(client, slots, url, _SSE_PAGE, {}) for url in _SSE_LISTS)
    )
    if not financing or not lending:
        return None
    published, effective, buy_codes = financing
    if published != lending[0] or not 0 <= (today - published).days <= 7 or not effective:
        return None
    return published, effective, buy_codes | lending[2]


async def _szse_targets(client, slots, day, symbol):
    value = await _read_payload(
        client,
        slots,
        _SZSE_API,
        _SZSE_PAGE,
        {
            "SHOWTYPE": "JSON",
            "CATALOGID": "1834_xxpl",
            "TABKEY": "tab1",
            "PAGENO": 1,
            "txtDate": day.isoformat(),
            "txtZqdm": symbol,
        },
    )
    for block in value or ():
        if not isinstance(block, dict):
            continue
        meta, rows = block.get("metadata"), block.get("data")
        if (
            isinstance(meta, dict)
            and meta.get("catalogid") == "1834_xxpl"
            and meta.get("tabkey") == "tab1"
            and isinstance(rows, list)
        ):
            return meta.get("recordcount"), rows
    return None


async def _confirm_noneligible(client, slots, symbol, day, shanghai, shenzhen_covered):
    exchange = _exchange(symbol)
    if exchange == "SH" and shanghai and symbol not in shanghai[2]:
        return _SSE_PAGE, shanghai[0], shanghai[1]
    if exchange != "SZ" or not shenzhen_covered:
        return None
    matches = await _szse_targets(client, slots, day, symbol)
    if not matches:
        return None
    total, rows = matches
    if type(total) is int and total == 0 and rows == []:
        return _SZSE_PAGE, day, day
    if len(rows) == 1 and isinstance(rows[0], dict):
        row = rows[0]
        if row.get("zqdm") == symbol and row.get("rzbz") == row.get("rjbz") == "N":
            return _SZSE_PAGE, day, day
    return None


async def _dated_quote_field(client, slots, symbol, day, *, flow):
    market = {"SH": 1, "SZ": 0, "BJ": 0}[_exchange(symbol)]
    params = {"secid": f"{market}.{symbol}", "klt": 101}
    if flow:
        params.update(
            lmt=25,
            fields1="f1,f2,f3,f7",
            fields2="f51,f52,f53,f54,f55,f56",
            ut="b2884a393a59ad64002292a3e90d46a5",
        )
        url, referer = _FLOW_API, _FLOW_PAGE.format(symbol=symbol)
    else:
        compact = day.strftime("%Y%m%d")
        params.update(beg=compact, end=compact, fqt=0, lmt=1, fields1="f1,f2,f3,f4,f5,f6", fields2="f51,f57")
        url, referer = _PRICE_API, "https://quote.eastmoney.com/"
    data = (await _read_payload(client, slots, url, referer, params) or {}).get("data")
    if not isinstance(data, dict) or data.get("code") != symbol:
        return None
    rows = data.get("klines")
    for row in rows if isinstance(rows, list) else ():
        columns = row.split(",") if isinstance(row, str) else []
        if len(columns) >= 2 and _day(columns[0]) == day:
            return _amount(columns[1], signed=flow)
    return None


async def _historical_turnover(client, budget, symbol, day):
    from .exchange_turnover import fetch_exchange_daily_turnover

    exchange = _exchange(symbol)
    if exchange in {"SH", "SZ"}:
        try:
            async with asyncio.timeout_at(budget.deadline), budget.slots, asyncio.timeout(2.75):
                amounts, source_url = await fetch_exchange_daily_turnover(symbol, exchange)
        except _UPSTREAM_ERRORS:
            amounts, source_url = {}, None
        amount = amounts.get(day)
        if amount is not None:
            return amount, source_url
    amount = await _dated_quote_field(client, budget, symbol, day, flow=False)
    source_url = (
        f"https://quote.eastmoney.com/{exchange.lower()}{symbol}.html" if amount is not None else None
    )
    return amount, source_url


def _matched_turnover(quote, day):
    if not isinstance(quote, dict):
        return None
    timestamp = quote.get("data_timestamp")
    if type(timestamp) is not int:
        return None
    observed = datetime.fromtimestamp(timestamp, MARKET_TZ)
    yi = _amount(quote.get("turnover_yi"))
    if observed.date() == day and observed.hour >= 15 and yi is not None:
        return yi * 100_000_000
    return None


def _market_margin(rows, today):
    latest_day, latest = rows[0] if rows else (None, {})
    balance = _amount(latest.get("RZYE"))
    values = {
        "margin_balance_cny": balance,
        "margin_balance_yi": round(balance / 100_000_000, 4) if balance is not None else None,
        "margin_and_short_balance_cny": _amount(latest.get("RZRQYE")),
    }
    for n in (5, 20):
        prior = _amount(rows[n][1].get("RZYE")) if len(rows) > n else None
        delta = None if balance is None or prior is None else balance - prior
        values[f"net_change_{n}d_yi"] = round(delta / 100_000_000, 4) if delta is not None else None
        values[f"net_change_{n}d_pct"] = (
            round(delta / prior * 100, 4) if delta is not None and prior else None
        )
    return {
        **values,
        "status": "available" if balance is not None else "unavailable",
        "data_as_of": latest_day.isoformat() if latest_day else None,
        "source": "eastmoney",
        "source_url": _MARKET_PAGE,
        "unavailable_fields": [key for key, value in values.items() if value is None],
        "stale": bool(latest_day and (today - latest_day).days > 7),
    }


def _exclude_bse(rows, bse_rows):
    bse = dict(bse_rows)
    combined = []
    for day, row in rows:
        values = {}
        for field in ("RZYE", "RZRQYE"):
            market = _amount(row.get(field))
            beijing = _amount(bse.get(day, {}).get(field))
            values[field] = (
                market - beijing if market is not None and beijing is not None and market >= beijing else None
            )
        combined.append((day, values))
    return combined


def _sum_net(rows, count):
    values = []
    for _, row in rows[:count]:
        net = _amount(row.get("RZJME"), signed=True)
        if net is None:
            buy, repayment = _amount(row.get("RZMRE")), _amount(row.get("RZCHE"))
            if buy is None or repayment is None:
                return None
            net = buy - repayment
        values.append(net)
    return round(sum(values), 2) if len(values) == count else None


def _crowding_tag(status, net5, buy_pct, balance):
    if status == "not_margin_eligible":
        return "非两融标的"
    if status != "available" or net5 is None or buy_pct is None or not balance:
        return "数据暂缺"
    if net5 / balance >= 0.05 and buy_pct >= 10:
        return "杠杆拥挤预警"
    if net5 / balance <= -0.05:
        return "杠杆出清回落"
    return "常态区间"


async def _security_margin(client, slots, symbol, rows, anchor, eligibility, quote, today):
    day, first = rows[0] if rows else (None, {})
    noneligible_url, effective = None, None
    if day is None or (anchor and day < anchor):
        confirmed = await _confirm_noneligible(client, slots, symbol, anchor, *eligibility)
        if confirmed:
            noneligible_url, day, effective = confirmed
            first, rows = {}, []
    balance = _amount(first.get("RZYE"))
    buy = _amount(first.get("RZMRE"))
    net5 = _sum_net(rows, 5)
    net20 = _sum_net(rows, 20)
    turnover, inflow = None, None
    turnover_url = None
    if first:
        turnover = _matched_turnover(quote, day)
        if turnover:
            turnover_url = quote.get("source_url")
            inflow = await _dated_quote_field(client, slots, symbol, day, flow=True)
        else:
            turnover_read, inflow = await asyncio.gather(
                _historical_turnover(client, slots, symbol, day),
                _dated_quote_field(client, slots, symbol, day, flow=True),
            )
            turnover, turnover_url = turnover_read
    buy_pct = round(buy / turnover * 100, 4) if buy is not None and turnover else None
    values = {
        "margin_balance_cny": balance,
        "net_margin_buy_5d_cny": net5,
        "net_margin_buy_20d_cny": net20,
        "margin_buy_turnover_pct": buy_pct,
        "main_net_inflow_cny": inflow,
    }
    status = (
        "not_margin_eligible" if noneligible_url else "available" if balance is not None else "unavailable"
    )
    stale = bool(first and ((today - day).days > 7 or (anchor and day < anchor)))
    name = first.get("SECNAME") or (quote.get("name") if quote else None)
    return {
        "symbol": symbol,
        "name": name[:80] if isinstance(name, str) else None,
        "status": status,
        "data_as_of": day.isoformat() if day else None,
        **values,
        "crowding_tag": _crowding_tag("unavailable" if stale else status, net5, buy_pct, balance),
        "source": _exchange(symbol).lower() if noneligible_url else "eastmoney",
        "source_url": noneligible_url or _DETAIL_PAGE.format(symbol=symbol),
        "turnover_source_url": turnover_url,
        "main_net_inflow_source_url": _FLOW_PAGE.format(symbol=symbol) if inflow is not None else None,
        "eligibility_effective_date": effective.isoformat() if effective else None,
        "sample_count": len(rows),
        "stale": stale,
        "unavailable_fields": [key for key, value in values.items() if value is None],
    }


async def fetch_margin_and_capital_flows(symbols: list[str] | None = None, days: int = 20) -> dict:
    """Read published observations with bounded upstream work and explicit gaps."""
    codes = list(
        dict.fromkeys(market_thermometer.classify_ashare_instrument(code)["symbol"] for code in symbols or ())
    )
    today = datetime.now(MARKET_TZ).date()
    sources = (
        public_network.async_client,
        httpx.AsyncClient,
        market_thermometer.get_chain,
        market_thermometer.fetch_autopilot_quotes,
        _read_payload,
    )
    async with asyncio.TaskGroup() as reads:
        bse_read = reads.create_task(_read_market_disclosure(days, today, sources, bse_only=True))
        totals = await _read_market_disclosure(days, today, sources, bse_only=False)
        rows = totals["rows"]
        anchor = rows[0][0] if rows and (today - rows[0][0]).days <= 7 else None
        items = await _read_symbol_margins(codes, days, anchor, today, sources) if codes else []
    bse = bse_read.result()
    market = _market_margin(_exclude_bse(rows, bse["rows"]), today)
    symbol_hits = [item.pop("cache_hit", False) for item in items]
    for item in items:
        item.pop("cached", None)
    cache_hit = bool(totals.get("cache_hit") and bse.get("cache_hit") and all(symbol_hits))
    unavailable = [row["symbol"] for row in items if row["status"] == "unavailable"]
    if market["status"] == "available" and not unavailable:
        status = "available"
    elif market["status"] == "available" or len(unavailable) < len(items):
        status = "partial"
    else:
        status = "unavailable"
    return {
        "status": status,
        "cache_hit": cache_hit,
        "timezone": "Asia/Shanghai",
        "days": days,
        "market_margin": market,
        "items": items,
        "unavailable_symbols": unavailable,
        "stale": market["stale"] or any(row["stale"] for row in items),
        "methodology": {
            "balance": "融资余额为 RZYE，融资融券余额另列，均为人民币元。沪深合计为市场汇总减去同日北交所披露。",
            "market_changes": "最新融资余额减去此前第 5 或 20 个披露交易日的余额。",
            "security_net_buy": "最近 5 或 20 条逐日融资净买入相加；采用披露值或买入减偿还。样本不足时留空。",
            "turnover_ratio": "当日融资买入额除以同日成交额乘 100。",
            "crowding": "5 日融资净买入至少为最新融资余额的 5%，且当日融资买入占成交比至少为 10% 时预警；5 日净买入不高于余额的负 5% 时标记出清。",
            "main_net_inflow": "东方财富按大单与超大单统计的同日主力净额参考。",
            "eligibility": "截至可核对的交易所披露日，以沪深交易所标的报告确认非两融；缺少资格证据时标为数据暂缺。",
        },
    }


async def _read_market_disclosure(days, today, sources, *, bse_only):
    async def load():
        budget = _RequestBudget(asyncio.Semaphore(1), asyncio.get_running_loop().time() + 4)
        async with public_network.async_client(timeout=2.5, headers={"User-Agent": "Mozilla/5.0"}) as client:
            rows = await _disclosures(
                client, budget, symbol=None, size=days + 1, today=today, bse_only=bse_only
            )
        return {"rows": rows}

    return await _MARKET_DISCLOSURE_CACHE.get_or_fetch(
        (bse_only, days, today, sources),
        fresh_ttl=300.0,
        swr_ttl=3600.0,
        loader=load,
        allow_background_refresh=public_network.async_client is _PUBLIC_ASYNC_CLIENT,
        can_cache=lambda part: bool(part["rows"] and _amount(part["rows"][0][1].get("RZYE")) is not None),
        failure_ttl=_MISSING_TTL,
    )


async def _read_symbol_margins(codes, days, anchor, today, sources):
    missing_codes = []
    batch = None
    waiting_loaders = 0

    async def collect(lease):
        with lease:
            # Let the other cache misses from this request join the same upstream batch.
            await asyncio.sleep(0)
            return await _collect_symbol_margins(missing_codes, days, anchor, today)

    async def load(code):
        nonlocal batch, waiting_loaders
        missing_codes.append(code)
        if batch is None:
            lease = get_manager().admit("market", persist_required=False)
            batch = asyncio.create_task(collect(lease))
            batch.add_done_callback(lambda _: lease.release())
        waiting_loaders += 1
        try:
            return (await asyncio.shield(batch))[code]
        finally:
            waiting_loaders -= 1
            if not waiting_loaders and not batch.done():
                batch.cancel()
                await asyncio.gather(batch, return_exceptions=True)

    async with asyncio.TaskGroup() as reads:
        resolved = {
            code: reads.create_task(
                _SYMBOL_MARGIN_CACHE.get_or_fetch(
                    (code, days, anchor, today, sources),
                    fresh_ttl=_CACHE_SECONDS,
                    swr_ttl=_CACHE_SECONDS,
                    loader=lambda code=code: load(code),
                    allow_background_refresh=False,
                    failure_ttl=_MISSING_TTL,
                )
            )
            for code in codes
        }
    return [resolved[code].result() for code in codes]


async def _collect_symbol_margins(codes, days, anchor, today):
    slots = _RequestBudget(asyncio.Semaphore(20), asyncio.get_running_loop().time() + 15)
    async with (
        public_network.async_client(timeout=2.5, headers={"User-Agent": "Mozilla/5.0"}) as client,
        asyncio.TaskGroup() as reads,
    ):
        quote_read = reads.create_task(_current_quotes(codes))
        shanghai_read = shenzhen_read = None

        async def shenzhen_covered():
            report = await _szse_targets(client, slots, anchor, "")
            return bool(report and report[1])

        async def read(code):
            nonlocal shanghai_read, shenzhen_read
            rows = await _disclosures(client, slots, symbol=code, size=days, today=today)
            shanghai, shenzhen = None, False
            if not rows or (anchor and rows[0][0] < anchor):
                exchange = _exchange(code)
                if exchange == "SH":
                    if shanghai_read is None:
                        shanghai_read = reads.create_task(_shanghai_eligibility(client, slots, today))
                    shanghai = await shanghai_read
                elif exchange == "SZ" and anchor:
                    if shenzhen_read is None:
                        shenzhen_read = reads.create_task(shenzhen_covered())
                    shenzhen = await shenzhen_read
            quotes = await quote_read
            return await _security_margin(
                client, slots, code, rows, anchor, (shanghai, shenzhen), quotes.get(code), today
            )

        items = {code: reads.create_task(read(code)) for code in codes}
    return {code: task.result() for code, task in items.items()}
