"""Shanghai, Shenzhen and Beijing stock breadth from dated public quotes."""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from statistics import mean

import httpx

from . import public_network
from .ashare_calendar import parse_source_date, read_public_bytes
from .market.clock import MARKET_TZ, in_market_hours, market_timestamp
from .market.exchange_turnover import fetch_exchange_daily_turnover
from .market.swr_cache import AsyncSWRCache
from .market_thermometer import (
    _quote_is_stale,
    _volume_price_signal,
    classify_ashare_instrument,
    compute_intraday_vol_pace_ratio,
    fetch_autopilot_quotes,
)
from .source_urls import redact_source_text

_LIST_URLS = (
    "https://push2.eastmoney.com/api/qt/clist/get",
    "https://push2delay.eastmoney.com/api/qt/clist/get",
)
_STOCK_PAGE = "https://quote.eastmoney.com/center/gridlist.html#hs_a_board"
_SECTOR_PAGE = "https://quote.eastmoney.com/center/boardlist.html#industry_board"
_HISTORY_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
_SINA_MARKET_API = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center."
_SINA_MARKET_PAGE = "https://vip.stock.finance.sina.com.cn/mkt/#stock_a"
_SINA_SECTOR_QUOTES = "https://vip.stock.finance.sina.com.cn/q/view/newSinaHy.php"
_SINA_SECTOR_PAGE = "https://vip.stock.finance.sina.com.cn/mkt/#sinahy"
_SINA_INDEX_QUOTES = "https://hq.sinajs.cn/list=sh000001,sz399001"
_SINA_HEADERS = {"Referer": "https://finance.sina.com.cn/"}
_INDEX_SECIDS = {"sh000001": "1.000001", "sz399001": "0.399001"}
_STOCK_FILTER = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"
_STOCK_FIELDS = "f2,f3,f5,f12,f14,f15,f16,f18,f26,f124"
_LIST_TIMEOUT = 0.7
_SECTOR_LIST_TIMEOUT = 0.45
_STOCK_FALLBACK_DELAY = 0.15
_SINA_PAGE_CONCURRENCY = 20
_MAX_PAGES = 80
_MAX_ROWS = 8000
_CACHE_TTL = 120
_MAX_STALE_SECONDS = 3 * 86400
_SOURCE_ERRORS = (ValueError, httpx.HTTPError, TimeoutError)
_LIMIT_PCT = {"main": 10, "star": 20, "gem": 20, "bse": 30}
_TICK = Decimal("0.01")
_WEIGHTS = {"advancing_share": 45, "limit_balance": 20, "limit_hold_rate": 20, "turnover": 15}
_REGIMES = ((25, "冰点缩量"), (45, "弱势震荡"), (60, "温和修复"), (80, "情绪活跃"), (101, "情绪过热"))
_SUMMARY_FIELDS = (
    "advancers",
    "decliners",
    "advance_decline_ratio",
    "limit_up_count",
    "limit_down_count",
    "broken_limit_rate_pct",
    "intraday_vol_pace_ratio",
    "volume_price_divergence",
    "sentiment_score",
    "sentiment_regime",
    "data_as_of",
)
_CACHE = {}
_INFLIGHT = {}
_LAST_SNAPSHOT = None
_RESULT_CACHE = AsyncSWRCache(max_entries=8)
_SOURCE_CACHE = AsyncSWRCache(max_entries=16)
_PUBLIC_ASYNC_CLIENT = public_network.async_client


def _number(raw):
    if isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _positive(raw):
    value = _number(raw)
    return value if value is not None and value > 0 else None


def _timestamp(raw, now):
    value = _positive(raw)
    if value is None or not 946684800 <= value <= (now + timedelta(minutes=1)).timestamp():
        return None
    return datetime.fromtimestamp(value, MARKET_TZ)


def _compact_date(raw):
    value = str(raw)
    if re.fullmatch(r"[0-9]{8}", value):
        return parse_source_date(f"{value[:4]}-{value[4:6]}-{value[6:]}")
    return None


async def _list_page(client, url, params, page):
    payload = json.loads(await read_public_bytes(client, url, params={**params, "pn": page}))
    data = payload.get("data") if isinstance(payload, dict) else None
    total = data.get("total") if isinstance(data, dict) else None
    rows = data.get("diff") if isinstance(data, dict) else None
    if isinstance(rows, dict):
        rows = list(rows.values())
    if (
        type(total) is not int
        or not 0 < total <= _MAX_ROWS
        or not isinstance(rows, list)
        or not 0 < len(rows) <= params["pz"]
        or any(not isinstance(row, dict) for row in rows)
    ):
        raise ValueError("invalid_quote_list")
    return total, rows


async def _remaining_pages(fetch, total, first_size, *, concurrency=8):
    # Public nodes can cap their returned page size below the requested size.
    pages = math.ceil(total / first_size)
    if pages > _MAX_PAGES:
        raise ValueError("quote_page_limit")
    slots = asyncio.Semaphore(concurrency)

    async def read(page):
        async with slots:
            return await fetch(page)

    pending = [asyncio.create_task(read(page)) for page in range(2, pages + 1)]
    try:
        return await asyncio.gather(*pending)
    finally:
        for task in pending:
            if not task.done():
                task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


def _validate_universe(rows, total, code_field):
    codes = {row.get(code_field) for row in rows if isinstance(row.get(code_field), str) and row[code_field]}
    if len(rows) != total or len(codes) != total:
        raise ValueError("incomplete_quote_universe")


async def _list_rows(client, url, filters, fields, *, timeout, page_size):
    # Sort by code to keep pages stable as intraday changes reorder quotes.
    params = {"pz": page_size, "po": 1, "np": 1, "fltt": 2, "fid": "f12", "fs": filters, "fields": fields}

    async def fetch(page):
        return await _list_page(client, url, params, page)

    async with asyncio.timeout(timeout):
        total, first = await fetch(1)
        rest = await _remaining_pages(fetch, total, len(first))
    if any(count != total for count, _ in rest):
        raise ValueError("quote_universe_changed")
    rows = first + [row for _, batch in rest for row in batch]
    _validate_universe(rows, total, "f12")
    return rows


async def _read_list(client, filters, fields, *, timeout, page_size):
    for url in _LIST_URLS:
        try:
            return await _list_rows(client, url, filters, fields, timeout=timeout, page_size=page_size)
        except _SOURCE_ERRORS:
            continue
    return []


async def _sina_index_quotes(client, now):
    raw = await read_public_bytes(client, _SINA_INDEX_QUOTES)
    quotes = {}
    for symbol, payload in re.findall(r'var hq_str_(sh000001|sz399001)="([^"]*)"', raw.decode("gb18030")):
        cells = payload.split(",")
        if len(cells) < 32:
            continue
        timestamp = market_timestamp(f"{cells[30]} {cells[31]}", "%Y-%m-%d %H:%M:%S")
        stamp = _timestamp(timestamp, now)
        if stamp:
            amount = _positive(cells[9])
            quotes[symbol] = {
                "data_as_of": stamp.isoformat(timespec="seconds"),
                "source_url": f"https://hq.sinajs.cn/list={symbol}",
                "status": "stale" if _quote_is_stale(timestamp, now) else "available",
                "turnover_yi": amount / 1e8 if amount is not None else None,
            }
    return quotes


async def _read_sina_index_quotes():
    try:
        async with public_network.async_client(timeout=4.0, headers=_SINA_HEADERS) as client:
            return await _sina_index_quotes(client, datetime.now(MARKET_TZ))
    except _SOURCE_ERRORS:
        return {}


def _sina_session_stamp(quotes):
    stamps = [row["data_as_of"] for row in quotes.values()]
    if len(stamps) == len(_INDEX_SECIDS) and len({stamp[:10] for stamp in stamps}) == 1:
        return max(stamps)
    return None


async def _sina_snapshot():
    # The quote list has time-of-day only. Both index observations must agree
    # on the session date before assigning it to rows in the same public feed.
    params = {"node": "hs_a"}
    try:
        async with (
            asyncio.timeout(12),
            public_network.async_client(
                timeout=4.0,
                headers=_SINA_HEADERS,
            ) as client,
        ):

            async def fetch(page):
                values = {**params, "page": page, "num": 100, "sort": "symbol", "asc": 1}
                for attempt in range(2):
                    try:
                        rows = json.loads(
                            await read_public_bytes(client, _SINA_MARKET_API + "getHQNodeData", params=values)
                        )
                        break
                    except (httpx.HTTPError, TimeoutError):
                        if attempt == 1:
                            raise
                        await asyncio.sleep(0.12)
                if not isinstance(rows, list) or not rows or any(not isinstance(row, dict) for row in rows):
                    raise ValueError("invalid_quote_list")
                return rows

            initial = await asyncio.gather(
                read_public_bytes(client, _SINA_MARKET_API + "getHQNodeStockCount", params=params),
                _cached("sina_session", _read_sina_index_quotes),
                fetch(1),
                return_exceptions=True,
            )
            for result in initial:
                if isinstance(result, BaseException):
                    raise result
            raw_count, quotes, first = initial
            stamp = _sina_session_stamp(quotes)
            if stamp is None:
                return [], quotes
            day = stamp[:10]
            total = int(json.loads(raw_count))
            if not 0 < total <= _MAX_ROWS:
                raise ValueError("invalid_quote_universe_size")
            rest = await _remaining_pages(fetch, total, len(first), concurrency=_SINA_PAGE_CONCURRENCY)
            rows = first + [row for batch in rest for row in batch]
            _validate_universe(rows, total, "code")
    except (*_SOURCE_ERRORS, TypeError):
        return [], {}
    return [
        {
            "f12": row["code"],
            "f14": row.get("name"),
            "f2": row.get("trade"),
            "f3": row.get("changepercent"),
            "f5": row.get("volume"),
            "f15": row.get("high"),
            "f16": row.get("low"),
            "f18": row.get("settlement"),
            "f124": market_timestamp(f"{day} {row.get('ticktime')}", "%Y-%m-%d %H:%M:%S"),
        }
        for row in rows
    ], quotes


async def _stock_feeds():
    async with (
        public_network.async_client(timeout=_LIST_TIMEOUT) as client,
        asyncio.TaskGroup() as readers,
    ):
        primary = readers.create_task(
            _read_list(client, _STOCK_FILTER, _STOCK_FIELDS, timeout=_LIST_TIMEOUT, page_size=500)
        )
        # Start Sina while a slow Eastmoney node is still running so their
        # latencies do not add together. Fast Eastmoney reads need no hedge.
        done, _ = await asyncio.wait((primary,), timeout=_STOCK_FALLBACK_DELAY)
        backup = None if done else readers.create_task(_sina_snapshot())
        rows = await primary
        if rows:
            if backup is None:
                return rows, None
            if backup.done():
                return rows, backup.result()
            backup.cancel()
            return rows, None
        return rows, await (_sina_snapshot() if backup is None else backup)


async def _eastmoney_history(client, secid):
    try:
        payload = json.loads(
            await read_public_bytes(
                client,
                _HISTORY_URL,
                params={
                    "secid": secid,
                    "klt": 101,
                    "fqt": 0,
                    "end": 20500101,
                    "lmt": 32,
                    "fields1": "f1,f2,f3,f4,f5,f6",
                    "fields2": "f51,f52,f53,f54,f55,f56,f57",
                },
            )
        )
    except _SOURCE_ERRORS:
        return {}
    data = payload.get("data") if isinstance(payload, dict) else None
    rows = data.get("klines") if isinstance(data, dict) and data.get("code") == secid[2:] else None
    values = {}
    for line in rows if isinstance(rows, list) else ():
        cells = line.split(",") if isinstance(line, str) else []
        if len(cells) >= 7 and (day := parse_source_date(cells[0])) and (amount := _positive(cells[6])):
            values[day] = amount
    return values


async def _index_history(client, secid):
    values = await _eastmoney_history(client, secid)
    if len(values) >= 21:
        return values, f"{_HISTORY_URL}?secid={secid}"
    official, source = await fetch_exchange_daily_turnover(secid[2:], "SH" if secid[0] == "1" else "SZ")
    if len(official) >= len(values):
        return official, source
    return values, f"{_HISTORY_URL}?secid={secid}"


def _limit_prices(previous, percent):
    previous = Decimal(str(previous))
    ratio = Decimal(percent) / 100
    upper = max(previous + _TICK, (previous * (1 + ratio)).quantize(_TICK, rounding=ROUND_HALF_UP))
    lower = min(previous - _TICK, (previous * (1 - ratio)).quantize(_TICK, rounding=ROUND_HALF_UP))
    return float(upper), float(max(_TICK, lower))


def _ordinary_board(row, day, recent_sessions):
    name = row["f14"].upper().strip()
    code = row["f12"]
    board = classify_ashare_instrument(code)["board"]
    if re.match(r"^(?:S?\*?ST|[NC](?![A-Z]))", name) or "退市" in name or name.endswith("退"):
        return None
    listing_day = _compact_date(row.get("f26"))
    if listing_day and (listing_day == day or (board != "bse" and listing_day in recent_sessions)):
        return None
    return board


def _stock_metrics(rows, now, sessions):
    metrics = dict.fromkeys(
        (
            "advancers",
            "decliners",
            "unchanged",
            "advance_decline_ratio",
            "limit_up_count",
            "limit_down_count",
            "touched_limit_up_count",
            "broken_limit_rate_pct",
        )
    )
    dated = []
    for row in rows:
        stamp = _timestamp(row.get("f124"), now)
        if stamp and re.fullmatch(r"[0-9]{6}", row["f12"]) and _positive(row.get("f5")) is not None:
            try:
                kind = classify_ashare_instrument(row["f12"])["asset_kind"]
            except ValueError:
                continue
            if kind == "stock":
                dated.append((stamp, row))
    latest = max((stamp for stamp, _ in dated), default=None)
    if latest is None:
        return metrics, None
    day = latest.date()
    recent_sessions = {day, *sorted((session for session in sessions if session < day), reverse=True)[:4]}
    changes = []
    up = down = touched = 0
    missing_price = missing_high = False
    for stamp, row in dated:
        if stamp.date() != day:
            continue
        changes.append(_number(row.get("f3")))
        if not isinstance(row.get("f14"), str) or not row["f14"].strip():
            missing_price = True
            continue
        board = _ordinary_board(row, day, recent_sessions)
        if board is None:
            continue
        price, previous, high, low = (_positive(row.get(key)) for key in ("f2", "f18", "f15", "f16"))
        if price is None or previous is None or previous >= 1e6:
            missing_price = True
            continue
        upper, lower = _limit_prices(previous, _LIMIT_PCT[board])
        # A print outside the ordinary range signals a session with different limits.
        if (
            (high is not None and high > upper)
            or (low is not None and low < lower)
            or not lower <= price <= upper
        ):
            continue
        missing_high |= high is None and price != upper
        up += price == upper
        down += price == lower
        touched += price == upper or high == upper
    if changes and None not in changes:
        advancers, decliners = sum(change > 0 for change in changes), sum(change < 0 for change in changes)
        metrics.update(
            advancers=advancers,
            decliners=decliners,
            unchanged=len(changes) - advancers - decliners,
            advance_decline_ratio=round(advancers / max(1, decliners), 4),
        )
    if not missing_price:
        metrics.update(limit_up_count=up, limit_down_count=down)
    if not (missing_price or missing_high):
        metrics.update(
            touched_limit_up_count=touched,
            broken_limit_rate_pct=round((touched - up) / touched * 100, 4) if touched else None,
        )
    return metrics, latest


def _turnover(history, quotes, day, latest_ts):
    by_day = {
        session: history[0][session] + history[1][session]
        for session in history[0].keys() & history[1].keys()
    }
    observed_dates = history[0].keys() | history[1].keys()
    baseline = sorted(session for session in observed_dates if session < day)[-20:] if day else []
    avg = (
        mean(by_day[session] for session in baseline)
        if len(baseline) == 20 and set(baseline) <= by_day.keys()
        else None
    )
    quote_rows = [quotes.get(index, {}) for index in _INDEX_SECIDS]
    amounts = [_positive(row.get("turnover_yi")) for row in quote_rows]
    same_day_quotes = day and all(
        (row.get("data_as_of") or "")[:10] == day.isoformat() and row.get("status") == "available"
        for row in quote_rows
    )
    cny = sum(amounts) * 1e8 if same_day_quotes and None not in amounts else None
    prior_sessions = sorted(session for session in by_day if session < day)[-5:] if day else []
    avg_recent = mean(by_day[session] for session in prior_sessions) if prior_sessions else None
    return {
        "total_turnover_cny": round(cny, 2) if cny is not None else None,
        "total_turnover_yi": round(cny / 1e8, 4) if cny is not None else None,
        "turnover_20d_avg_yi": round(avg / 1e8, 4) if avg else None,
        "turnover_vs_20d_ratio": round(cny / avg, 4) if cny is not None and avg else None,
        "intraday_vol_pace_ratio": compute_intraday_vol_pace_ratio(cny, avg_recent, latest_ts),
    }


def _breadth_volume_price_divergence(advancers, decliners, pace_ratio):
    if advancers is None or decliners is None or pace_ratio is None:
        return None
    return _volume_price_signal(
        bullish=advancers >= max(1, decliners) * 1.25,
        bearish=decliners >= max(1, advancers) * 1.25,
        pace_ratio=pace_ratio,
    )


def _score(metrics, settled):
    advancers, decliners = metrics["advancers"], metrics["decliners"]
    up, down = metrics["limit_up_count"], metrics["limit_down_count"]
    broken, turnover = metrics["broken_limit_rate_pct"], metrics["turnover_vs_20d_ratio"]
    components = {}
    if advancers is not None and decliners is not None and advancers + decliners:
        components["advancing_share"] = 100 * advancers / (advancers + decliners)
    if up is not None and down is not None and up + down:
        components["limit_balance"] = 100 * up / (up + down)
    if broken is not None:
        components["limit_hold_rate"] = 100 - broken
    if settled and turnover is not None:
        components["turnover"] = min(100, max(0, 50 + 100 * (turnover - 1)))
    used = {key: _WEIGHTS[key] for key in components}
    score = None
    regime = None
    if "advancing_share" in components:
        score = round(sum(used[key] * value for key, value in components.items()) / sum(used.values()), 1)
        regime = next(label for high, label in _REGIMES if score < high)
        if regime == "冰点缩量" and not (settled and turnover is not None and turnover < 1):
            regime = "弱势震荡"
    return {
        "sentiment_score": score,
        "sentiment_regime": regime,
        "score_methodology": {
            "weights_pct": dict(_WEIGHTS),
            "used_weights_pct_before_normalization": used,
            "components": {
                "advancing_share": "100 × 上涨家数 /（上涨家数 + 下跌家数）",
                "limit_balance": "100 × 涨停家数 /（涨停家数 + 跌停家数）",
                "limit_hold_rate": "100 − 炸板率（%）",
                "turnover": "收盘后使用，50 + 100 ×（量能比 − 1），限制在 0–100",
            },
            "aggregation": "以上涨占比为必要输入，按可用分项的权重重新归一后求加权平均。",
            "regime_thresholds": "低于 25 为冰点缩量（须收盘并确认缩量，否则为弱势震荡）；其余以 45、60、80 分为分界。",
        },
    }


async def _collect_snapshot():
    now = datetime.now(MARKET_TZ)
    async with public_network.async_client(timeout=4.0) as client:
        (rows, sina), quotes, *series = await asyncio.gather(
            _stock_feeds(),
            fetch_autopilot_quotes(list(_INDEX_SECIDS)),
            *(_index_history(client, secid) for secid in _INDEX_SECIDS.values()),
        )
    history, history_sources = zip(*series, strict=True)
    source, source_url = "东方财富沪深京 A 股行情", _STOCK_PAGE
    sessions = history[0].keys() & history[1].keys()
    metrics, latest = _stock_metrics(rows, now, sessions)
    if metrics["advancers"] is None:
        sina_rows, sina_quotes = sina if sina is not None else await _sina_snapshot()
        sina_metrics, sina_latest = _stock_metrics(sina_rows, now, sessions)
        if sina_latest and (latest is None or sina_metrics["advancers"] is not None):
            metrics, latest = sina_metrics, sina_latest
            source, source_url = "新浪沪深京 A 股行情", _SINA_MARKET_PAGE
        if sina_quotes and (
            len(quotes) != 2 or any(quote["status"] != "available" for quote in quotes.values())
        ):
            quotes = sina_quotes
    quote_dates = {parse_source_date(row.get("data_as_of")) for row in quotes.values()} - {None}
    day = latest.date() if latest else max(quote_dates, default=None)
    as_of = (
        latest.isoformat(timespec="seconds")
        if latest
        else max((row["data_as_of"] for row in quotes.values() if row.get("data_as_of")), default=None)
    )
    latest_ts = latest.timestamp() if latest else market_timestamp(as_of, "%Y-%m-%dT%H:%M:%S%z")
    metrics.update(_turnover(history, quotes, day, latest_ts))
    metrics["volume_price_divergence"] = _breadth_volume_price_divergence(
        metrics["advancers"], metrics["decliners"], metrics["intraday_vol_pace_ratio"]
    )
    settled = latest is not None and latest.hour >= 15
    metrics.update(_score(metrics, settled))
    unavailable = [key for key, value in metrics.items() if value is None]
    stale = latest is not None and _quote_is_stale(latest.timestamp(), now)
    if latest is None and quotes:
        source_url = next((row["source_url"] for row in quotes.values() if row.get("source_url")), None)
        source = "腾讯公开指数行情" if source_url and "gtimg.cn" in source_url else "新浪公开指数行情"
    status = (
        "stale"
        if stale
        else "available"
        if latest and not unavailable
        else "partial"
        if as_of
        else "unavailable"
    )
    return {
        **metrics,
        "status": status,
        "stale": stale,
        "data_as_of": as_of,
        "source": source,
        "source_url": source_url,
        "turnover_sources": {
            "current": {symbol: row.get("source_url") for symbol, row in quotes.items()},
            "history": dict(zip(_INDEX_SECIDS, history_sources, strict=True)),
        },
        "unavailable_fields": unavailable,
        "st_excluded": True,
        "limit_rules_pct": dict(_LIMIT_PCT),
        "breadth_methodology": "统计观测交易日中有成交的沪深京 A 股。ST、*ST 仍计入涨跌家数，涨跌停及炸板统计排除。",
        "limit_methodology": "常规涨跌幅按昨收和 0.01 元价位计算，排除 ST、*ST、可识别的无涨跌幅限制日及退市整理股。以日内最高价触及涨停、最新价脱离涨停计炸板，触板家数为分母。",
        "turnover_methodology": "上证指数与深证成指行情成交额合计（人民币元）；20 日均额使用观测日之前同日有值的 20 个交易日。日内成交额按交易时段进度折算，与此前最多 5 个两市均有值的交易日均额比较。",
    }


async def _eastmoney_sectors():
    async with public_network.async_client(timeout=_SECTOR_LIST_TIMEOUT) as client:
        rows = await _read_list(
            client, "m:90+t:2", "f3,f12,f14,f124", timeout=_SECTOR_LIST_TIMEOUT, page_size=200
        )
    now = datetime.now(MARKET_TZ)
    observations = []
    for row in rows:
        change, stamp, name = _number(row.get("f3")), _timestamp(row.get("f124"), now), row.get("f14")
        if change is None or stamp is None or not isinstance(name, str) or not name.strip():
            continue
        if not re.fullmatch(r"BK[0-9]{4,6}", row["f12"]):
            continue
        observations.append(
            {
                "code": row["f12"],
                "name": redact_source_text(name.strip()[:60]),
                "change_pct": change,
                "data_as_of": stamp.isoformat(timespec="seconds"),
                "source_url": _SECTOR_PAGE,
            }
        )
    return observations


async def _sina_sectors():
    try:
        async with public_network.async_client(timeout=4.0, headers=_SINA_HEADERS) as client:
            raw, quotes = await asyncio.gather(
                read_public_bytes(client, _SINA_SECTOR_QUOTES),
                _cached("sina_session", _read_sina_index_quotes),
            )
        stamp = _sina_session_stamp(quotes)
        if stamp is None:
            return []
        try:
            script = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            script = raw.decode("gb18030")
        payload = json.loads(script.partition("=")[2].strip().removesuffix(";"))
    except _SOURCE_ERRORS:
        return []
    if not isinstance(payload, dict):
        return []
    observations = []
    for code, item in payload.items():
        if not re.fullmatch(r"new_[a-z0-9]+", code) or not isinstance(item, str):
            continue
        cells = item.split(",")
        if len(cells) < 6 or cells[0] != code:
            continue
        name = cells[1].strip()
        change = _number(cells[5])
        if name and change is not None:
            observations.append(
                {
                    "code": code,
                    "name": redact_source_text(name[:60]),
                    "change_pct": change,
                    "data_as_of": stamp,
                    "source_url": _SINA_SECTOR_PAGE,
                }
            )
    return observations


def _sectors_on_day(rows, day):
    return [row for row in rows if row["data_as_of"][:10] == day]


async def _collect_sectors(day=None):
    eastmoney = await _cached("sectors", _eastmoney_sectors)
    observations = _sectors_on_day(eastmoney, day) if day else eastmoney
    if observations:
        return observations
    sina = await _cached("sina_sectors", _sina_sectors)
    return _sectors_on_day(sina, day) if day else sina


async def _refresh(key, read):
    global _LAST_SNAPSHOT
    value = await read()
    now = time.monotonic()
    if key == "snapshot":
        if value["advancers"] is not None:
            _LAST_SNAPSHOT = (now, value)
        elif _LAST_SNAPSHOT and now - _LAST_SNAPSHOT[0] < _MAX_STALE_SECONDS:
            value = {**_LAST_SNAPSHOT[1], "status": "stale", "stale": True}
    _CACHE[key] = (now, value)
    return value


_SOURCE_READS = {
    "snapshot": _collect_snapshot,
    "sectors": _eastmoney_sectors,
    "sina_sectors": _sina_sectors,
    "sina_session": _read_sina_index_quotes,
}
_AUTOPILOT_QUOTES = fetch_autopilot_quotes


def _use_managed_cache():
    return (
        public_network.async_client is _PUBLIC_ASYNC_CLIENT
        and fetch_autopilot_quotes is _AUTOPILOT_QUOTES
        and _collect_snapshot is _SOURCE_READS["snapshot"]
        and _eastmoney_sectors is _SOURCE_READS["sectors"]
        and _sina_sectors is _SOURCE_READS["sina_sectors"]
        and _read_sina_index_quotes is _SOURCE_READS["sina_session"]
    )


async def _cached(key, read):
    if _use_managed_cache():
        now = datetime.now(MARKET_TZ)
        live = in_market_hours(now)
        ttl = 45.0 if live else 600.0
        return await _SOURCE_CACHE.get_or_fetch(
            (key, now.date(), live, read, httpx.AsyncClient),
            fresh_ttl=ttl,
            swr_ttl=ttl,
            loader=lambda: _refresh(key, read),
            allow_background_refresh=False,
            mark_cached=False,
            can_cache=lambda result: (
                result["advancers"] is not None and result["status"] != "stale"
                if key == "snapshot"
                else bool(result)
            ),
        )

    cached = _CACHE.get(key)
    ttl = _CACHE_TTL
    if cached is not None and (
        (key == "snapshot" and cached[1].get("advancers") is None) or (key != "snapshot" and not cached[1])
    ):
        ttl = 5
    if cached and time.monotonic() - cached[0] < ttl:
        return cached[1]
    task = _INFLIGHT.get(key)
    if task is None or task.done() or task.get_loop() is not asyncio.get_running_loop():
        task = asyncio.create_task(_refresh(key, read))
        _INFLIGHT[key] = task
    return await asyncio.shield(task)


async def fetch_market_breadth_sentiment(*, include_sectors: bool = True) -> dict:
    """Read a bounded public cross-section, keeping unavailable fields explicit."""
    if not _use_managed_cache():
        return await _collect_breadth(include_sectors)
    now = datetime.now(MARKET_TZ)
    live = in_market_hours(now)
    return await _RESULT_CACHE.get_or_fetch(
        (include_sectors, now.date(), live, httpx.AsyncClient),
        fresh_ttl=45.0 if live else 600.0,
        swr_ttl=240.0 if live else 3600.0,
        loader=lambda: _collect_breadth(include_sectors),
        mark_cached=False,
        can_cache=lambda result: (
            result["advancers"] is not None
            and result["status"] != "stale"
            and (not include_sectors or result["leading_sectors"] is not None)
        ),
    )


async def _collect_breadth(include_sectors: bool) -> dict:
    if not include_sectors:
        return dict(await _cached("snapshot", _collect_snapshot))
    snapshot, sectors = await asyncio.gather(_cached("snapshot", _collect_snapshot), _collect_sectors())
    day = (snapshot["data_as_of"] or "")[:10]
    valid = _sectors_on_day(sectors, day)
    if day and sectors and not valid:
        valid = await _collect_sectors(day)
    missing = snapshot["unavailable_fields"] + ([] if valid else ["leading_sectors", "lagging_sectors"])
    return {
        **snapshot,
        "unavailable_fields": missing,
        "leading_sectors": sorted(valid, key=lambda row: (-row["change_pct"], row["code"]))[:5]
        if valid
        else None,
        "lagging_sectors": sorted(valid, key=lambda row: (row["change_pct"], row["code"]))[:5]
        if valid
        else None,
    }


def summarize_breadth(snapshot: dict | None) -> dict:
    snapshot = snapshot or {}
    return {
        "status": snapshot.get("status", "unavailable"),
        **{field: snapshot.get(field) for field in _SUMMARY_FIELDS},
    }


def last_breadth_summary() -> dict:
    """Return the last usable cross-section within its stale retention window."""
    snapshot = _LAST_SNAPSHOT
    if snapshot and time.monotonic() - snapshot[0] < _MAX_STALE_SECONDS:
        return summarize_breadth({**snapshot[1], "status": "stale"})
    return summarize_breadth(None)


def refreshed_breadth_summary(after: float) -> dict | None:
    snapshot = _CACHE.get("snapshot")
    return summarize_breadth(snapshot[1]) if snapshot and snapshot[0] >= after else None


async def fetch_breadth_summary() -> dict:
    return summarize_breadth(await fetch_market_breadth_sentiment(include_sectors=False))
