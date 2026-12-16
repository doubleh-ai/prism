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


def filing_inputs(rows: list[dict], symbol: str | None = None) -> list[dict]:
    """Keep the source codes and dates needed to replay the metric at any cutoff."""
    inputs = []
    for row in rows:
        end = _disclosure_date(row.get("REPORT_DATE"))
        if not end or (end.month, end.day) not in _REPORT_DEADLINES:
            continue
        notice = _disclosure_date(row.get("NOTICE_DATE") or row.get("PUBLISHED_AT"))
        update = row.get("UPDATE_DATE")
        revised = _disclosure_date(update) if update not in (None, "") else notice
        inputs.append(
            {
                "symbol": row.get("SECURITY_CODE", symbol),
                "period": end.isoformat(),
                "notice": notice.isoformat() if notice else None,
                "revision": revised.isoformat() if revised else None,
                "direct": _amount(row.get("DJD_DEDUCTDPNP_YOY")),
                "ytd": _amount(row.get("KCFJCXSYJLR")),
            }
        )
    return inputs


def _visible_versions(filings, symbol, anchor):
    grouped = {}
    invalid = set()
    for item in filings:
        period = _disclosure_date(item.get("period"))
        if not period or period > anchor or (period.month, period.day) not in _REPORT_DEADLINES:
            continue
        notice = _disclosure_date(item.get("notice"))
        updated = _disclosure_date(item.get("revision"))
        if (notice and notice > anchor) or (updated and updated > anchor):
            continue
        if item.get("symbol") != symbol or not notice or not updated or not period <= notice <= updated:
            invalid.add(period)
            continue
        grouped.setdefault(period, {}).setdefault(updated, []).append(item)
    return {end: versions[max(versions)] for end, versions in grouped.items() if end not in invalid}


def _unique_input(versions, period, field):
    candidates = [row for row in versions.get(period, []) if row.get(field) is not None]
    if not candidates:
        return None
    first = candidates[0]
    amount = _amount(first.get(field))
    if amount is None or any(
        row.get("notice") != first["notice"] or _amount(row.get(field)) != amount for row in candidates
    ):
        return None
    return {
        "period": period.isoformat(),
        "notice": first["notice"],
        "revision": first["revision"],
        "value": amount,
    }


def _dependencies(end):
    previous = end.replace(year=end.year - 1)
    if end.month == 3:
        return [end, previous]
    return [
        end,
        end.replace(day=1, month=end.month - 2) - timedelta(days=1),
        previous,
        previous.replace(day=1, month=end.month - 2) - timedelta(days=1),
    ]


def quarterly_evidence(filings: list[dict], symbol: str, anchor: date) -> list[dict]:
    """One unique visible version per input. A direct report does not depend on prior YTD."""
    versions = _visible_versions(filings, symbol, anchor)
    proofs = []
    for end in sorted(versions, reverse=True):
        if (anchor - end).days > 210 or end.year < 2:
            continue
        if any(row.get("direct") is not None for row in versions[end]):
            direct = _unique_input(versions, end, "direct")
            if not direct:
                continue
            method, inputs, value = "direct", [direct], direct["value"]
        else:
            inputs = [_unique_input(versions, key, "ytd") for key in _dependencies(end)]
            if not all(inputs):
                continue
            amounts = [i["value"] for i in inputs]
            if len(amounts) == 2:
                current, previous = amounts
            else:
                current, previous = amounts[0] - amounts[1], amounts[2] - amounts[3]
            if not previous:
                continue
            value = (current - previous) / abs(previous) * 100
            if not math.isfinite(value):
                continue
            method = "derived"
        proofs.append(
            {
                "metric": "deducted_net_profit_yoy_pct",
                "symbol": symbol,
                "period": end.isoformat(),
                "source": "RPT_F10_FINANCE_MAINFINADATA",
                "scope": "single_quarter",
                "unit": "%",
                "method": method,
                "value": round(value, 4),
                "inputs": inputs,
            }
        )
    return proofs


def dated_quarters(current, historical, symbol, anchor):
    """Resolve revisions across both sources before projecting any proof or date."""
    filings = []
    for pair in (current, (historical, False) if historical else None):
        if not pair:
            continue
        fund, stale = pair
        if not stale and not fund.stale and fund.ticker == symbol:
            filings.extend(fund.quarterly_filings or [])
    proofs = quarterly_evidence(filings, symbol, anchor)
    observed = set()
    for item in filings:
        end = _disclosure_date(item.get("period"))
        notice = _disclosure_date(item.get("notice"))
        revision = _disclosure_date(item.get("revision"))
        if (
            end
            and 0 <= (anchor - end).days <= 210
            and (not notice or notice <= anchor)
            and (not revision or revision <= anchor)
        ):
            observed.add(end.isoformat())
    gaps = sorted(observed.difference(p["period"] for p in proofs))
    # Bundle-level ratios use first-row arithmetic. Do not attach them to
    # another revision, or disclose them through a future dependency.
    versions = _visible_versions(filings, symbol, anchor)
    mixed = len(versions) != len(filings)
    return proofs, gaps, mixed


def _valid_cached_summary(saved: Fundamentals, symbol: str, anchor: date) -> bool:
    if saved.ticker != symbol or saved.stale or saved.quarterly_filings is None:
        return False
    period = _disclosure_date(saved.report_period)
    if not period or not is_report_visible_as_of(period, anchor, notice_date=saved.notice_date):
        return False
    if saved.revision_date and not is_report_visible_as_of(period, anchor, notice_date=saved.revision_date):
        return False
    if saved.latest_quarter and saved.latest_quarter != f"{period.year}Q{period.month // 3}":
        return False
    facts = quarterly_evidence(saved.quarterly_filings, symbol, anchor)
    proof = next((f for f in facts if f["period"] == saved.report_period), None)
    if not proof:
        return saved.deducted_net_profit_yoy_pct is None
    return (
        saved.deducted_net_profit_yoy_pct == proof["value"]
        and saved.notice_date == proof["inputs"][0]["notice"]
        and (saved.revision_date or saved.notice_date) == proof["inputs"][0]["revision"]
    )


def _latest_visible_summary(rows: list[dict], symbol: str, as_of: date) -> Fundamentals | None:
    filings = filing_inputs(rows, symbol)
    proofs = {p["period"]: p for p in quarterly_evidence(filings, symbol, as_of)}
    candidates = []
    for row in rows:
        period = _disclosure_date(row.get("REPORT_DATE"))
        notice = row.get("NOTICE_DATE") or row.get("PUBLISHED_AT")
        revised = _disclosure_date(row.get("UPDATE_DATE"))
        if (
            row.get("SECURITY_CODE", symbol) != symbol
            or period is None
            or not is_report_visible_as_of(period, as_of, notice_date=notice)
            or (row.get("UPDATE_DATE") not in (None, "") and not revised)
            or (revised is not None and not period <= revised <= as_of)
        ):
            continue
        fields = {
            "deducted_net_profit_yoy_pct": proofs.get(period.isoformat(), {}).get("value"),
            "net_profit": _amount(row.get("PARENTNETPROFIT")),
            "revenue": _amount(row.get("TOTALOPERATEREVE")),
            "roe": _amount(row.get("ROEJQ")),
        }
        if any(value is not None for value in fields.values()):
            announced = _disclosure_date(notice)
            candidates.append((period, revised or announced or period, announced, fields, revised))
    if not candidates:
        return None
    period, rank, announced, fields, revised = max(candidates, key=lambda entry: entry[:2])
    tied = [item for item in candidates if item[:2] == (period, rank)]
    if any(item[2] != announced for item in tied):
        return None
    fields = {k: v if all(item[3][k] == v for item in tied) else None for k, v in fields.items()}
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
        revision_date=revised.isoformat() if revised else None,
        latest_quarter=f"{period.year}Q{period.month // 3}",
        quarterly_filings=filings,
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
            if saved is not None and _valid_cached_summary(saved, symbol, as_of):
                results[symbol] = saved
    missing = [symbol for symbol in symbols if symbol not in results]
    if not missing:
        return results

    earliest = as_of - timedelta(days=min(210, as_of.toordinal() - 1))
    end = next(
        date(earliest.year, m, d) for m, d in _REPORT_DEADLINES if (m, d) >= (earliest.month, earliest.day)
    )
    start = min(_dependencies(end)) if end.year > 1 else date.min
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
