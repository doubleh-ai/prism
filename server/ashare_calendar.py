"""Read-only calendars from dated A-share and fund disclosures."""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from threading import Lock

import httpx

from . import public_network
from .market.clock import MARKET_TZ
from .market.sensor_args import AShareCalendarArgs
from .market.swr_cache import AsyncSWRCache
from .market.tencent_provider import _sina_symbol
from .market_thermometer import classify_ashare_instrument
from .source_urls import public_source_url, redact_source_text

_DATACENTER = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_CNINFO_ENDPOINT = "https://www.cninfo.com.cn/new/information/getPrbookInfo"
_CNINFO_PAGE = "https://www.cninfo.com.cn/new/commonUrl?url=data/yypl"
_BYTE_LIMIT = 2 * 1024 * 1024
_TIMEOUT = 2.5
_MAX_BATCH_SECONDS = 4.2
_CACHE_LIMIT = 256
_CACHE_TTL = 3600
_CACHE = OrderedDict()
_CACHE_LOCK = Lock()
_RESULT_CACHE = AsyncSWRCache()
_PUBLIC_ASYNC_CLIENT = public_network.async_client
_SOURCE_ERRORS = (ValueError, httpx.HTTPError, TimeoutError)
_REPORTS = (
    ("earnings_disclosure", "RPT_PUBLIC_BS_APPOIN", "REPORT_DATE"),
    ("lockup_expiration", "RPT_LIFT_STAGE", "FREE_DATE"),
)
_EFFECTIVE = ("实施", "已实施", "实施方案", "分配实施")
_NO_CASH = re.compile(r"不派发现金|不派现|无现金分红")


async def read_public_bytes(client, url, *, params=None, method="GET") -> bytes:
    """Read at most two MiB per public request, including decompressed bytes."""
    async with asyncio.timeout(_TIMEOUT), client.stream(method, url, params=params) as response:
        response.raise_for_status()
        body = bytearray()
        async for chunk in response.aiter_bytes(65536):
            if len(body) + len(chunk) > _BYTE_LIMIT:
                raise ValueError("public_response_too_large")
            body.extend(chunk)
        return bytes(body)


async def fetch_datacenter_rows(client, report, symbol, sort_column, *, filters="", page_size=500):
    """Read a time-sorted public report with an explicit pagination bound."""
    params = {
        "reportName": report,
        "columns": "ALL",
        "sortColumns": sort_column,
        "sortTypes": "-1",
        "pageSize": page_size,
        "source": "WEB",
        "client": "WEB",
        "filter": f'(SECURITY_CODE="{symbol}"){filters}',
    }
    rows = []
    for page in range(1, 5):
        payload = json.loads(
            await read_public_bytes(client, _DATACENTER, params=params | {"pageNumber": page})
        )
        if not isinstance(payload, dict):
            raise ValueError("invalid_datacenter_response")
        result = payload.get("result")
        if result is None and payload.get("message") in {"数据为空", "暂无数据", "没有数据"}:
            return rows
        if payload.get("success") is False or not isinstance(result, dict):
            raise ValueError("invalid_datacenter_response")
        items = result.get("data")
        if not isinstance(items, list) or any(not isinstance(row, dict) for row in items):
            raise ValueError("invalid_datacenter_rows")
        rows.extend(items)
        pages = result.get("pages")
        if (type(pages) is int and page >= pages) or not items or (pages is None and len(items) < page_size):
            return rows
    raise ValueError("datacenter_page_limit")


def parse_source_date(value) -> date | None:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[ T].*)?", value):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            pass
    return None


def _date(row, *keys):
    for key in keys:
        value = parse_source_date(row.get(key))
        if value is not None:
            return value
    return None


def _text(value, max_length=180):
    return redact_source_text(value.strip()[:max_length]) if isinstance(value, str) else ""


def _name(row, symbol):
    return _text(row.get("SECURITY_NAME_ABBR"), 60) or symbol


def _iso(value):
    return value.isoformat() if value is not None else None


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value.replace(",", "") if isinstance(value, str) else value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _decode_html(data):
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("gb18030", errors="replace")


class _TableRows(HTMLParser):
    """Extract cell text only. Links and markup never become evidence fields."""

    def __init__(self, html):
        super().__init__()
        self.rows = []
        self._row = None
        self._cell = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag in {"td", "th"} and self._cell is not None and self._row is not None:
            self._row.append("".join(self._cell).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


@dataclass(frozen=True)
class CashDistribution:
    ex_date: date
    published_at: date | None
    record_date: date | None
    payment_date: date | None
    cash_per_unit: float | None
    name: str
    detail: str
    source: str
    source_url: str
    report_date: date | None = None


def _cash_from_plan(plan):
    match = re.search(
        r"(?:每\s*(10|1)\s*[股份]|^\s*(10)(?=送|转|派)).*?"
        r"(?:派(?:发)?(?:现金(?:红利)?)?|分红)\s*([0-9.]+)\s*元",
        plan,
    )
    if match:
        amount = _number(match[3])
        if amount is not None:
            return amount / int(match[1] or match[2])
    return 0.0 if _NO_CASH.search(plan) else None


def _eastmoney_distributions(rows, symbol):
    distributions = []
    recognized = False
    url = f"https://data.eastmoney.com/yjfp/detail/{symbol}.html"
    for row in rows:
        if row.get("SECURITY_CODE", symbol) != symbol or "EX_DIVIDEND_DATE" not in row:
            continue
        ex_date = _date(row, "EX_DIVIDEND_DATE")
        if ex_date is None:
            # A proposal without a date is a valid row, while a malformed
            # non-empty ex-date must not be reported as a verified empty table.
            recognized = recognized or row["EX_DIVIDEND_DATE"] in (None, "", "-", "--")
            continue
        recognized = True
        plan = _text(row.get("IMPL_PLAN_PROFILE") or row.get("ASSIGNDSCRPT") or row.get("PLAN_SUMMARY"))
        amount = _cash_from_plan(plan)
        if amount is None:
            cash_per_ten = _number(row.get("PRETAX_BONUS_RMB"))
            amount = cash_per_ten / 10 if cash_per_ten is not None else None
        distributions.append(
            CashDistribution(
                ex_date,
                # A preliminary plan cannot establish when an exact ex-date was announced.
                _date(row, "IMPLEMENT_NOTICE_DATE", "IMPL_NOTICE_DATE", "NOTICE_DATE"),
                _date(row, "EQUITY_RECORD_DATE", "RECORD_DATE"),
                _date(row, "PAY_DATE", "DIVIDEND_PAY_DATE"),
                amount if amount is not None and amount >= 0 else None,
                _name(row, symbol),
                plan,
                "东方财富分红送配",
                url,
                report_date=_date(row, "REPORT_DATE"),
            )
        )
    if rows and not recognized:
        raise ValueError("invalid_dividend_rows")
    return distributions


async def _sina_distributions(client, symbol):
    url = f"https://vip.stock.finance.sina.com.cn/corp/go.php/vISSUE_ShareBonus/stockid/{symbol}.phtml"
    html = _decode_html(await read_public_bytes(client, url))
    rows = _TableRows(html).rows
    distributions = []
    recognized = "股权登记日" in html and "除权除息日" in html and "公告日期" in html
    for cells in rows:
        if len(cells) < 8 or cells[4] not in _EFFECTIVE:
            continue
        published, ex_date, record = (parse_source_date(cells[index]) for index in (0, 5, 6))
        if ex_date is None:
            raise ValueError("invalid_sina_distributions")
        cash = _number(cells[3])
        plan = f"每10股送{_text(cells[1], 20)}股、转增{_text(cells[2], 20)}股、派息{_text(cells[3], 20)}元"
        distributions.append(
            CashDistribution(
                ex_date,
                published,
                record,
                None,
                cash / 10 if cash is not None and cash >= 0 else None,
                symbol,
                plan,
                "新浪财经分红配股",
                url,
            )
        )
    if not recognized:
        raise ValueError("invalid_sina_dividend_table")
    return distributions


async def _fund_distributions(client, symbol):
    url = f"https://fundf10.eastmoney.com/fhsp_{symbol}.html"
    html = _decode_html(await read_public_bytes(client, url))
    title = re.search(r"<title>\s*([^<(]+)\(" + symbol + r"\)", html, re.IGNORECASE)
    if title is None:
        raise ValueError("invalid_fund_distributions")
    name = _text(title[1], 60)
    rows = _TableRows(html).rows
    distributions = []
    for cells in rows:
        if len(cells) < 5 or not re.fullmatch(r"[0-9]{4}年", cells[0]):
            continue
        record, ex_date, payment = (parse_source_date(cells[index]) for index in (1, 2, 4))
        amount = _cash_from_plan(cells[3])
        if ex_date is None or amount is None:
            raise ValueError("invalid_fund_distribution_row")
        distributions.append(
            CashDistribution(
                ex_date,
                None,
                record,
                payment,
                amount,
                name,
                _text(cells[3]),
                "天天基金分红送配",
                url,
            )
        )
    if not distributions and "暂无分红信息" not in html and "暂无分红记录" not in html:
        raise ValueError("invalid_fund_distribution_table")
    return distributions


async def fetch_cash_distributions(client, symbol, asset_kind):
    """Retrieve completed/scheduled ex-date records without inventing publication dates."""
    if asset_kind in {"etf", "t0_etf"}:
        return await _fund_distributions(client, symbol)
    try:
        rows = await fetch_datacenter_rows(client, "RPT_SHAREBONUS_DET", symbol, "REPORT_DATE")
        return _eastmoney_distributions(rows, symbol)
    except _SOURCE_ERRORS:
        return await _sina_distributions(client, symbol)


def _event(symbol, name, event_type, scheduled, published, detail, source, url, status, **history):
    return {
        "symbol": symbol,
        "name": name,
        "event_type": event_type,
        "scheduled_date": _iso(scheduled),
        "published_at": _iso(published),
        "actual_date": None,
        "first_scheduled_date": None,
        "previous_scheduled_date": None,
        "revision_count": 0,
        "detail": detail,
        "source": source,
        "source_url": public_source_url(url),
        "status": status,
        **history,
    }


def _earnings_event(symbol, row, anchor, pit):
    first = _date(row, "FIRST_APPOINT_DATE")
    actual = _date(row, "ACTUAL_PUBLISH_DATE")
    if first is None and actual is None:
        raise ValueError("invalid_earnings_schedule")
    actual_notice = _date(row, "ACTUAL_NOTICE_DATE", "ACTUAL_PUBLISH_DATE")
    notice = _date(row, "FIRST_APPOINT_NOTICE_DATE", "FIRST_NOTICE_DATE", "NOTICE_DATE")
    published = notice
    filtered = False
    known_actual = actual if actual is not None and actual <= anchor else None
    if pit and actual_notice is not None and actual_notice > anchor:
        known_actual = None
    if pit and (published is None or published > anchor):
        # The independent actual publication can establish a disclosed event.
        # Without a dated appointment every schedule and revision stays hidden.
        if first is None and known_actual is not None and (published is None or published <= anchor):
            published = actual_notice
        else:
            return None, True
    schedules = [first] if first is not None else []
    unknown_revision = False
    for index in range(1, 4):
        scheduled = _date(row, f"CHANGE_DATE{index}")
        if scheduled is None:
            continue
        revision_published = _date(
            row,
            f"CHANGE_NOTICE_DATE{index}",
            f"CHANGE_DATE{index}_NOTICE_DATE",
            f"REVISION_NOTICE_DATE{index}",
            f"CHANGE_PUBLISH_DATE{index}",
        )
        if pit and (
            revision_published is None
            or revision_published > anchor
            or unknown_revision
            or (published is not None and revision_published < published)
        ):
            unknown_revision = True
            filtered = True
            continue
        if not schedules or scheduled != schedules[-1]:
            schedules.append(scheduled)
            published = revision_published
    if not schedules and known_actual is None:
        return None, pit and actual is not None
    if pit and actual is not None and known_actual is None:
        filtered = True
    report = _date(row, "REPORT_DATE")
    url = row.get("_url") or (
        f"https://data.eastmoney.com/bbsj/{report:%Y%m}/yysj.html"
        if report
        else "https://data.eastmoney.com/bbsj/"
    )
    return _event(
        symbol,
        _name(row, symbol),
        "earnings_disclosure",
        schedules[-1] if schedules else known_actual,
        published,
        _text(row.get("REPORT_DATE_NAME")) or (f"{report} 定期报告" if report else "定期报告"),
        row.get("_source") or "东方财富预约披露",
        url,
        "disclosed" if known_actual else "revised" if len(schedules) > 1 else "scheduled",
        first_scheduled_date=_iso(first),
        actual_date=_iso(known_actual),
        previous_scheduled_date=_iso(schedules[-2]) if len(schedules) > 1 else None,
        revision_count=max(0, len(schedules) - 1),
    ), filtered


def _lockup_event(symbol, row, anchor, pit):
    day = _date(row, "FREE_DATE", "LIFT_DATE")
    if day is None:
        raise ValueError("invalid_lockup_schedule")
    published = _date(row, "NOTICE_DATE", "ANNOUNCE_DATE")
    if pit and (published is None or published > anchor):
        return None, True
    parts = [_text(row.get("FREE_SHARES_TYPE") or row.get("SHARE_TYPE"))]
    future_as_of = pit and day > anchor
    shares = None if future_as_of else _number(row.get("CURRENT_FREE_SHARES"))
    if shares is None:
        shares = _number(row.get("ABLE_FREE_SHARES"))
    if shares is not None and shares >= 0:
        parts.append(f"解禁 {shares:g} 万股")
    elif (shares := _number(row.get("LIFT_SHARES"))) is not None and shares >= 0:
        parts.append(f"解禁 {shares:g} 股")
    ratio = _number(row.get("SCHEDULED_LIFT_RATIO" if future_as_of else "TOTAL_RATIO"))
    if ratio is not None and 0 <= ratio <= 100:
        parts.append(f"占总股本 {ratio:g}%")
    return _event(
        symbol,
        _name(row, symbol),
        "lockup_expiration",
        day,
        published,
        " · ".join(part for part in parts if part) or "限售股上市流通安排",
        row.get("_source") or "东方财富限售解禁",
        row.get("_url") or f"https://data.eastmoney.com/dxf/q/{symbol}.html",
        "effective" if day <= anchor else "scheduled",
    ), False


def _distribution_event(symbol, row, anchor, pit):
    if pit and (row.published_at is None or row.published_at > anchor):
        return None, True
    parts = [row.detail]
    if row.record_date is not None:
        parts.append(f"登记日 {row.record_date}")
    return _event(
        symbol,
        row.name,
        "dividend_ex_date",
        row.ex_date,
        row.published_at,
        " · ".join(part for part in parts if part) or "权益分派实施安排",
        row.source,
        row.source_url,
        "effective" if row.ex_date <= anchor else "scheduled",
    ), False


async def _cninfo_earnings(client, symbol, start, end):
    # CNINFO publishes the latest quarters separately. The recent four fiscal
    # quarters surrounding the requested window are enough for the default window.
    periods = [
        date(year, month, day)
        for year in range(max(1, end.year - 1), end.year + 1)
        for month, day in ((3, 31), (6, 30), (9, 30), (12, 31))
        if date(year, month, day) <= end
    ][-4:]
    if not periods or (start - periods[0]).days < -120:
        raise ValueError("cninfo_window_unsupported")

    async def read_period(period):
        params = {
            "sectionTime": period.isoformat(),
            "firstTime": "",
            "lastTime": "",
            "market": "szsh",
            "stockCode": symbol,
            "orderClos": "",
            "isDesc": "",
            "pagesize": 20,
            "pagenum": 1,
        }
        payload = json.loads(await read_public_bytes(client, _CNINFO_ENDPOINT, params=params, method="POST"))
        records = payload.get("prbookinfos") if isinstance(payload, dict) else None
        if not isinstance(records, list):
            raise ValueError("invalid_cninfo_response")
        rows = []
        for record in records:
            if not isinstance(record, dict):
                raise ValueError("invalid_cninfo_rows")
            cells = {key.lower(): val for key, val in record.items()}
            code = cells.get("seccode") or cells.get("stockcode")
            if code is None:
                raise ValueError("invalid_cninfo_rows")
            if code != symbol:
                continue
            rows.append(
                {
                    "SECURITY_CODE": code,
                    "SECURITY_NAME_ABBR": cells.get("secname") or cells.get("stockname"),
                    "REPORT_DATE": period.isoformat(),
                    "FIRST_APPOINT_DATE": cells.get("firsttime") or cells.get("firstdate"),
                    "CHANGE_DATE1": cells.get("changetime1") or cells.get("changetime"),
                    "CHANGE_DATE2": cells.get("changetime2"),
                    "CHANGE_DATE3": cells.get("changetime3"),
                    "ACTUAL_PUBLISH_DATE": cells.get("actualtime") or cells.get("actualdate"),
                    "NOTICE_DATE": cells.get("noticetime") or cells.get("noticedate"),
                    "_source": "巨潮资讯预约披露",
                    "_url": _CNINFO_PAGE,
                }
            )
        return rows

    parts = await asyncio.gather(*(read_period(period) for period in periods), return_exceptions=True)
    if any(isinstance(part, Exception) for part in parts):
        raise ValueError("cninfo_calendar_unavailable")
    return [row for part in parts for row in part]


async def _sina_lockups(client, symbol):
    url = f"https://vip.stock.finance.sina.com.cn/q/go.php/vInvestConsult/kind/xsjj/index.phtml?symbol={_sina_symbol(symbol)}"
    html = _decode_html(await read_public_bytes(client, url))
    rows = _TableRows(html).rows
    header = next((cells for cells in rows if "解禁日期" in cells), None)
    if header is None or len(header) < 4:
        raise ValueError("invalid_sina_lockup_table")
    date_index = header.index("解禁日期")
    share_index = next((index for index, cell in enumerate(header) if "解禁数量" in cell), None)
    return [
        {
            "SECURITY_CODE": symbol,
            "SECURITY_NAME_ABBR": cells[1],
            "FREE_DATE": cells[date_index],
            "CURRENT_FREE_SHARES": cells[share_index] if share_index is not None else None,
            "_source": "新浪财经限售解禁",
            "_url": url,
        }
        for cells in rows
        if len(cells) == len(header) and cells[0] in {symbol, _sina_symbol(symbol)}
    ]


def _parse_rows(rows, symbol, parser, anchor, pit):
    events, filtered, errors = [], 0, 0
    for row in rows:
        if row.get("SECURITY_CODE", symbol) != symbol:
            errors += 1
            continue
        try:
            item, excluded = parser(symbol, row, anchor, pit)
        except ValueError:
            errors += 1
            continue
        filtered += excluded
        if item is not None:
            events.append(item)
    if errors and errors == len(rows):
        raise ValueError("unparseable_calendar_rows")
    return events, filtered, bool(errors)


async def _read_corporate_events(client, symbol, report, anchor, pit, start, end):
    kind, name, sort = report
    earnings = kind == "earnings_disclosure"
    parser = _earnings_event if earnings else _lockup_event
    try:
        rows = await fetch_datacenter_rows(client, name, symbol, sort)
        return _parse_rows(rows, symbol, parser, anchor, pit)
    except _SOURCE_ERRORS:
        try:
            rows = (
                await _cninfo_earnings(client, symbol, start, end)
                if earnings
                else await _sina_lockups(client, symbol)
            )
            return _parse_rows(rows, symbol, parser, anchor, pit)
        except _SOURCE_ERRORS:
            return [], 0, True


async def _read_dividends(client, symbol, asset_kind, anchor, pit):
    try:
        rows = await fetch_cash_distributions(client, symbol, asset_kind)
    except _SOURCE_ERRORS:
        return [], 0, True
    events, filtered = [], 0
    for row in rows:
        item, excluded = _distribution_event(symbol, row, anchor, pit)
        filtered += excluded
        if item is not None:
            events.append(item)
    return events, filtered, False


async def _fetch_symbol(client, symbol, anchor, pit, start, end):
    asset_kind = classify_ashare_instrument(symbol)["asset_kind"]
    dividend = _read_dividends(client, symbol, asset_kind, anchor, pit)
    if asset_kind in {"etf", "t0_etf"}:
        outcomes = [await dividend]
    else:
        outcomes = await asyncio.gather(
            dividend,
            *(_read_corporate_events(client, symbol, report, anchor, pit, start, end) for report in _REPORTS),
        )
    items = [
        item
        for events, _, _ in outcomes
        for item in events
        if any(
            date_value and start.isoformat() <= date_value <= end.isoformat()
            for date_value in (item["scheduled_date"], item["actual_date"])
        )
    ]
    failures = [
        name
        for name, (_, _, failed) in zip(("dividend", "earnings", "lockup"), outcomes, strict=False)
        if failed
    ]
    reason = f"{'_'.join(failures)}_source_unavailable" if failures else None
    if reason is None and asset_kind in {"etf", "t0_etf"} and not items:
        reason = "etf_distributions_unavailable_in_window"
    return items, sum(filtered for _, filtered, _ in outcomes), reason


def _cached(key):
    with _CACHE_LOCK:
        saved = _CACHE.get(key)
        if saved is not None and time.monotonic() - saved[0] < _CACHE_TTL:
            _CACHE.move_to_end(key)
            return saved[1]
    return None


def _remember(key, value):
    with _CACHE_LOCK:
        _CACHE[key] = (time.monotonic(), value)
        _CACHE.move_to_end(key)
        if len(_CACHE) > _CACHE_LIMIT:
            _CACHE.popitem(last=False)


async def fetch_ashare_calendar(symbols: list[str], *, start_date=None, end_date=None, as_of=None):
    """Fetch the disclosed calendar and, with an anchor, reconstruct known appointments."""
    args = AShareCalendarArgs(symbols=symbols, start_date=start_date, end_date=end_date, as_of=as_of)
    symbols = list(dict.fromkeys(args.symbols))
    anchor = date.fromisoformat(as_of) if as_of else datetime.now(MARKET_TZ).date()
    start = date.fromisoformat(start_date) if start_date else anchor - timedelta(days=7)
    end = date.fromisoformat(end_date) if end_date else anchor + timedelta(days=90)
    sources = (public_network.async_client, httpx.AsyncClient, _fetch_symbol, read_public_bytes)
    return await _RESULT_CACHE.get_or_fetch(
        (tuple(symbols), anchor, as_of, start, end, sources),
        fresh_ttl=1800.0,
        swr_ttl=14400.0,
        loader=lambda: _collect_ashare_calendar(symbols, anchor, as_of, start, end, sources),
        allow_background_refresh=public_network.async_client is _PUBLIC_ASYNC_CLIENT,
        can_cache=lambda result: result["status"] == "available",
    )


async def _collect_ashare_calendar(symbols, anchor, as_of, start, end, sources):
    by_symbol = {}
    pending = {}
    for symbol in symbols:
        key = (symbol, anchor, as_of is not None, start, end, sources)
        cached = _cached(key)
        if cached is not None:
            by_symbol[symbol] = cached
        else:
            pending[symbol] = key

    if pending:
        slots = asyncio.Semaphore(6)
        async with public_network.async_client(
            timeout=_TIMEOUT,
            headers={"User-Agent": "Mozilla/5.0"},
        ) as client:

            async def fetch(symbol):
                async with slots:
                    return await _fetch_symbol(client, symbol, anchor, as_of is not None, start, end)

            tasks = {symbol: asyncio.create_task(fetch(symbol)) for symbol in pending}
            try:
                await asyncio.wait(tasks.values(), timeout=_MAX_BATCH_SECONDS)
            finally:
                for task in tasks.values():
                    if not task.done():
                        task.cancel()
                results = await asyncio.gather(*tasks.values(), return_exceptions=True)
            for symbol, result in zip(tasks, results, strict=True):
                if isinstance(result, (asyncio.CancelledError, *_SOURCE_ERRORS)):
                    by_symbol[symbol] = ([], 0, "calendar_source_unavailable")
                elif isinstance(result, BaseException):
                    raise result
                else:
                    by_symbol[symbol] = result
                    if result[2] is None:
                        _remember(pending[symbol], result)

    items, checked, reasons, filtered = [], [], {}, 0
    for symbol in symbols:
        events, excluded, reason = by_symbol[symbol]
        items.extend(dict(event) for event in events)
        filtered += excluded
        if reason is None:
            checked.append(symbol)
        else:
            reasons[symbol] = reason
    items.sort(key=lambda row: (row["scheduled_date"], row["symbol"], row["event_type"], row["detail"]))
    result = {
        "status": ("partial" if items or checked else "unavailable") if reasons else "available",
        "as_of": as_of,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "checked_symbols": checked,
        "items": items,
        "pit_filtered_count": filtered,
        "unavailable_symbols": list(reasons),
        "unavailable_reasons": reasons,
    }
    if not pending:
        result["cached"] = True
    return result
