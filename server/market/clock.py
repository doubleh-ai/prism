"""Market timestamps must not depend on the application host's timezone."""

from datetime import datetime, timedelta, timezone
from typing import Literal

MARKET_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")
SessionPhase = Literal[
    "call_auction", "pre_open_freeze", "continuous", "midday_break", "closing_auction", "post_close", "closed"
]


def in_market_hours(now: datetime | None = None) -> bool:
    now = now or datetime.now(MARKET_TZ)
    minutes = now.hour * 60 + now.minute
    return now.weekday() < 5 and 9 * 60 + 15 <= minutes < 15 * 60 + 15


def market_session_phase(now: datetime | None = None) -> SessionPhase:
    now = now or datetime.now(MARKET_TZ)
    if now.tzinfo is not None:
        now = now.astimezone(MARKET_TZ)
    if now.weekday() >= 5:
        return "closed"
    minutes = now.hour * 60 + now.minute
    if minutes < 9 * 60 + 15 or minutes >= 15 * 60:
        return "post_close"
    if minutes < 9 * 60 + 25:
        return "call_auction"
    if minutes < 9 * 60 + 30:
        return "pre_open_freeze"
    if 11 * 60 + 30 <= minutes < 13 * 60:
        return "midday_break"
    if minutes >= 14 * 60 + 57:
        return "closing_auction"
    return "continuous"


def adaptive_swr_ttls(
    active_fresh: float, active_swr: float, *, now: datetime | None = None
) -> tuple[float, float]:
    phase = market_session_phase(now)
    if phase in {"continuous", "closing_auction"}:
        return active_fresh, active_swr
    if phase in {"call_auction", "pre_open_freeze"}:
        return min(active_fresh, 10.0), max(active_swr, 30.0)
    if phase == "midday_break":
        return max(active_fresh * 10, 300.0), max(active_swr * 10, 1800.0)
    return max(active_fresh * 20, 900.0), max(active_swr * 20, 7200.0)


def market_timestamp(value: str, fmt: str = "%Y-%m-%d") -> int | None:
    if not value:
        return None
    try:
        return int(datetime.strptime(str(value).strip(), fmt).replace(tzinfo=MARKET_TZ).timestamp())
    except (TypeError, ValueError, OverflowError):
        return None
