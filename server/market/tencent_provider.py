"""Tencent quote and public financial data provider.

Uses Tencent for real-time quotes, Sina for daily K-line and financial
indicators, and Eastmoney for quarterly financial reports.
"""

import asyncio
import bisect
import json
import logging
import math
import re
import threading
import time
import urllib.parse
import urllib.request
from collections import OrderedDict
from datetime import date, datetime

from .. import public_network
from ..work_lifecycle import LifecycleError, get_manager
from .clock import MARKET_TZ, market_timestamp
from .models import Fundamentals, KLine, KLineProvenance, PriceAdjustment, Quote, SearchHit
from .pit_disclosure import _disclosure_date, filing_inputs
from .provider import ProviderNotFound, ProviderUnavailable
from .resample import daily_fetch_limit, resample_kline

log = logging.getLogger("stock-app")

_STDLIB_URLOPEN = urllib.request.urlopen
_TENCENT_URL = "https://qt.gtimg.cn/q="
_TENCENT_SEARCH_URL = "https://smartbox.gtimg.cn/s3/?v=2&t=all&c=1&q="
_TENCENT_SEARCH_TIMEOUT = 2.5
_TENCENT_SEARCH_MAX_BYTES = 64 * 1024
_TENCENT_SEARCH_HINT = re.compile(
    r'^[ \t]*(?:var[ \t]+)?v_hint[ \t]*=[ \t]*"((?:[^"\\\r\n]|\\.)*)"[ \t]*(?:;[ \t]*)?\r?$',
    re.MULTILINE,
)
_TENCENT_SEARCH_KINDS = {"GP-A", "ETF", "LOF", "KJ-LOF", "FJ", "ZS"}
_SINA_INDICATORS_URL = "https://hq.sinajs.cn/list="
_SINA_INDICATOR_ROW = re.compile(r'var\s+hq_str_((?:sh|sz|bj)[0-9]{6})_i\s*=\s*"([^"\r\n]*)"')
_EASTMONEY_FINANCIALS_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_EASTMONEY_FINANCIALS_COLUMNS = (
    "SECURITY_CODE,REPORT_DATE,REPORT_YEAR,NOTICE_DATE,UPDATE_DATE,KCFJCXSYJLR,KCFJCXSYJLRTZ,"
    "DJD_DEDUCTDPNP_YOY,PARENTNETPROFIT,ROEJQ,TOTAL_EQUITY_PK,TOTALOPERATEREVE"
)
_QUARTER_BY_END = {(3, 31): 1, (6, 30): 2, (9, 30): 3, (12, 31): 4}
_FINANCIALS_TIMEOUT = 2.5
_EASTMONEY_CHUNK_TIMEOUT = 2.2
_FINANCIALS_TTL = 600.0
_FINANCIALS_CACHE_LIMIT = 4096
_FINANCIALS_CACHE: OrderedDict[tuple[str, str], tuple[float, dict]] = OrderedDict()
_FINANCIALS_LOCK = threading.Lock()
_SINA_KLINE_URL = (
    "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData"
)
# Sina's futures daily series is the source already used by futures_snapshot.
_SINA_FUTURES_KLINE_URL = (
    "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/=/InnerFuturesNewService.getDailyKLine"
)
_SINA_FQ_URL = "https://finance.sina.com.cn/realstock/company/{symbol}/{adjustment}.js"
_FACTOR_PAIR_RE = re.compile(
    r'["\']?d["\']?\s*:\s*["\'](\d{4}-\d{2}-\d{2})["\'][^}]*?["\']?f["\']?\s*:\s*["\']?([0-9]+(?:\.[0-9]+)?)["\']?'
)
_FACTOR_CACHE: dict[tuple[str, str], tuple[float, list[str], list[float]]] = {}
_FACTOR_LOCK = threading.Lock()
_FACTOR_TTL = 600.0
# Continuous futures codes (product letters + "0") are not A-share tickers.
_FUTURES_CONTINUOUS_RE = re.compile(r"^[A-Za-z]{1,2}0$")
_EXCHANGE_TRADED_FUND_RE = re.compile(r"(?:5[01268][0-9]{4}|159[0-9]{3}|16[0-9]{4})")
_ASHARE_EQUITY_RE = re.compile(
    r"(?:00[0-9]{4}|30[01][0-9]{3}|60[0-9]{4}|68[89][0-9]{3}|[48][0-9]{5}|92[0-9]{4})"
)
MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_FUTURES_BODY_BYTES = 4 * 1024 * 1024


def is_futures_continuous_ticker(ticker: str) -> bool:
    """Return whether ``ticker`` names a continuous futures series (e.g. ``RB0``)."""
    return bool(_FUTURES_CONTINUOUS_RE.match(ticker.strip()))


def _futures_series_payload_is_empty(raw: str) -> bool:
    """Sina answers an unknown product with a JSONP wrapper around ``null``."""
    text = raw.strip()
    if text.startswith("/*"):
        end = text.find("*/", 2, 512)
        if end >= 0:
            text = text[end + 2 :].strip()
    if text.startswith("=(") and text.endswith(");"):
        text = text[2:-2].strip()
    return text in {"", "null"}


def _fetch_public(req, timeout, max_bytes: int | None = None):
    """One owned HTTPS read, with no environment proxy, redirect or retry."""
    # Resolve the cap at call time so the module constant stays patchable.
    cap = MAX_BODY_BYTES if max_bytes is None else max_bytes
    if not public_network.delegated() and urllib.request.urlopen is not _STDLIB_URLOPEN:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read(cap + 1)
        if len(raw) > cap:
            raise ProviderUnavailable("market public source response too large")
        return raw
    with (
        public_network.sync_client(timeout=timeout) as client,
        client.stream("GET", req.full_url, headers=dict(req.header_items())) as response,
    ):
        if response.status_code != 200:
            raise ProviderUnavailable("market public source HTTP failure")
        parts, size = [], 0
        for part in response.iter_bytes():
            size += len(part)
            if size > cap:
                raise ProviderUnavailable("market public source response too large")
            parts.append(part)
        return b"".join(parts)


def _sina_symbol(ticker: str) -> str:
    """Use an explicit exchange prefix or infer it from the A-share/ETF code."""
    if re.fullmatch(r"(?:sh|sz|bj)\d{6}", ticker, re.I):
        return ticker.lower()
    if "." in ticker:
        return ticker.lower()
    if ticker.startswith(("5", "6")):
        return "sh" + ticker
    if ticker.startswith(("0", "3")):
        return "sz" + ticker
    if ticker.startswith(("4", "8", "92")):
        return "bj" + ticker
    return "sz" + ticker


def _tencent_prefix(ticker: str) -> str:
    """'002050' → 'sz002050', '600519' → 'sh600519'."""
    if ticker.startswith(("5", "6")):
        return "sh" + ticker
    if ticker.startswith(("4", "8", "92")):
        return "bj" + ticker
    return "sz" + ticker


def _decode_gbk(raw: bytes) -> str:
    """Tencent returns GBK-encoded data. Decode to UTF-8 str."""
    try:
        return raw.decode("gbk")
    except Exception:
        return raw.decode("utf-8", errors="replace")


def _fetch_tencent_search(query: str, market: str | None, limit: int) -> list[SearchHit]:
    url = _TENCENT_SEARCH_URL + urllib.parse.quote(query, safe="")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    raw = _fetch_public(req, _TENCENT_SEARCH_TIMEOUT, _TENCENT_SEARCH_MAX_BYTES)
    try:
        body = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        body = _decode_gbk(raw)
    hint = _TENCENT_SEARCH_HINT.search(body)
    if not hint:
        return []

    hits: dict[str, tuple[bool, SearchHit]] = {}
    for row in hint[1].split("^"):
        fields = row.split("~")
        if len(fields) != 5:
            continue
        exchange, code, raw_name, _, kind = fields
        if (
            exchange not in {"sh", "sz", "bj"}
            or (market is not None and exchange != market)
            or not re.fullmatch(r"[0-9]{6}", code)
            or kind not in _TENCENT_SEARCH_KINDS
        ):
            continue
        try:
            # Decode the name as a JSON string only, including Unicode escapes.
            name = json.loads(f'"{raw_name}"').strip()
        except json.JSONDecodeError:
            continue
        if not 1 <= len(name) <= 128 or re.search(r"[\ud800-\udfff]", name):
            continue
        is_index = kind == "ZS"
        # An index and a stock can share a six-digit code (e.g. 000001).
        if code not in hits or (hits[code][0] and not is_index):
            hits[code] = is_index, SearchHit(ticker=code, name=name, market=exchange.upper())

    exact = hits.pop(query, None)
    ranked = [exact[1]] if exact is not None else []
    ranked.extend(hit for _, hit in hits.values())
    return ranked[:limit]


def _fetch_tencent_quotes(codes: list[str], timeout: float = 8) -> dict:
    """Batch-fetch real-time quotes from Tencent. Returns {ticker: fields_list}."""
    if not codes:
        return {}
    prefixed = [_tencent_prefix(c) for c in codes]
    url = _TENCENT_URL + ",".join(prefixed)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        body = _decode_gbk(_fetch_public(req, timeout))
    except Exception as e:
        raise ProviderUnavailable(f"Tencent quote fetch failed: {e}") from e

    result = {}
    for line in body.strip().split("\n"):
        line = line.strip()
        if not line or "=" not in line:
            continue
        # v_sz002050="51~三花智控~002050~..."
        m = re.search(r'v_(\w+)="(.*)"', line)
        if not m:
            continue
        code_prefixed = m.group(1)
        fields = m.group(2).split("~")
        ticker = fields[2] if len(fields) > 2 else code_prefixed
        result[ticker] = fields
    return result


def _finite_float(raw: str | int | float | None) -> float | None:
    if isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _cached_financials(source: str, tickers: list[str]) -> dict[str, dict]:
    now = time.monotonic()
    result = {}
    with _FINANCIALS_LOCK:
        for ticker in tickers:
            key = (source, ticker)
            cached = _FINANCIALS_CACHE.get(key)
            if cached is not None and now - cached[0] < _FINANCIALS_TTL:
                _FINANCIALS_CACHE.move_to_end(key)
                result[ticker] = cached[1].copy()
    return result


def _store_financials(source: str, rows: dict[str, dict]) -> None:
    now = time.monotonic()
    with _FINANCIALS_LOCK:
        for ticker, row in rows.items():
            key = (source, ticker)
            _FINANCIALS_CACHE[key] = (now, row.copy())
            _FINANCIALS_CACHE.move_to_end(key)
        while len(_FINANCIALS_CACHE) > _FINANCIALS_CACHE_LIMIT:
            _FINANCIALS_CACHE.popitem(last=False)


def _fetch_sina_financial_indicators(tickers: list[str], timeout: float = 2.5) -> dict[str, dict]:
    """Read disclosed equity financials in batches, and keep valuation reads usable offline."""
    codes = [
        ticker
        for ticker in dict.fromkeys(tickers)
        if re.fullmatch(r"[0-9]{6}", ticker) and not _EXCHANGE_TRADED_FUND_RE.fullmatch(ticker)
    ]
    cached = _cached_financials("sina", codes)
    symbols = [_sina_symbol(ticker) for ticker in codes if ticker not in cached]
    result = {}
    for offset in range(0, len(symbols), 50):
        batch = symbols[offset : offset + 50]
        req = urllib.request.Request(
            _SINA_INDICATORS_URL + ",".join(f"{symbol}_i" for symbol in batch),
            headers={"Referer": "https://finance.sina.com.cn", "User-Agent": "Mozilla/5.0"},
        )
        try:
            body = _fetch_public(req, timeout).decode("gb18030")
        except Exception:
            continue
        requested = set(batch)
        for row in _SINA_INDICATOR_ROW.finditer(body):
            symbol, payload = row.groups()
            if symbol not in requested:
                continue
            parts = payload.split(",")
            if len(parts) <= 39 or (parts[30] and parts[30] != "EQA"):
                continue
            report = parts[39].split("|")
            period = report[0]
            if len(report) < 2 or not re.fullmatch(r"20\d{6}", period):
                continue
            try:
                reporting_period = date.fromisoformat(period).isoformat()
            except ValueError:
                continue
            roe = _finite_float(report[6]) if len(report) > 6 else None
            ticker = symbol[2:]
            result[ticker] = {
                "reporting_period": reporting_period,
                "net_profit": _finite_float(report[1]),
                "revenue": _finite_float(report[3]) if len(report) > 3 else None,
                "roe": roe if roe is not None else _finite_float(parts[16]),
                "original_source_url": (
                    "https://vip.stock.finance.sina.com.cn/corp/go.php/"
                    f"vFD_FinancialGuideLine/stockid/{ticker}/displaytype/4.phtml"
                ),
            }
    _store_financials("sina", result)
    return {**cached, **result}


def _compute_quarterly_inflection(rows: list[dict]) -> dict:
    """Calculate quarterly profit comparisons, trailing ROE and trailing revenue."""
    quarters = {}
    for row in rows:
        try:
            period = datetime.fromisoformat(str(row.get("REPORT_DATE", ""))).date()
        except ValueError:
            continue
        quarter = _QUARTER_BY_END.get((period.month, period.day))
        if quarter is not None:
            quarters.setdefault((period.year, quarter), (period.isoformat(), row))
    if not quarters:
        return {}

    def amount(year: int, quarter: int, field: str) -> float | None:
        return _finite_float(quarters.get((year, quarter), (None, {}))[1].get(field))

    def single_quarter(year: int, quarter: int) -> float | None:
        current = amount(year, quarter, "KCFJCXSYJLR")
        if current is None or quarter == 1:
            return current
        previous = amount(year, quarter - 1, "KCFJCXSYJLR")
        return _finite_float(current - previous) if previous is not None else None

    year, quarter = max(quarters)
    period, latest = quarters[year, quarter]

    def trailing_total(field: str, current: float | None) -> float | None:
        if current is None or quarter == 4:
            return current
        prior_annual = amount(year - 1, 4, field)
        prior_ytd = amount(year - 1, quarter, field)
        if prior_annual is None or prior_ytd is None:
            return None
        return _finite_float(current + prior_annual - prior_ytd)

    current = single_quarter(year, quarter)
    previous = single_quarter(year, quarter - 1) if quarter > 1 else single_quarter(year - 1, 4)
    prior_year = single_quarter(year - 1, quarter)
    yoy = _finite_float(latest.get("DJD_DEDUCTDPNP_YOY"))
    if yoy is None and current is not None and prior_year is not None and prior_year != 0:
        yoy = _finite_float((current - prior_year) / abs(prior_year) * 100.0)
    turnaround = None
    if current is not None and (previous is not None or prior_year is not None):
        turnaround = current > 0 and any(value is not None and value < 0 for value in (previous, prior_year))

    net_profit = _finite_float(latest.get("PARENTNETPROFIT"))
    roe = _finite_float(latest.get("ROEJQ"))
    ttm_profit = trailing_total("PARENTNETPROFIT", net_profit)
    revenue = _finite_float(latest.get("TOTALOPERATEREVE"))
    ttm_revenue = trailing_total("TOTALOPERATEREVE", revenue)

    equity = _finite_float(latest.get("TOTAL_EQUITY_PK"))
    if (equity is None or equity <= 0) and net_profit is not None and roe is not None:
        roe_fraction = roe / 100.0
        equity = _finite_float(net_profit / roe_fraction) if roe_fraction else None
    roe_ttm = (
        _finite_float(ttm_profit / equity * 100.0)
        if ttm_profit is not None and equity is not None and equity > 0
        else None
    )
    if roe_ttm is None and quarter == 4:
        roe_ttm = roe
    computed = {
        "quarterly_filings": filing_inputs(rows),
        "latest_quarter": f"{year}Q{quarter}",
        "report_period": period,
        "deducted_net_profit_yoy_pct": round(yoy, 4) if yoy is not None else None,
        "profit_turnaround": turnaround,
        "roe_ttm": round(roe_ttm, 4) if roe_ttm is not None else None,
        "reporting_period": period,
        "net_profit": net_profit,
        "roe": roe,
    }
    for raw, key in (("NOTICE_DATE", "notice_date"), ("UPDATE_DATE", "revision_date")):
        if stamp := _disclosure_date(latest.get(raw)):
            computed[key] = stamp.isoformat()
    if revenue is not None:
        computed["revenue"] = revenue
    if ttm_revenue is not None and ttm_revenue > 0:
        computed["_ttm_revenue"] = ttm_revenue
    return computed


def _fetch_eastmoney_quarterly_batch(batch: list[str], timeout: float) -> dict[str, dict]:
    quoted = ",".join(f'"{ticker}"' for ticker in batch)
    params = {
        "reportName": "RPT_F10_FINANCE_MAINFINADATA",
        "columns": _EASTMONEY_FINANCIALS_COLUMNS,
        "filter": f"(SECURITY_CODE in ({quoted}))",
        "pageNumber": "1",
        # The 210-day window can contain three quarters. Computing the oldest
        # one needs its prior-year predecessor, plus room for revised filings.
        "pageSize": str(max(30, len(batch) * 10)),
        "sortTypes": "-1",
        "sortColumns": "REPORT_DATE",
    }
    req = urllib.request.Request(
        f"{_EASTMONEY_FINANCIALS_URL}?{urllib.parse.urlencode(params)}",
        headers={"Referer": "https://data.eastmoney.com", "User-Agent": "Mozilla/5.0"},
    )
    try:
        payload = json.loads(_fetch_public(req, timeout))
    except Exception:
        return {}
    report = (
        payload.get("result") if isinstance(payload, dict) and payload.get("success", True) is True else None
    )
    rows = report.get("data") if isinstance(report, dict) else None
    if not isinstance(rows, list):
        return {}
    by_ticker = {ticker: [] for ticker in batch}
    for row in rows:
        ticker = row.get("SECURITY_CODE") if isinstance(row, dict) else None
        if isinstance(ticker, str) and ticker in by_ticker:
            by_ticker[ticker].append(row)
    out = {}
    for ticker, stock_rows in by_ticker.items():
        computed = _compute_quarterly_inflection(stock_rows)
        if computed:
            out[ticker] = computed
    return out


def _fetch_eastmoney_quarterly_financials(tickers: list[str], timeout: float = 2.5) -> dict[str, dict]:
    codes = [ticker for ticker in dict.fromkeys(tickers) if _ASHARE_EQUITY_RE.fullmatch(ticker)]
    cached = _cached_financials("eastmoney", codes)
    missing = [ticker for ticker in codes if ticker not in cached]
    # Eastmoney datacenter rejects `in (...)` filters larger than 5 symbols with code 9701.
    batches = [missing[offset : offset + 5] for offset in range(0, len(missing), 5)]
    chunk_timeout = min(timeout, _EASTMONEY_CHUNK_TIMEOUT)
    result = {}
    if len(batches) == 1:
        result.update(_fetch_eastmoney_quarterly_batch(batches[0], chunk_timeout))
    elif batches:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=min(6, len(batches))) as pool:
            for chunk in pool.map(
                lambda batch: _fetch_eastmoney_quarterly_batch(batch, chunk_timeout), batches
            ):
                result.update(chunk)
    _store_financials("eastmoney", result)
    return {**cached, **result}


def _safe_nonneg_float(raw) -> float | None:
    if raw in (None, "", "-"):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not (val >= 0) or val != val:
        return None
    return val


def parse_tencent_quote_metrics(fields: list[str]) -> dict[str, float | int | str | None]:
    """Extract standardized price, volume, turnover_rate (%), volume_ratio, float_shares, and float_market_cap."""
    price = _safe_nonneg_float(fields[3]) if len(fields) > 3 else None
    prev_close = _safe_nonneg_float(fields[4]) if len(fields) > 4 else None
    price_val = price if price is not None else 0.0
    change_pct = (
        ((price_val - prev_close) / prev_close * 100.0)
        if (prev_close and prev_close > 0 and price_val > 0)
        else None
    )
    vol_lots = _safe_nonneg_float(fields[6]) if len(fields) > 6 else None
    vol_shares = (vol_lots * 100.0) if vol_lots is not None else 0.0
    amt_wan = _safe_nonneg_float(fields[37]) if len(fields) > 37 else None
    turnover_cny = (amt_wan * 10_000.0) if amt_wan is not None else 0.0
    turnover_rate = _safe_nonneg_float(fields[38]) if len(fields) > 38 else None
    float_mcap_yi = _safe_nonneg_float(fields[44]) if len(fields) > 44 else None
    volume_ratio = _safe_nonneg_float(fields[49]) if len(fields) > 49 else None
    float_shares: float | None = None
    if float_mcap_yi and float_mcap_yi > 0 and price_val > 0:
        float_shares = round(float_mcap_yi * 1e8 / price_val, 2)
    elif turnover_rate and turnover_rate > 0 and vol_shares > 0:
        float_shares = round(vol_shares / (turnover_rate / 100.0), 2)
        if price_val > 0:
            float_mcap_yi = round(float_shares * price_val / 1e8, 2)
    data_ts = market_timestamp(fields[30], "%Y%m%d%H%M%S") if len(fields) > 30 else None
    return {
        "price": price_val,
        "change_pct": change_pct,
        "volume": vol_shares,
        "turnover": turnover_cny,
        "turnover_rate": turnover_rate,
        "volume_ratio": volume_ratio,
        "float_shares": float_shares,
        "float_market_cap": float_mcap_yi,
        "data_timestamp": data_ts,
    }


class TencentProvider:
    """Direct-HTTP provider for Tencent quotes and public financial disclosures."""

    name = "tencent"

    async def get_quote(self, ticker: str) -> Quote:
        quotes = await get_manager().run_blocking("market", _fetch_tencent_quotes, [ticker], 8)
        if ticker not in quotes:
            raise ProviderNotFound(f"tencent: no quote for {ticker}")
        return self._parse_quote(ticker, quotes[ticker])

    async def get_quotes_batch(self, tickers: list[str]) -> dict[str, Quote]:
        if not tickers:
            return {}
        quotes = await get_manager().run_blocking("market", _fetch_tencent_quotes, tickers, 8)
        result = {}
        for ticker in tickers:
            if ticker not in quotes:
                continue
            try:
                result[ticker] = self._parse_quote(ticker, quotes[ticker])
            except ProviderUnavailable:
                continue
        return result

    def _parse_quote(self, ticker: str, fields: list[str]) -> Quote:
        try:
            metrics = parse_tencent_quote_metrics(fields)
            price = float(fields[3]) if fields[3] else 0.0
            prev_close = float(fields[4]) if fields[4] else 0.0
            change = price - prev_close
            change_pct = (change / prev_close * 100.0) if prev_close else 0.0
            retrieved_at = int(time.time())
            data_timestamp = metrics["data_timestamp"]
            quote = Quote(
                ticker=ticker,
                name=fields[1],
                price=price,
                change=change,
                change_pct=change_pct,
                volume=float(metrics["volume"] or 0.0),  # lots -> shares
                turnover=float(metrics["turnover"] or 0.0),  # 10k CNY -> CNY
                turnover_rate=metrics["turnover_rate"],
                volume_ratio=metrics["volume_ratio"],
                float_shares=metrics["float_shares"],
                float_market_cap=metrics["float_market_cap"],
                high=float(fields[33]) if len(fields) > 33 and fields[33] else None,
                low=float(fields[34]) if len(fields) > 34 and fields[34] else None,
                open=float(fields[5]) if len(fields) > 5 and fields[5] else None,
                prev_close=prev_close,
                timestamp=data_timestamp or retrieved_at,
                data_timestamp=data_timestamp,
                retrieved_at=retrieved_at,
                timestamp_kind="trade" if data_timestamp else "retrieved",
                data_kind="quote",
                source=self.name,
            )
            if any(isinstance(value, float) and not math.isfinite(value) for _, value in quote):
                raise ValueError("non-finite quote value")
            return quote
        except (ArithmeticError, LookupError, TypeError, ValueError) as e:
            raise ProviderUnavailable(f"tencent: bad quote data: {e}") from e

    async def get_kline(
        self, ticker: str, period: str = "1d", limit: int = 120, *, adjustment: PriceAdjustment = "none"
    ) -> list[KLine]:
        if is_futures_continuous_ticker(ticker):
            if adjustment != "none":
                raise ProviderUnavailable("Sina futures daily endpoint only supports unadjusted bars")
            if period not in {"1d", "1w", "1m"}:
                raise ProviderUnavailable(f"tencent: unsupported K-line period {period}")
            return await self._futures_kline(ticker, period, limit, adjustment)
        if adjustment not in {"none", "qfq", "hfq"}:
            raise ProviderUnavailable("unsupported price adjustment")
        if period not in {"1d", "1w", "1m", "60m"}:
            raise ProviderUnavailable(f"tencent: unsupported K-line period {period}")
        if period == "60m" and adjustment != "none":
            raise ProviderUnavailable("Sina 60m endpoint only supports unadjusted bars")
        symbol = _sina_symbol(ticker)
        scale = 60 if period == "60m" else 240
        source_limit = max(1, int(limit or 1)) if period == "60m" else daily_fetch_limit(period, limit)
        # Sina exposes daily/60m bars here. Weekly/monthly requests fetch enough
        # source history and are aggregated after normalization.
        url = (
            f"{_SINA_KLINE_URL}?symbol={urllib.parse.quote(symbol)}"
            f"&scale={scale}&ma=no&datalen={source_limit}"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            # Run sync urllib in a worker thread so the event loop is free.
            raw = await get_manager().run_blocking("market", self._fetch_kline_sync, req, 12)
        except Exception as e:
            raise ProviderUnavailable(f"Sina kline fetch failed: {e}") from e
        try:
            bars = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ProviderUnavailable(f"Sina kline bad JSON: {e}") from e
        if not bars or not isinstance(bars, list):
            return []
        factor_dates: list[str] = []
        factor_vals: list[float] = []
        if adjustment in {"qfq", "hfq"}:
            factor_dates, factor_vals = await get_manager().run_blocking(
                "market", self._get_sina_factors_sync, symbol, adjustment
            )
        # This adapter's K-line endpoint is Sina, unlike its Tencent quote path.
        provenance = KLineProvenance(
            source="sina", source_url=url, adapter=self.name, retrieved_at=int(time.time())
        )
        out: list[KLine] = []
        for b in bars:
            try:
                raw_day = str(b["day"]).strip()
                ts = (
                    market_timestamp(raw_day, "%Y-%m-%d %H:%M:%S")
                    if " " in raw_day
                    else market_timestamp(raw_day)
                )
                if ts is None:
                    continue
                o_px = float(b["open"])
                h_px = float(b["high"])
                l_px = float(b["low"])
                c_px = float(b["close"])
                if adjustment in {"qfq", "hfq"} and factor_dates:
                    day_key = raw_day[:10]
                    idx = bisect.bisect_right(factor_dates, day_key) - 1
                    fac = factor_vals[idx] if idx >= 0 else factor_vals[0]
                    if fac > 0:
                        if adjustment == "qfq":
                            o_px = round(o_px / fac, 3)
                            h_px = round(h_px / fac, 3)
                            l_px = round(l_px / fac, 3)
                            c_px = round(c_px / fac, 3)
                        else:
                            o_px = round(o_px * fac, 3)
                            h_px = round(h_px * fac, 3)
                            l_px = round(l_px * fac, 3)
                            c_px = round(c_px * fac, 3)
                        h_px = max(h_px, o_px, c_px, l_px)
                        l_px = min(l_px, o_px, c_px, h_px)
                out.append(
                    KLine(
                        adjustment=adjustment,
                        timestamp=ts,
                        open=o_px,
                        high=h_px,
                        low=l_px,
                        close=c_px,
                        volume=float(b["volume"]),
                        provenance=provenance,
                    )
                )
            except (KeyError, ValueError):
                continue
        if period == "60m":
            return sorted(out, key=lambda item: item.timestamp)[-limit:]
        return resample_kline(out, period, limit)

    def _get_sina_factors_sync(self, symbol: str, adjustment: str) -> tuple[list[str], list[float]]:
        cache_key = (symbol, adjustment)
        now = time.time()
        with _FACTOR_LOCK:
            cached = _FACTOR_CACHE.get(cache_key)
            if cached and (now - cached[0]) < _FACTOR_TTL:
                return cached[1], cached[2]
        fq_url = _SINA_FQ_URL.format(
            symbol=urllib.parse.quote(symbol), adjustment=urllib.parse.quote(adjustment)
        )
        req = urllib.request.Request(fq_url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            raw = self._fetch_kline_sync(req, 8)
        except Exception as e:
            raise ProviderUnavailable(f"Sina {adjustment} factor fetch failed: {e}") from e
        by_date: dict[str, float] = {}
        for day_str, fac_str in _FACTOR_PAIR_RE.findall(raw):
            try:
                val = float(fac_str)
            except ValueError:
                continue
            if val > 0:
                by_date[day_str] = val
        if not by_date:
            raise ProviderUnavailable(f"Sina {adjustment} factor payload empty for {symbol}")
        dates = sorted(by_date.keys())
        vals = [by_date[d] for d in dates]
        with _FACTOR_LOCK:
            _FACTOR_CACHE[cache_key] = (now, dates, vals)
        return dates, vals

    async def _futures_kline(
        self, ticker: str, period: str, limit: int, adjustment: PriceAdjustment
    ) -> list[KLine]:
        """Serve continuous futures daily bars from Sina's futures daily series."""
        symbol = ticker.strip().upper()
        url = f"{_SINA_FUTURES_KLINE_URL}?symbol={urllib.parse.quote(symbol)}"
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "identity"}
        )
        try:
            raw = await get_manager().run_blocking("market", self._fetch_futures_kline_sync, req, 12)
        except Exception as e:
            raise ProviderUnavailable(f"Sina futures kline fetch failed: {e}") from e
        if _futures_series_payload_is_empty(raw):
            # Unknown products answer with a JSONP wrapper around null: no data,
            # not a source failure. The chain treats [] as ProviderNotFound.
            return []
        # Imported lazily: the bounded JSONP parser lives with the futures
        # research module, and stock K-line requests must not import it.
        from ..futures import parse_bars

        source_window = daily_fetch_limit(period, limit)
        try:
            rows = parse_bars(raw.encode("utf-8"), datetime.now(tz=MARKET_TZ).date(), window=source_window)
        except (ValueError, TypeError, KeyError) as e:
            raise ProviderUnavailable(f"Sina futures kline parse failed: {e}") from e
        provenance = KLineProvenance(
            source="sina", source_url=url, adapter=self.name, retrieved_at=int(time.time())
        )
        out: list[KLine] = []
        for row in rows:
            timestamp = market_timestamp(row["date"])
            if timestamp is None:
                continue
            out.append(
                KLine(
                    adjustment=adjustment,
                    timestamp=timestamp,
                    open=row["open"],
                    high=row["high"],
                    low=row["low"],
                    close=row["close"],
                    # The futures feed reports volume in contracts, not shares.
                    volume=row["volume"],
                    turnover=None,
                    provenance=provenance,
                )
            )
        return resample_kline(out, period, limit)

    async def get_fundamentals(self, ticker: str) -> Fundamentals:
        if is_futures_continuous_ticker(ticker):
            raise ProviderUnavailable("tencent: fundamentals not applicable to futures")
        quotes, financials, quarterly = await self._fetch_fundamentals_sources([ticker])
        if ticker not in quotes:
            raise ProviderNotFound(f"tencent: no fundamentals quote for {ticker}")
        return self._parse_fundamentals(ticker, quotes[ticker], financials.get(ticker), quarterly.get(ticker))

    async def get_fundamentals_batch(self, tickers: list[str]) -> dict[str, Fundamentals]:
        symbols = [ticker for ticker in dict.fromkeys(tickers) if not is_futures_continuous_ticker(ticker)]
        if not symbols:
            return {}
        quotes, financials, quarterly = await self._fetch_fundamentals_sources(symbols)
        result = {}
        for ticker in symbols:
            if ticker not in quotes:
                continue
            try:
                result[ticker] = self._parse_fundamentals(
                    ticker, quotes[ticker], financials.get(ticker), quarterly.get(ticker)
                )
            except (ProviderUnavailable, ValueError):
                continue
        return result

    @staticmethod
    async def _fetch_fundamentals_sources(
        tickers: list[str],
    ) -> tuple[dict, dict[str, dict], dict[str, dict]]:
        manager = get_manager()
        quote_fetch = manager.run_blocking("market", _fetch_tencent_quotes, tickers, 3.0)
        if all(_EXCHANGE_TRADED_FUND_RE.fullmatch(ticker) for ticker in tickers):
            return await quote_fetch, {}, {}

        async def optional_fetch(fetch):
            try:
                async with asyncio.timeout(_FINANCIALS_TIMEOUT):
                    return await manager.run_blocking("market", fetch, tickers, _FINANCIALS_TIMEOUT)
            except Exception:
                return {}

        quotes, financials, quarterly = await asyncio.gather(
            quote_fetch,
            optional_fetch(_fetch_sina_financial_indicators),
            optional_fetch(_fetch_eastmoney_quarterly_financials),
        )
        return quotes, financials, quarterly

    def _parse_fundamentals(
        self,
        ticker: str,
        fields: list[str],
        fin_extra: dict | None = None,
        quarter_extra: dict | None = None,
    ) -> Fundamentals:
        name = fields[1] if len(fields) > 1 and fields[1] else ticker
        is_fund = bool(_EXCHANGE_TRADED_FUND_RE.fullmatch(ticker) or "ETF" in name.upper())
        financials = {}
        accounting_scope = "腾讯实时行情估值快照"
        if fin_extra and not is_fund:
            financials.update({field: value for field, value in fin_extra.items() if value is not None})
            accounting_scope += "及新浪财经披露财务指标"
        if quarter_extra and not is_fund:
            for field, value in quarter_extra.items():
                financials.setdefault(field, value)
            if "quarterly_filings" in financials:
                financials["quarterly_filings"] = [
                    {**item, "symbol": item.get("symbol") or ticker}
                    for item in financials["quarterly_filings"]
                ]
            quarterly_url = (
                "https://emweb.securities.eastmoney.com/PC_HSF10/NewFinanceAnalysis/Index"
                f"?type=web&code={_sina_symbol(ticker)}"
            )
            financials.setdefault("original_source_url", quarterly_url)
            financials["quarterly_source_url"] = quarterly_url
            accounting_scope += "及东方财富季度财报指标"

        def _opt_float(idx: int) -> float | None:
            return _finite_float(fields[idx]) if len(fields) > idx else None

        pe_ttm = _opt_float(39)
        pe_static = _opt_float(53)
        pb = _opt_float(46)
        market_cap_yi = _opt_float(45)
        market_cap = market_cap_yi * 1e8 if market_cap_yi is not None and market_cap_yi > 0 else None
        if pe_ttm is None and pe_static is None and pb is None:
            if is_fund and (_opt_float(3) or 0) > 0:
                if market_cap is None:
                    float_market_cap_yi = _opt_float(44)
                    if float_market_cap_yi is not None and float_market_cap_yi > 0:
                        market_cap = float_market_cap_yi * 1e8
                accounting_scope = "场内基金/ETF实时行情快照（无个股财报PE/PB口径）"
            elif market_cap is None and not financials:
                raise ProviderUnavailable("tencent: fundamentals fields unavailable in quote payload")
        retrieved_at = int(time.time())
        data_timestamp = market_timestamp(fields[30], "%Y%m%d%H%M%S") if len(fields) > 30 else None
        currency = fields[82].strip() if len(fields) > 82 and fields[82].strip() else "CNY"
        ttm_revenue = financials.pop("_ttm_revenue", None)
        ps_ttm = (
            _finite_float(market_cap / ttm_revenue)
            if market_cap is not None and market_cap > 0 and ttm_revenue is not None and ttm_revenue > 0
            else None
        )
        return Fundamentals(
            ticker=ticker,
            name=name,
            pe_ttm=pe_ttm,
            pe_static=pe_static,
            pb=pb,
            ps_ttm=round(ps_ttm, 4) if ps_ttm is not None else None,
            market_cap=market_cap,
            timestamp=data_timestamp or retrieved_at,
            data_timestamp=data_timestamp,
            retrieved_at=retrieved_at,
            currency=currency,
            monetary_unit="元",
            accounting_scope=accounting_scope,
            source=self.name,
            **financials,
        )

    async def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        q = query.strip()
        if not q or limit < 1:
            return []
        # Smartbox expects the numeric code without an exchange prefix/suffix.
        code = re.fullmatch(r"(sh|sz|bj)?([0-9]{6})(?:\.(sh|sz|bj))?", q, re.I)
        market = None
        if code:
            prefix, q, suffix = code.groups()
            market = (prefix or suffix or "").lower() or None
        try:
            hits = await asyncio.wait_for(
                get_manager().run_blocking("market", _fetch_tencent_search, q, market, limit),
                timeout=_TENCENT_SEARCH_TIMEOUT,
            )
        except LifecycleError:
            raise
        except Exception as exc:
            log.debug("Tencent search request failed: %s", type(exc).__name__)
            return []
        if not hits:
            log.debug("Tencent search returned no supported results")
        return hits

    async def health(self) -> bool:
        return True

    @staticmethod
    def _fetch_kline_sync(req, timeout: int) -> str:
        """Sync helper for asyncio.to_thread — reads the response body."""
        return _fetch_public(req, timeout).decode("utf-8", errors="replace")

    @staticmethod
    def _fetch_futures_kline_sync(req, timeout: int) -> str:
        """Sync helper for the larger published futures daily history."""
        return _fetch_public(req, timeout, MAX_FUTURES_BODY_BYTES).decode("utf-8", errors="replace")
