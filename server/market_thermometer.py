"""Bounded public market observations for the Native Agent and data provider."""

import asyncio
import math
import re
import time
import urllib.request
from collections import OrderedDict
from contextlib import suppress
from copy import deepcopy
from datetime import datetime, timedelta
from statistics import mean
from threading import Lock

from . import config, futures_workspace, public_network
from .market.chain import ProviderChain
from .market.clock import MARKET_TZ, adaptive_swr_ttls, in_market_hours, market_timestamp
from .market.factory import get_chain
from .market.models import KLine
from .market.swr_cache import AsyncSWRCache
from .market.tencent_provider import _decode_gbk, _fetch_public, _finite_float, _sina_symbol
from .market.trading_sessions import is_open, market_of, prior_sessions, session_evidence
from .work_lifecycle import get_manager

INDEXES = {"sh000001": "上证指数", "sh000300": "沪深300", "sz399006": "创业板指", "sz399001": "深证成指"}
ETF_POOL = (
    ("510300", "沪深300ETF", None),
    ("510500", "中证500ETF", None),
    ("512100", "中证1000ETF", None),
    ("510880", "红利ETF", None),
    ("512890", "红利低波ETF", None),
    ("518880", "黄金ETF", "AU"),
    ("159980", "有色金属ETF", "CU"),
    ("159985", "豆粕ETF", "M"),
    ("159981", "能源化工ETF", "SC"),
    ("513100", "纳指ETF", None),
    ("513180", "恒生科技ETF", None),
    ("513050", "中概互联网ETF", None),
    ("513500", "标普500ETF", None),
    ("512480", "半导体ETF", None),
    ("511010", "国债ETF", None),
    ("511990", "华宝添益货基", None),
)
# SZSE trading rules include commodity futures ETFs in intraday turnaround.
# https://docs.static.szse.cn/www/lawrules/rule/trade/current/W020260424690713155663.pdf#page=8
_T0 = {"518880", "518800", "159934", "159937", "159941", "159920", "159980", "159981", "159985"}
_T0_PREFIXES = ("513", "1595", "1596", "511", "159001", "159003", "159005")
_QUOTE_URL = "https://qt.gtimg.cn/q="
_QUOTE_L1: OrderedDict[tuple, tuple[float, dict]] = OrderedDict()
_QUOTE_L1_LOCK = Lock()
_QUOTE_L1_SIZE = 4096
_OBS_KLINE_CACHE: OrderedDict[tuple, tuple[float, tuple[KLine, ...]]] = OrderedDict()
_OBS_KLINE_LOCK = Lock()
_OBS_KLINE_TTL = 1800.0
_OBS_KLINE_SIZE = 512
_GET_KLINE_WITH_CACHE = ProviderChain.get_kline_with_cache
_THERMOMETER_SWR = AsyncSWRCache(max_entries=16)
_ETF_POOL_SWR = AsyncSWRCache(max_entries=16)
_HISTORY_TIMEOUT = 20
_BREADTH_WAIT_SECONDS = 2.0
_FUTURES_BENCHMARKS = ("IF", "IC", "IM", "IH", "AU", "CU", "SC", "RB", "M", "I")


def classify_ashare_instrument(code6: str) -> dict:
    code = code6.lower().removeprefix("sh").removeprefix("sz").removeprefix("bj")
    if not re.fullmatch(r"[0-9]{6}", code):
        raise ValueError("invalid A-share symbol")
    if code in _T0 or code.startswith(_T0_PREFIXES):
        board = "t0_etf"
    elif code.startswith(("51", "56", "58", "159")):
        board = "etf"
    elif code.startswith(("688", "689")):
        board = "star"
    elif code.startswith(("300", "301")):
        board = "gem"
    elif code.startswith(("8", "4", "92")):
        board = "bse"
    elif code.startswith(("00", "60")):
        board = "main"
    else:
        raise ValueError("unsupported A-share symbol")
    kind = board if board in ("etf", "t0_etf") else "stock"
    return {
        "symbol": code,
        "board": board,
        "asset_kind": kind,
        "t0": board == "t0_etf",
    }


def _number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) and result >= 0 else None
    except (ValueError, TypeError):
        return None


def _quote_is_stale(timestamp, now):
    observed = datetime.fromtimestamp(timestamp, MARKET_TZ)
    if observed > now + timedelta(minutes=1):
        return True
    if observed.date() == now.date() and now.weekday() < 5:
        if (9, 35) <= (now.hour, now.minute) < (11, 30) or (13, 5) <= (now.hour, now.minute) < (15, 0):
            return now - observed > timedelta(minutes=5)
        return False
    off_session = now.weekday() >= 5 or (now.hour, now.minute) < (9, 35)
    return not (off_session and 0 <= (now.date() - observed.date()).days <= 10)


def _session_fraction(timestamp: float | None) -> float:
    """Return the elapsed share of regular trading minutes for a quote."""
    if timestamp is None:
        return 1.0
    observed = datetime.fromtimestamp(timestamp, MARKET_TZ)
    minutes = observed.hour * 60 + observed.minute
    if observed.weekday() >= 5 or minutes < 570 or minutes >= 900:
        return 1.0
    if minutes <= 690:
        elapsed = minutes - 570
    elif minutes < 780:
        elapsed = 120.0
    else:
        elapsed = 120.0 + (minutes - 780)
    return max(5.0, min(240.0, elapsed)) / 240.0


def compute_intraday_vol_pace_ratio(
    volume: float | None, avg_volume_5d: float | None, timestamp: float | None
) -> float | None:
    """Compare the projected session volume with the recent daily average."""
    if volume is not None and avg_volume_5d is not None and avg_volume_5d > 0:
        return round((volume / _session_fraction(timestamp)) / avg_volume_5d, 4)
    return None


def _volume_price_signal(*, bullish: bool, bearish: bool, pace_ratio: float) -> str:
    if bullish and pace_ratio <= 0.75:
        return "price_up_volume_down"
    if bearish and pace_ratio >= 1.35:
        return "price_down_volume_up"
    if bullish and pace_ratio >= 1.25:
        return "volume_price_confirm_up"
    if bearish and pace_ratio <= 0.75:
        return "volume_price_confirm_down"
    return "neutral"


def classify_volume_price_divergence(change_pct: float | None, pace_ratio: float | None) -> str | None:
    if change_pct is None or pace_ratio is None:
        return None
    return _volume_price_signal(bullish=change_pct >= 0.8, bearish=change_pct <= -0.8, pace_ratio=pace_ratio)


def _fetch_quotes(symbols):
    aliases = {_sina_symbol(symbol): symbol for symbol in symbols}
    uri = _QUOTE_URL + ",".join(aliases)
    try:
        raw = _decode_gbk(_fetch_public(urllib.request.Request(uri), 2.5, max_bytes=65536))
    except Exception:
        return {}
    out = {}
    now = datetime.now(MARKET_TZ)
    for match in re.finditer(r'v_(\w+)="([^"]*)"', raw):
        exchange_symbol, payload = match.groups()
        if exchange_symbol not in aliases:
            continue
        parts = payload.split("~")
        if len(parts) < 38:
            continue
        price, prev = _number(parts[3]), _number(parts[4])
        timestamp = market_timestamp(parts[30], "%Y%m%d%H%M%S")
        if not price or not timestamp:
            continue
        volume, turnover = _number(parts[6]), _number(parts[37])
        symbol = aliases[exchange_symbol]
        data_as_of = datetime.fromtimestamp(timestamp, MARKET_TZ).isoformat(timespec="seconds")
        iopv = None
        if len(parts) > 78 and symbol not in INDEXES:
            with suppress(ValueError):
                if classify_ashare_instrument(symbol)["asset_kind"] in {"etf", "t0_etf"}:
                    iopv = _number(parts[78])
        premium_discount = 100.0 * (price / iopv - 1.0) if iopv else None
        out[symbol] = {
            "price": price,
            "previous_close": prev,
            "name": parts[1][:80],
            "change_pct": round(100 * (price / prev - 1), 4) if prev else None,
            "volume": volume * 100 if volume is not None else None,
            "turnover_yi": turnover / 10000 if turnover is not None else None,
            "float_market_cap": _number(parts[44]) if len(parts) > 44 else None,
            "pe_ttm": _finite_float(parts[39]) if len(parts) > 39 else None,
            "pb": _finite_float(parts[46]) if len(parts) > 46 else None,
            "data_timestamp": timestamp,
            "data_as_of": data_as_of,
            "iopv": round(iopv, 4) if iopv else None,
            "premium_discount_pct": round(premium_discount, 4)
            if premium_discount is not None and math.isfinite(premium_discount)
            else None,
            "iopv_as_of": data_as_of if iopv else None,
            "source_url": _QUOTE_URL + exchange_symbol,
            "status": "stale" if _quote_is_stale(timestamp, now) else "available",
        }
    return out


async def _fetch_quote_batches(symbols):
    batches = await asyncio.gather(
        *(
            get_manager().run_blocking("market", _fetch_quotes, symbols[i : i + 50])
            for i in range(0, len(symbols), 50)
        )
    )
    return {symbol: quote for batch in batches for symbol, quote in batch.items()}


async def fetch_autopilot_quotes(symbols: list[str]) -> dict[str, dict]:
    """Read bounded batches of public equity, index, and ETF quotes."""
    valid = tuple(dict.fromkeys(s for s in symbols if re.fullmatch(r"(?:sh|sz|bj)?[0-9]{6}", s)))
    if not valid:
        return {}
    if len({_sina_symbol(symbol) for symbol in valid}) < len(valid):
        # Preserve the source parser's batching when multiple spellings share an exchange alias.
        return await _fetch_quote_batches(valid)

    # Function objects keep source overrides isolated even if Python would reuse their ids.
    source = (
        _fetch_quotes,
        _fetch_public,
        public_network.sync_client,
        urllib.request.urlopen,
        public_network.delegated(),
    )
    now = time.monotonic()
    ttl = 3.0 if in_market_hours(datetime.now(MARKET_TZ)) else 15.0
    quotes, missing = {}, []
    with _QUOTE_L1_LOCK:
        for symbol in valid:
            key = (*source, symbol)
            entry = _QUOTE_L1.get(key)
            if entry is not None and now - entry[0] <= ttl:
                _QUOTE_L1.move_to_end(key)
                quotes[symbol] = deepcopy(entry[1])
            else:
                missing.append(symbol)
    if missing:
        fetched = await _fetch_quote_batches(missing)
        now = time.monotonic()
        with _QUOTE_L1_LOCK:
            for symbol, quote in fetched.items():
                if quote.get("status") == "available":
                    key = (*source, symbol)
                    _QUOTE_L1[key] = (now, deepcopy(quote))
                    _QUOTE_L1.move_to_end(key)
                    if len(_QUOTE_L1) > _QUOTE_L1_SIZE:
                        _QUOTE_L1.popitem(last=False)
        quotes.update(fetched)
    return {symbol: quotes[symbol] for symbol in valid if symbol in quotes}


def reset_thermometer_caches_for_tests() -> None:
    with _QUOTE_L1_LOCK:
        _QUOTE_L1.clear()
    with _OBS_KLINE_LOCK:
        _OBS_KLINE_CACHE.clear()
    _THERMOMETER_SWR.clear()
    _ETF_POOL_SWR.clear()


def _t0_flag(symbol: str) -> bool | None:
    if symbol in INDEXES:
        return None
    try:
        return classify_ashare_instrument(symbol)["t0"]
    except ValueError:
        return None


def _history_status(rows, quote_date, stale, market):
    """Certify the entire window, including duplicates at the oldest boundary."""
    if stale:
        return "stale_history"
    end = datetime.fromisoformat(quote_date).date()
    if is_open(market, end) is not True:
        return "coverage_gap"
    if len(rows) < 20:
        return "missing_history"
    expected = prior_sessions(market, end, 20)
    if len(expected) != 20:
        return "coverage_gap"
    days = [datetime.fromtimestamp(bar.timestamp, MARKET_TZ).date() for bar in rows]
    if days[-20:] != expected[::-1] or any(d >= expected[-1] for d in days[:-20]):
        return "coverage_gap"
    if not all(math.isfinite(bar.close) and bar.close > 0 for bar in rows[-20:]):
        return "missing_history"
    if not all(math.isfinite(bar.volume) and bar.volume > 0 for bar in rows[-5:]):
        return "missing_volume"
    return "complete"


async def _prior_day_bars(symbol, quote_date, history_limit, deadline, history_slots):
    try:
        chain = get_chain()
        method = chain.get_kline_with_cache
    except Exception:
        return (), None
    cache_key = None
    if getattr(method, "__func__", None) is _GET_KLINE_WITH_CACHE:
        # A different chain or method must never reuse these bars.
        cache_key = (config.DATA_DIR, chain, _GET_KLINE_WITH_CACHE, symbol, quote_date, history_limit)
        now = time.monotonic()
        with _OBS_KLINE_LOCK:
            entry = _OBS_KLINE_CACHE.get(cache_key)
            if entry is not None and now - entry[0] <= _OBS_KLINE_TTL:
                _OBS_KLINE_CACHE.move_to_end(cache_key)
                return entry[1], False
    try:
        async with asyncio.timeout_at(deadline), history_slots:
            bars, stale, _ = await method(symbol, period="1d", limit=history_limit, adjustment="none")
    except Exception:
        return (), None
    rows = tuple(
        bar
        for bar in bars
        if datetime.fromtimestamp(bar.timestamp, MARKET_TZ).date().isoformat() < quote_date
    )
    if (
        cache_key is not None
        and stale is False
        and _history_status(rows, quote_date, stale, market_of(symbol)) == "complete"
    ):
        with _OBS_KLINE_LOCK:
            _OBS_KLINE_CACHE[cache_key] = (time.monotonic(), rows)
            _OBS_KLINE_CACHE.move_to_end(cache_key)
            if len(_OBS_KLINE_CACHE) > _OBS_KLINE_SIZE:
                _OBS_KLINE_CACHE.popitem(last=False)
    return rows, stale


async def _observations(items, *, history_limit=22):
    session_day = datetime.now(MARKET_TZ).date()
    symbols = [symbol for symbol, _ in items]
    quotes = await fetch_autopilot_quotes(symbols)
    deadline = asyncio.get_running_loop().time() + _HISTORY_TIMEOUT
    history_slots = asyncio.Semaphore(16)

    async def row(symbol, name):
        quote = quotes.get(symbol, {})
        result = {
            "symbol": symbol,
            "name": name,
            "status": "unavailable",
            "price": None,
            "change_pct": None,
            "iopv": None,
            "premium_discount_pct": None,
            "iopv_as_of": None,
            "ma20": None,
            "above_ma20": None,
            "ma20_dist_pct": None,
            "vol_ratio_5d": None,
            "intraday_vol_pace_ratio": None,
            "volume_price_divergence": None,
            "drawdown_20d_pct": None,
            "range_pct_5y": None,
            "futures_pct_5y": None,
            "t0_eligible": _t0_flag(symbol),
            **quote,
            "session_evidence": session_evidence(market_of(symbol), session_day),
            "history_status": "missing_history",
            "history_stale": None,
            "kline_data_as_of": None,
        }
        if not quote:
            return result
        quote_date = (quote.get("data_as_of") or "")[:10]
        if (
            not quote_date
            or is_open(market_of(symbol), datetime.fromisoformat(quote_date).date()) is not True
        ):
            result["history_status"] = "coverage_gap"
            return result
        rows, stale = await _prior_day_bars(symbol, quote_date, history_limit, deadline, history_slots)
        result["history_stale"] = stale
        result["history_status"] = _history_status(rows, quote_date, stale, market_of(symbol))
        rows = tuple(bar for bar in rows if math.isfinite(bar.close) and bar.close > 0)
        if not rows:
            return result
        latest = rows[-1]
        date = datetime.fromtimestamp(latest.timestamp, MARKET_TZ).date()
        result["kline_data_as_of"] = date.isoformat()
        result["kline_source_url"] = latest.provenance.source_url if latest.provenance else None
        if stale is not False or (
            (datetime.fromisoformat(quote_date).date() - date).days > 7
            and result["history_status"] != "complete"
        ):
            return result
        avg_volume = (
            mean(item.volume for item in rows[-5:])
            if len(rows) >= 5 and all(math.isfinite(item.volume) and item.volume > 0 for item in rows[-5:])
            else None
        )
        pace_ratio = compute_intraday_vol_pace_ratio(
            quote.get("volume"), avg_volume, quote.get("data_timestamp")
        )
        if result["history_status"] == "complete" and pace_ratio is None:
            result["history_status"] = "missing_volume"
        result["intraday_vol_pace_ratio"] = pace_ratio
        result["volume_price_divergence"] = classify_volume_price_divergence(
            quote.get("change_pct"), pace_ratio
        )
        if len(rows) < 20:
            return result
        ma20 = mean(item.close for item in rows[-20:])
        price = quote["price"]
        high20 = max(item.close for item in rows[-20:])
        price_rank = None
        if (date - datetime.fromtimestamp(rows[0].timestamp, MARKET_TZ).date()).days >= 5 * 365 - 30:
            price_rank = 100 * sum(item.close <= price for item in rows) / len(rows)
        return {
            **result,
            "ma20": ma20,
            "above_ma20": price > ma20,
            "ma20_dist_pct": round(100 * (price / ma20 - 1), 3),
            "close_high_20d": high20,
            "drawdown_20d_pct": round(max(0.0, 100 * (1 - price / high20)), 3),
            "vol_ratio_5d": pace_ratio,
            "range_pct_5y": price_rank,
        }

    return list(await asyncio.gather(*(row(symbol, name) for symbol, name in items)))


async def fetch_symbol_observations(symbols: list[str], *, history_limit: int = 22) -> list[dict]:
    """Return up to thirty rows. Quote status is independent of history_status,
    history_stale and kline_data_as_of. Only complete history may drive ranking.
    """
    if not 1 <= len(symbols) <= 30:
        raise ValueError("expected 1 to 30 A-share or ETF symbols")
    items = []
    for symbol in symbols:
        if not isinstance(symbol, str) or not re.fullmatch(r"[0-9]{6}", symbol):
            raise ValueError("invalid A-share symbol")
        code = classify_ashare_instrument(symbol)["symbol"]
        items.append((code, code))
    return await _observations(items, history_limit=history_limit)


def market_regime_tag(above_ma20_count, volume_ratio):
    if above_ma20_count == 3 and volume_ratio >= 1:
        return "趋势扩张"
    if above_ma20_count <= 1 and volume_ratio < 1:
        return "缩量防守"
    return "结构轮动"


def _cached_etf_flows():
    from .etf_flows import peek_cached_flow_summary

    return peek_cached_flow_summary()


def _with_etf_divergences(thermometer):
    previews = _cached_etf_flows()
    signals = [
        previews[code]
        for code, _, _ in ETF_POOL
        if code in previews and previews[code]["divergence_code"] == "bullish_share_divergence"
    ]
    return {**thermometer, "smart_money_divergences": signals}


async def _bounded_breadth_summary():
    from . import market_breadth

    refresh = get_manager().start("market", lambda _lease: market_breadth.fetch_breadth_summary())
    waiter = asyncio.create_task(refresh.wait_result())
    try:
        done, _ = await asyncio.wait({waiter}, timeout=_BREADTH_WAIT_SECONDS)
        return waiter.result() if done else market_breadth.last_breadth_summary()
    finally:
        # The handle shields the running refresh so dropping this waiter does not stop it.
        if not waiter.done():
            waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)


def _with_breadth(thermometer, breadth):
    return {
        **thermometer,
        "up_count": breadth["advancers"],
        "down_count": breadth["decliners"],
        "limit_up_count": breadth["limit_up_count"],
        "limit_down_count": breadth["limit_down_count"],
        "breadth_summary": breadth,
    }


async def _load_market_thermometer():
    indexes, wind_vane, breadth = await asyncio.gather(
        _observations(list(INDEXES.items())),
        get_manager().run_blocking("market", extract_futures_wind_vane),
        _bounded_breadth_summary(),
    )
    primary = indexes[:3]
    available = [row for row in primary if row["status"] == "available" and row["above_ma20"] is not None]
    amounts = [indexes[index].get("turnover_yi") for index in (0, 3)]
    turnover = (
        round(sum(amounts), 2)
        if all(amount is not None for amount in amounts)
        and all(indexes[index]["status"] == "available" for index in (0, 3))
        else None
    )
    ratio = indexes[0]["vol_ratio_5d"] if indexes[0]["status"] == "available" else None
    tag = None
    if len(available) == 3 and ratio is not None:
        tag = market_regime_tag(sum(row["above_ma20"] for row in available), ratio)
    result = {
        "status": "available"
        if tag
        else "stale"
        if any(row["status"] == "stale" for row in primary)
        else "unavailable",
        "regime_tag": tag,
        "summary_cn": f"{sum(row['above_ma20'] for row in available)}/3 个指数高于 MA20，上证量比 {ratio:.2f}。"
        if tag
        else "指数行情、均线或量能数据不足，暂无法判断市场水温。",
        "indexes": [{**row, "close": row["price"]} for row in primary],
        "turnover_yi": turnover,
        "vol_vs_mavol5_ratio": ratio,
        "futures_wind_vane": wind_vane,
    }
    return _with_breadth(result, breadth)


def _linked_futures():
    # universe uses in-process observations and cached series, with no forced refresh.
    try:
        return {row["symbol"]: row for row in futures_workspace.cached_universe_with_basis()["products"]}
    except Exception:
        return {}


def extract_futures_wind_vane(linked: dict | None = None, limit: int = 8) -> list[dict]:
    """Summarize observed futures benchmarks without refreshing public sources."""
    if linked is None:
        try:
            linked = _linked_futures()
        except Exception:
            return []
    if not isinstance(linked, dict) or type(limit) is not int or limit < 1:
        return []
    result = []
    for symbol in dict.fromkeys((*_FUTURES_BENCHMARKS, *linked)):
        row = linked.get(symbol)
        if not isinstance(row, dict):
            continue
        preview = row.get("quote_preview")
        if not isinstance(preview, dict):
            preview = {}
        basis = row.get("basis_preview")
        if not isinstance(basis, dict) or not basis.get("status"):
            basis = {"status": "unavailable"}
        receipt = row.get("warehouse_receipt")
        has_receipt = isinstance(receipt, dict) and receipt.get("status") == "collected"
        if preview.get("close") is None and basis["status"] not in ("collected", "stale") and not has_receipt:
            continue
        item = {
            "symbol": symbol,
            "name": row.get("name") or symbol,
            "price": preview.get("close"),
            "change_pct": preview.get("change_pct"),
            "roll_adjusted_change_pct": preview.get("roll_adjusted_change_pct"),
            "roll_adjusted_ret_20d_pct": preview.get("roll_adjusted_ret_20d_pct"),
            "roll_event_detected": preview.get("roll_event_detected", False),
            "pct_5y": preview.get("pct_5y"),
            "data_as_of": preview.get("data_as_of"),
            "basis_preview": basis,
        }
        if has_receipt:
            item["warehouse_receipt"] = receipt.copy()
        result.append(item)
        if len(result) == limit:
            break
    return result


async def _load_curated_etf_pool():
    rows, linked = await asyncio.gather(
        _observations([(code, name) for code, name, _ in ETF_POOL], history_limit=1260),
        get_manager().run_blocking("market", _linked_futures),
    )
    result = []
    for row, (code, _, future) in zip(rows, ETF_POOL, strict=True):
        contract = linked.get(future, {})
        preview = contract.get("quote_preview") or {}
        basis = contract.get("basis_preview") or {"status": "unavailable"}
        result.append(
            {
                **row,
                "t0_eligible": classify_ashare_instrument(code)["t0"],
                "zero_stamp_duty": True,
                "linked_future": future,
                "futures_pct_5y": preview.get("pct_5y"),
                "futures_data_as_of": preview.get("data_as_of"),
                "futures_basis": basis,
            }
        )
    return result


def _snapshot_sources():
    return (
        _observations,
        fetch_autopilot_quotes,
        _fetch_quotes,
        _fetch_public,
        get_chain,
        ProviderChain.get_kline_with_cache,
        _linked_futures,
        futures_workspace.cached_universe_with_basis,
        futures_workspace.universe,
        public_network.sync_client,
        public_network.async_client,
        urllib.request.urlopen,
    )


_SNAPSHOT_SOURCES = _snapshot_sources()


async def fetch_market_thermometer():
    from . import market_breadth

    async def load():
        started = time.monotonic()
        return {**await _load_market_thermometer(), "_cache_started": started}

    sources = _snapshot_sources()
    fresh, swr = adaptive_swr_ttls(25.0, 110.0, now=datetime.now(MARKET_TZ))
    thermometer = await _THERMOMETER_SWR.get_or_fetch(
        (
            config.DATA_DIR,
            sources,
            _load_market_thermometer,
            extract_futures_wind_vane,
            _bounded_breadth_summary,
            market_breadth.fetch_breadth_summary,
        ),
        fresh_ttl=fresh,
        swr_ttl=swr,
        loader=load,
        allow_background_refresh=sources == _SNAPSHOT_SOURCES,
        mark_cached=False,
    )
    if (breadth := market_breadth.refreshed_breadth_summary(thermometer.pop("_cache_started"))) is not None:
        thermometer = _with_breadth(thermometer, breadth)
    return _with_etf_divergences(thermometer)


async def fetch_curated_etf_pool():
    sources = _snapshot_sources()
    fresh, swr = adaptive_swr_ttls(30.0, 110.0, now=datetime.now(MARKET_TZ))
    result = await _ETF_POOL_SWR.get_or_fetch(
        (config.DATA_DIR, sources, _load_curated_etf_pool),
        fresh_ttl=fresh,
        swr_ttl=swr,
        loader=_load_curated_etf_pool,
        allow_background_refresh=sources == _SNAPSHOT_SOURCES,
        mark_cached=False,
        can_cache=lambda rows: any(row["status"] == "available" for row in rows),
    )
    previews = _cached_etf_flows()
    return [
        {**row, "share_flow": previews[row["symbol"]]} if row["symbol"] in previews else row for row in result
    ]
