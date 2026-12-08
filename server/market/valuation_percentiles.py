"""Point-in-time historical PE/PB and trailing cash-distribution yield ranks."""

from __future__ import annotations

import asyncio
import json
import math
import time
from bisect import bisect_left
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from threading import Lock

import httpx

from .. import futures_signals, public_network
from ..ashare_calendar import (
    CashDistribution,
    fetch_cash_distributions,
    fetch_datacenter_rows,
    parse_source_date,
    read_public_bytes,
)
from ..market_thermometer import classify_ashare_instrument
from ..source_urls import public_source_url, redact_source_text
from .clock import MARKET_TZ
from .sensor_args import EquityValuationArgs
from .swr_cache import AsyncSWRCache
from .tencent_provider import _SINA_KLINE_URL

_KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
_DAYS_5Y = 5 * 365
_MIN_SAMPLES = 250
_MIN_SPAN_DAYS = 365
_STALE_DAYS = 10
_TIMEOUT = 2.5
_CACHE_LIMIT = 256
_CACHE_TTL = 3600
_CACHE = OrderedDict()
_CACHE_LOCK = Lock()
_RESULT_CACHE = AsyncSWRCache()
_PUBLIC_ASYNC_CLIENT = public_network.async_client
_SOURCE_ERRORS = (ValueError, httpx.HTTPError, TimeoutError)
_NO_HISTORY = "insufficient_history_samples"
_NOT_APPLICABLE = "etf_constituent_valuation_unavailable"
_NON_EQUITY = "etf_non_equity_underlying"
_NON_EQUITY_ETFS = frozenset(
    {"159001", "159003", "159005", "159934", "159937", "159972", "159980", "159981", "159985"}
)
_METRICS = ("pe_ttm", "pb", "dividend_yield")


@dataclass(frozen=True, slots=True)
class DailyValuation:
    day: date
    name: str
    pe_ttm: float | None = None
    pb: float | None = None
    close: float | None = None
    dividend_yield: float | None = None


@dataclass(frozen=True)
class ValuationHistory:
    observations: list[DailyValuation]
    source: str
    source_url: str


@dataclass(frozen=True, slots=True)
class _RankedSnapshot:
    item: dict
    observations: list[DailyValuation]
    yields: list[tuple[date, float | None]]


def _number(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _name(raw, symbol):
    return (redact_source_text(raw.strip()[:60]) or symbol) if isinstance(raw, str) else symbol


def _stock_observations(raw, symbol, start, anchor):
    by_day = {}
    for row in raw:
        day = parse_source_date(row.get("TRADE_DATE"))
        if row.get("SECURITY_CODE", symbol) != symbol or day is None or not start <= day <= anchor:
            continue
        # A stated later financial release or revision is unusable for this
        # trading date. In its absence the dated historical snapshot is evidence.
        disclosed = (
            parse_source_date(row.get(column))
            for column in ("FINANCIAL_NOTICE_DATE", "NOTICE_DATE", "PUBLISHED_AT", "VALUATION_PUBLISH_DATE")
        )
        if any(published is not None and published > day for published in disclosed):
            continue
        item = DailyValuation(
            day,
            _name(row.get("SECURITY_NAME_ABBR"), symbol),
            pe_ttm=_number(row.get("PE_TTM")),
            pb=_number(row.get("PB_MRQ")),
            close=_number(row.get("CLOSE_PRICE")),
            # Only an explicitly trailing yield is comparable across dates.
            dividend_yield=_number(row.get("DIVIDEND_YIELD_TTM")),
        )
        if any(
            item_value is not None for item_value in (item.close, item.pe_ttm, item.pb, item.dividend_yield)
        ):
            by_day[day] = item
    return sorted(by_day.values(), key=lambda row: row.day)


async def _stock_history(client, symbol, start, anchor):
    rows = await fetch_datacenter_rows(
        client,
        "RPT_VALUEANALYSIS_DET",
        symbol,
        "TRADE_DATE",
        filters=f"(TRADE_DATE>='{start}')(TRADE_DATE<='{anchor}')",
    )
    return ValuationHistory(
        _stock_observations(rows, symbol, start, anchor),
        "东方财富历史估值",
        f"https://data.eastmoney.com/gzfx/detail/{symbol}.html",
    )


async def _eastmoney_etf_observations(client, symbol, start, anchor):
    exchange = "1" if symbol.startswith("5") else "0"
    params = {
        "secid": f"{exchange}.{symbol}",
        "klt": 101,
        "fqt": 0,  # Never use today's adjustment factors for a historical request.
        "beg": start.strftime("%Y%m%d"),
        "end": anchor.strftime("%Y%m%d"),
        "lmt": 1600,
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53",
    }
    payload = json.loads(await read_public_bytes(client, _KLINE_URL, params=params))
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or data.get("code", symbol) != symbol:
        raise ValueError("invalid_fund_history")
    lines = data.get("klines")
    if not isinstance(lines, list):
        raise ValueError("invalid_fund_history_rows")
    observations = {}
    for line in lines:
        cells = line.split(",") if isinstance(line, str) else []
        if len(cells) < 3:
            continue
        day, close = parse_source_date(cells[0]), _number(cells[2])
        if day is not None and start <= day <= anchor and close is not None and close > 0:
            observations[day] = DailyValuation(day, _name(data.get("name"), symbol), close=close)
    return sorted(observations.values(), key=lambda row: row.day)


async def _etf_history(client, symbol, start, anchor):
    try:
        observations = await _eastmoney_etf_observations(client, symbol, start, anchor)
    except _SOURCE_ERRORS:
        observations = []
    if observations:
        return ValuationHistory(
            observations, "东方财富 ETF 日线", f"https://fund.eastmoney.com/{symbol}.html"
        )

    prefix = "sh" if symbol.startswith("5") else "sz"
    params = {"symbol": prefix + symbol, "scale": "240", "ma": "no", "datalen": "1600"}
    bars = json.loads(await read_public_bytes(client, _SINA_KLINE_URL, params=params))
    by_day = {}
    for bar in bars if isinstance(bars, list) else ():
        if not isinstance(bar, dict):
            continue
        day, close = parse_source_date(bar.get("day")), _number(bar.get("close"))
        if day is not None and start <= day <= anchor and close is not None and close > 0:
            by_day[day] = DailyValuation(day, symbol, close=close)
    return ValuationHistory(
        sorted(by_day.values(), key=lambda row: row.day),
        "新浪财经 ETF 日线",
        f"https://finance.sina.com.cn/fund/quotes/{symbol}/bc.shtml",
    )


def _distribution_available_at(row: CashDistribution, is_etf: bool):
    # The fund archive dates completed cash payments even when it lacks the
    # announcement timestamp. The payment date is a conservative availability bound.
    return row.published_at or (row.payment_date if is_etf else None)


def _trailing_yield(day, close, distributions, is_etf):
    if close is None or close <= 0 or distributions is None:
        return None
    earliest = day - timedelta(days=min(365, day.toordinal() - 1))
    payments = {}
    for row in distributions:
        if not earliest < row.ex_date <= day:
            continue
        available = _distribution_available_at(row, is_etf)
        # Only dateable releases count as cash known on the observation date.
        if available is None or available > day:
            continue
        # Later dated corrections replace the same payment after publication.
        key = (row.ex_date, row.record_date)
        previous = payments.get(key)
        if previous is None or available > previous[0]:
            payments[key] = (available, row.cash_per_unit)
        elif available == previous[0] and row.cash_per_unit != previous[1]:
            payments[key] = (available, None)
    values = [amount for _, amount in payments.values()]
    if any(amount is None for amount in values):
        return None
    return math.fsum(values) / close * 100


def _rank(samples, current, *, missing, insufficient, minimum=0.0, inclusive=False):
    if current is None:
        return None, missing
    clean = [(day, value) for day, value in samples if value >= minimum and (inclusive or value > minimum)]
    if len(clean) < _MIN_SAMPLES or (clean[-1][0] - clean[0][0]).days < _MIN_SPAN_DAYS:
        return None, insufficient
    value = futures_signals.empirical_percentile([number for _, number in clean], current)
    return value, "no_metric_variation" if value is None else None


def _base_item(symbol, kind):
    return {
        "symbol": symbol,
        "name": symbol,
        "asset_kind": kind,
        "date": None,
        "pe_ttm": None,
        "pe_pct_5y": None,
        "pb": None,
        "pb_pct_5y": None,
        "dividend_yield": None,
        "dividend_yield_pct_5y": None,
        "sample_count": 0,
        "span_days": 0,
        "status": "unavailable",
        "invalid_reason": None,
        "metric_reasons": {},
        "source": None,
        "source_url": None,
        "stale": False,
    }


def _unavailable(symbol, kind, reason):
    item = _base_item(symbol, kind)
    item["invalid_reason"] = reason
    item["metric_reasons"] = dict.fromkeys(_METRICS, reason)
    return item


def _build_item(symbol, kind, history: ValuationHistory | None, distributions, anchor):
    is_etf = kind in {"etf", "t0_etf"}
    if history is None or not history.observations:
        item = _unavailable(symbol, kind, _NOT_APPLICABLE if is_etf else "valuation_history_unavailable")
        if is_etf:
            item["metric_reasons"]["dividend_yield"] = "price_history_unavailable"
        return _RankedSnapshot(item, [], [])

    observations = history.observations
    latest = observations[-1]
    item = _base_item(symbol, kind)
    sample_count = len(observations)
    span_days = (latest.day - observations[0].day).days
    yield_by_date = [
        (
            row.day,
            row.dividend_yield
            if row.dividend_yield is not None and row.dividend_yield >= 0 and not is_etf
            else _trailing_yield(row.day, row.close, distributions, is_etf),
        )
        for row in observations
    ]
    yield_now = yield_by_date[-1][1]
    item.update(
        name=latest.name,
        date=latest.day.isoformat(),
        pe_ttm=latest.pe_ttm,
        pb=latest.pb,
        dividend_yield=round(yield_now, 4) if yield_now is not None else None,
        sample_count=sample_count,
        span_days=span_days,
        source=history.source,
        source_url=public_source_url(history.source_url),
        stale=(anchor - latest.day).days > _STALE_DAYS,
    )
    distribution_urls = [
        url
        for row in distributions or ()
        if row.ex_date <= latest.day
        and (available := _distribution_available_at(row, is_etf)) is not None
        and available <= latest.day
        and (url := public_source_url(row.source_url)) is not None
    ]
    if distribution_urls:
        item["distribution_source_urls"] = list(dict.fromkeys(distribution_urls))
    reasons = item["metric_reasons"]
    if sample_count < _MIN_SAMPLES or span_days < _MIN_SPAN_DAYS:
        item["invalid_reason"] = _NOT_APPLICABLE if is_etf else _NO_HISTORY
        reasons.update(dict.fromkeys(_METRICS, _NO_HISTORY))
    else:
        if not is_etf:
            item["pe_pct_5y"], reasons["pe_ttm"] = _rank(
                [(row.day, row.pe_ttm) for row in observations if row.pe_ttm is not None],
                latest.pe_ttm,
                missing="pe_ttm_unavailable",
                insufficient="insufficient_positive_pe_samples",
            )
            item["pb_pct_5y"], reasons["pb"] = _rank(
                [(row.day, row.pb) for row in observations if row.pb is not None],
                latest.pb,
                missing="pb_unavailable",
                insufficient="insufficient_positive_pb_samples",
            )
        item["dividend_yield_pct_5y"], reasons["dividend_yield"] = _rank(
            [(day, value) for day, value in yield_by_date if value is not None],
            yield_now,
            missing="dividend_yield_unavailable",
            insufficient="insufficient_dividend_yield_samples",
            inclusive=True,
        )
    if is_etf:
        reasons.update(pe_ttm=_NOT_APPLICABLE, pb=_NOT_APPLICABLE)
        item["invalid_reason"] = _NOT_APPLICABLE
    if latest.pe_ttm is not None and latest.pe_ttm <= 0:
        item["pe_pct_5y"] = None
        reasons["pe_ttm"] = "negative_or_zero_pe_loss_making"
    if latest.pb is not None and latest.pb <= 0:
        item["pb_pct_5y"] = None
        reasons["pb"] = "negative_or_zero_pb"
    item["metric_reasons"] = {metric: reason for metric, reason in reasons.items() if reason}
    item["status"] = "partial" if item["metric_reasons"] else "stale" if item["stale"] else "available"
    return _RankedSnapshot(item, observations, yield_by_date)


def _pit_series(snapshot: _RankedSnapshot, history_days: int) -> list[dict]:
    observations = snapshot.observations
    dates = [row.day for row in observations]
    is_etf = snapshot.item["asset_kind"] in {"etf", "t0_etf"}
    series = []
    for index in range(max(0, len(dates) - history_days), len(dates)):
        day = dates[index]
        earliest = day - timedelta(days=min(_DAYS_5Y, day.toordinal() - 1))
        start = bisect_left(dates, earliest, hi=index + 1)
        end = index + 1
        window = observations[start:end]
        latest = observations[index]
        row = {"date": day.isoformat()}
        for metric in ("pe_ttm", "pb"):
            current = getattr(latest, metric)
            value = None
            if not is_etf and current is not None and current > 0:
                samples = [(obs.day, v) for obs in window if (v := getattr(obs, metric)) is not None]
                value, _ = _rank(samples, current, missing=None, insufficient=None)
            row[metric + "_percentile_5y"] = value
        value, _ = _rank(
            [(d, v) for d, v in snapshot.yields[start:end] if v is not None],
            snapshot.yields[index][1],
            missing=None,
            insufficient=None,
            inclusive=True,
        )
        row["dividend_yield_percentile_5y"] = value
        series.append(row)
    return series


async def _fetch_symbol(client, symbol, kind, start, anchor):
    is_etf = kind in {"etf", "t0_etf"}
    if is_etf and (symbol.startswith(("511", "518")) or symbol in _NON_EQUITY_ETFS):
        return _RankedSnapshot(_unavailable(symbol, kind, _NON_EQUITY), [], []), True
    prices = (
        _etf_history(client, symbol, start, anchor)
        if is_etf
        else _stock_history(client, symbol, start, anchor)
    )
    history, distributions = await asyncio.gather(
        prices, fetch_cash_distributions(client, symbol, kind), return_exceptions=True
    )
    for result in (history, distributions):
        if isinstance(result, BaseException) and not isinstance(result, _SOURCE_ERRORS):
            raise result
    snapshot = _build_item(
        symbol,
        kind,
        history if isinstance(history, ValuationHistory) else None,
        distributions if isinstance(distributions, list) else None,
        anchor,
    )
    return snapshot, snapshot.item["date"] is not None and isinstance(distributions, list)


def _cached(key):
    with _CACHE_LOCK:
        saved = _CACHE.get(key)
        if saved is not None and time.monotonic() - saved[0] < _CACHE_TTL:
            _CACHE.move_to_end(key)
            return saved[1]
    return None


def _remember(key, item):
    with _CACHE_LOCK:
        _CACHE[key] = (time.monotonic(), item)
        _CACHE.move_to_end(key)
        if len(_CACHE) > _CACHE_LIMIT:
            _CACHE.popitem(last=False)


async def fetch_equity_valuation_percentiles(symbols: list[str], *, as_of=None, history_days=0):
    """Rank each metric over at most five years of eligible daily observations."""
    args = EquityValuationArgs(symbols=symbols, as_of=as_of, history_days=history_days)
    symbols = list(dict.fromkeys(args.symbols))
    anchor = date.fromisoformat(as_of) if as_of else datetime.now(MARKET_TZ).date()
    sources = (
        public_network.async_client,
        httpx.AsyncClient,
        _fetch_symbol,
        _stock_history,
        _etf_history,
        fetch_cash_distributions,
    )
    cacheable = False

    async def load():
        nonlocal cacheable
        result, cacheable = await _collect_valuation_percentiles(
            symbols, anchor, as_of, sources, args.history_days
        )
        return result

    return await _RESULT_CACHE.get_or_fetch(
        (tuple(symbols), anchor, as_of, sources, args.history_days),
        fresh_ttl=900.0,
        swr_ttl=7200.0,
        loader=load,
        allow_background_refresh=public_network.async_client is _PUBLIC_ASYNC_CLIENT,
        can_cache=lambda _: cacheable,
    )


async def _collect_valuation_percentiles(symbols, anchor, as_of, sources, history_days):
    start = anchor - timedelta(days=min(_DAYS_5Y, anchor.toordinal() - 1))
    results = {}
    pending = []
    complete = True
    for symbol in symbols:
        cached = _cached((symbol, anchor, sources))
        if cached is None:
            pending.append(symbol)
        else:
            results[symbol] = cached

    if pending:
        kinds = {symbol: classify_ashare_instrument(symbol)["asset_kind"] for symbol in pending}
        slots = asyncio.Semaphore(8)
        async with public_network.async_client(
            timeout=_TIMEOUT,
            headers={"User-Agent": "Mozilla/5.0"},
        ) as client:

            async def fetch(symbol, kind):
                async with slots:
                    return await _fetch_symbol(client, symbol, kind, start, anchor)

            tasks = {symbol: asyncio.create_task(fetch(symbol, kind)) for symbol, kind in kinds.items()}
            try:
                await asyncio.wait(tasks.values(), timeout=4.5)
            finally:
                for task in tasks.values():
                    if not task.done():
                        task.cancel()
                fetched = await asyncio.gather(*tasks.values(), return_exceptions=True)
            for symbol, outcome in zip(tasks, fetched, strict=True):
                if isinstance(outcome, asyncio.CancelledError):
                    snapshot = _RankedSnapshot(
                        _unavailable(symbol, kinds[symbol], "valuation_history_unavailable"), [], []
                    )
                    usable = False
                elif isinstance(outcome, BaseException):
                    raise outcome
                else:
                    snapshot, usable = outcome
                results[symbol] = snapshot
                if usable and snapshot.item["date"] is not None:
                    _remember((symbol, anchor, sources), snapshot)
                if not usable:
                    complete = False

    items = []
    for symbol in symbols:
        snapshot = results[symbol]
        item = snapshot.item | {"metric_reasons": dict(snapshot.item["metric_reasons"])}
        if "distribution_source_urls" in item:
            item["distribution_source_urls"] = list(item["distribution_source_urls"])
        if history_days:
            item["pit_series"] = _pit_series(snapshot, history_days)
        items.append(item)
    unavailable = [item["symbol"] for item in items if item["status"] == "unavailable"]
    if len(unavailable) == len(items):
        status = "unavailable"
    elif all(item["status"] == "available" for item in items):
        status = "available"
    elif all(item["stale"] for item in items):
        status = "stale"
    else:
        status = "partial"
    result = {
        "status": status,
        "as_of": as_of,
        "items": items,
        "unavailable_symbols": unavailable,
    }
    if not pending:
        result["cached"] = True
    return result, complete
