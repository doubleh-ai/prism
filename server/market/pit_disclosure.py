"""Disclosure cutoffs and dated public financial summaries for historical reads."""

import asyncio
import math
import sqlite3
import time
from contextlib import suppress
from datetime import date, datetime, timedelta

import httpx

from .. import public_network
from .clock import MARKET_TZ, market_timestamp
from .models import Fundamentals
from .series_store import SeriesStore

_REPORT_DEADLINES = {(3, 31): (0, 4, 30), (6, 30): (0, 8, 31), (9, 30): (0, 10, 31), (12, 31): (1, 4, 30)}
_CACHE_TTL = 86_400


def statutory_available_date(report_period: date) -> date:
    """Use the A-share periodic-report deadline as a conservative cutoff."""
    year_offset, month, day = _REPORT_DEADLINES[(report_period.month, report_period.day)]
    return date(report_period.year + year_offset, month, day)


def _disclosure_date(value: str | date | None) -> date | None:
    if isinstance(value, datetime):
        return (value.astimezone(MARKET_TZ) if value.tzinfo is not None else value).date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        with suppress(ValueError):
            return _disclosure_date(datetime.fromisoformat(value.strip()))
    return None


def is_report_visible_as_of(
    report_period: str | date | None, as_of: date, *, notice_date: str | date | None = None
) -> bool:
    period = _disclosure_date(report_period)
    if report_period and (period is None or period > as_of):
        return False
    if notice_date:
        announced = _disclosure_date(notice_date)
        return announced is not None and (period is None or period <= announced) and announced <= as_of
    if period is not None:
        with suppress(KeyError, ValueError):
            return statutory_available_date(period) <= as_of
    return False


def _amount(value) -> float | None:
    if not isinstance(value, bool):
        with suppress(TypeError, ValueError, OverflowError):
            number = float(value)
            if math.isfinite(number):
                return number
    return None


def _latest_visible_summary(rows: list[dict], symbol: str, as_of: date) -> Fundamentals | None:
    candidates = []
    for row in rows:
        period = _disclosure_date(row.get("REPORT_DATE"))
        notice = row.get("NOTICE_DATE") or row.get("PUBLISHED_AT")
        revised = _disclosure_date(row.get("UPDATE_DATE"))
        if (
            row.get("SECURITY_CODE", symbol) != symbol
            or period is None
            or not is_report_visible_as_of(period, as_of, notice_date=notice)
            or (revised is not None and revised > as_of)
        ):
            continue
        fields = {
            "net_profit": _amount(row.get("PARENTNETPROFIT")),
            "revenue": _amount(row.get("TOTALOPERATEREVE")),
            "roe": _amount(row.get("ROEJQ")),
        }
        if any(value is not None for value in fields.values()):
            announced = _disclosure_date(notice)
            candidates.append((period, revised or announced or period, announced, fields))
    if not candidates:
        return None
    period, _, announced, fields = max(candidates, key=lambda entry: entry[:2])
    notice_date = announced.isoformat() if announced else None
    notice_timestamp = market_timestamp(notice_date) if notice_date else None
    return Fundamentals(
        ticker=symbol,
        source="东方财富历史财报",
        original_source_url=f"https://data.eastmoney.com/stockdata/{symbol}.html",
        currency="CNY",
        monetary_unit="元",
        accounting_scope="历史财务摘要",
        report_period=period.isoformat(),
        reporting_period=period.isoformat(),
        notice_date=notice_date,
        timestamp=notice_timestamp or market_timestamp(as_of.isoformat()) or 1,
        data_timestamp=notice_timestamp,
        **fields,
    )


async def fetch_pit_fundamentals(symbols: list[str], as_of: date) -> dict[str, Fundamentals]:
    """Load prior observable filings, caching only usable dated summaries."""
    from ..ashare_calendar import fetch_datacenter_rows

    if not symbols:
        return {}
    store = SeriesStore()
    saved_after = int(time.time()) - _CACHE_TTL
    results = {}
    for symbol in symbols:
        with suppress(sqlite3.Error, OSError, ValueError):
            saved = store.read_pit_fundamentals(symbol, as_of, saved_after)
            if saved is not None:
                results[symbol] = saved
    missing = [symbol for symbol in symbols if symbol not in results]
    if not missing:
        return results

    start = as_of - timedelta(days=min(550, as_of.toordinal() - 1))
    filters = f"(REPORT_DATE>='{start}')(REPORT_DATE<='{as_of}')"
    slots = asyncio.Semaphore(8)

    async def read(client, symbol):
        try:
            async with slots:
                rows = await fetch_datacenter_rows(
                    client, "RPT_F10_FINANCE_MAINFINADATA", symbol, "REPORT_DATE", filters=filters
                )
        except (ValueError, httpx.HTTPError, TimeoutError):
            return
        summary = _latest_visible_summary(rows, symbol, as_of)
        if summary is not None:
            results[symbol] = summary
            with suppress(sqlite3.Error, OSError):
                store.write_pit_fundamentals(symbol, as_of, summary, int(time.time()))

    with suppress(TimeoutError):
        async with (
            asyncio.timeout(4.5),
            public_network.async_client(timeout=2.5) as client,
            asyncio.TaskGroup() as group,
        ):
            for symbol in missing:
                group.create_task(read(client, symbol))
    return results
