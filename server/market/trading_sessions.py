"""Versioned exchange notices. Dates use the trading venue's local day.

Each record is a complete annual set of closed weekdays, not a difference.
A new notice becomes actionable after its publication day. Conflicting
versions and gaps in coverage do not certify a session.
"""

import hashlib
from datetime import date, timedelta
from functools import lru_cache

MARKETS = ("sh", "sz", "bj")
_NOTICES = (
    (
        "sh",
        2025,
        "2024-12-23",
        "https://www.sse.com.cn/disclosure/announcement/general/c/c_20241223_10767108.shtml",
        "0101 0128 0129 0130 0131 0203 0204 0404 0501 0502 0505 0602 1001 1002 1003 1006 1007 1008",
    ),
    (
        "sz",
        2025,
        "2024-12-23",
        "https://www.szse.cn/disclosure/notice/general/t20241223_611283.html",
        "0101 0128 0129 0130 0131 0203 0204 0404 0501 0502 0505 0602 1001 1002 1003 1006 1007 1008",
    ),
    (
        "bj",
        2025,
        "2024-12-23",
        "https://www.bse.cn/important_news/200024437.html",
        "0101 0128 0129 0130 0131 0203 0204 0404 0501 0502 0505 0602 1001 1002 1003 1006 1007 1008",
    ),
    (
        "sh",
        2026,
        "2025-12-22",
        "https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml",
        "0101 0102 0216 0217 0218 0219 0220 0223 0406 0501 0504 0505 0619 0925 1001 1002 1005 1006 1007",
    ),
    (
        "sz",
        2026,
        "2025-12-22",
        "https://www.szse.cn/disclosure/notice/general/t20251222_618087.html",
        "0101 0102 0216 0217 0218 0219 0220 0223 0406 0501 0504 0505 0619 0925 1001 1002 1005 1006 1007",
    ),
    (
        "bj",
        2026,
        "2025-12-22",
        "https://www.bse.cn/important_news/200027428.html",
        "0101 0102 0216 0217 0218 0219 0220 0223 0406 0501 0504 0505 0619 0925 1001 1002 1005 1006 1007",
    ),
)


def market_of(symbol: str) -> str:
    if symbol[:2] in MARKETS:
        return symbol[:2]
    if len(symbol) != 6 or not symbol.isascii() or not symbol.isdigit():
        return ""
    if symbol.startswith(("5", "6")):
        return "sh"
    if symbol.startswith(("4", "8", "92")):
        return "bj"
    if symbol.startswith(("0", "1", "3")):
        return "sz"
    return ""


@lru_cache(maxsize=4096)
def _schedule(market, year, cutoff, notices):
    try:
        visible = [r for r in notices if r[:2] == (market, year) and date.fromisoformat(r[2]) < cutoff]
    except (ValueError, TypeError):
        return None
    if not visible:
        return None
    latest = max(r[2] for r in visible)
    versions = {r for r in visible if r[2] == latest}
    if len(versions) != 1:
        return None
    record = versions.pop()
    closed = record[4].split()
    try:
        if (
            not record[3]
            or len(set(closed)) != len(closed)
            or any(
                len(stamp) != 4
                or not stamp.isascii()
                or not stamp.isdigit()
                or date(year, int(stamp[:2]), int(stamp[2:])).weekday() >= 5
                for stamp in closed
            )
        ):
            return None
    except ValueError:
        return None
    version = hashlib.sha256("|".join(map(str, record)).encode()).hexdigest()
    return latest, record[3], frozenset(closed), version


def is_open(market, day, as_of=None):
    schedule = _schedule(market, day.year, as_of or day, _NOTICES)
    if schedule is None:
        return None
    return day.weekday() < 5 and day.strftime("%m%d") not in schedule[2]


def prior_sessions(market, day, count):
    """Newest first. Never step across a missing annual notice."""
    cursor = day
    found = []
    while len(found) < count and cursor > date.min:
        cursor -= timedelta(days=1)
        status = is_open(market, cursor, day)
        if status is None:
            break
        if status:
            found.append(cursor)
    return found


def session_evidence(market, day):
    record = _schedule(market, day.year, day, _NOTICES)
    status = is_open(market, day)
    result = dict(
        market=market,
        day=day.isoformat(),
        status="unknown",
        previous_open=None,
        calendar_version=None,
        published_at=None,
        source=None,
        valid_from=None,
        valid_to=None,
    )
    if record is None:
        return result
    prior = prior_sessions(market, day, 1)
    result.update(
        status="open" if status else "closed",
        previous_open=prior[0].isoformat() if prior else None,
        calendar_version=record[3],
        published_at=record[0],
        source=record[1],
        valid_from=f"{day.year}-01-01",
        valid_to=f"{day.year}-12-31",
    )
    if prior and prior[0].year != day.year:
        earlier = _schedule(market, prior[0].year, day, _NOTICES)
        result.update(previous_version=earlier[3], previous_source=earlier[1])
    return result


def calendar_coverage(day):
    """Annual notice horizon visible on this Shanghai date, not a forecast."""
    venues = {}
    for market in MARKETS:
        current = _schedule(market, day.year, day, _NOTICES)
        end = None
        if current:
            end = date(day.year, 12, 31)
            while end.year < date.max.year and _schedule(market, end.year + 1, day, _NOTICES):
                end = date(end.year + 1, 12, 31)
        days = (end - day).days if end else None
        venues[market] = {
            "state": "unknown" if days is None else "expiring" if days <= 30 else "ok",
            "through": end.isoformat() if end else None,
            "days_left": days,
            "prior_sessions": len(prior_sessions(market, day, 20)) if current else 0,
        }
    states = {row["state"] for row in venues.values()}
    state = "unknown" if "unknown" in states else "expiring" if "expiring" in states else "ok"
    return {"as_of": day.isoformat(), "state": state, "venues": venues}
