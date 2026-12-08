"""Check public quote snapshots before they can replace retained observations."""

from datetime import datetime
from math import isfinite

from .clock import MARKET_TZ, SessionPhase, market_session_phase
from .models import Quote
from .series_store import is_index_symbol

_PRICE_REQUIRED = {"continuous", "closing_auction", "midday_break", "post_close"}


def _jump_limit(quote: Quote) -> float | None:
    name = (quote.name or "").strip().upper()
    if is_index_symbol(quote.ticker) or name.startswith(("N", "C")):
        return None
    code = quote.ticker.lower()
    if code.startswith(("sh", "sz", "bj")):
        code = code[2:]
    if "ST" in name:
        return 0.12
    if code.startswith(("300", "301", "688")):
        return 0.35
    if code.startswith(("8", "4", "920")):
        return 0.45
    return 0.22


def inspect_quote_sanity(
    quote: Quote, *, prev_quote: Quote | dict | None = None, phase: SessionPhase | None = None
) -> list[str]:
    """Return repeatable anomaly flags using the quote's Shanghai observation time."""
    observed = datetime.fromtimestamp(quote.timestamp, MARKET_TZ)
    phase = phase or market_session_phase(observed)
    flags = []
    price, high, low = quote.price, quote.high, quote.low
    if price is None or not isfinite(price):
        if price is not None:
            flags.append("non_finite_price")
        elif phase in _PRICE_REQUIRED:
            flags.append("non_positive_price")
    elif phase in _PRICE_REQUIRED and price <= 0:
        flags.append("non_positive_price")
    if (
        high is not None
        and low is not None
        and high > 0
        and low > 0
        and (high + 1e-6 < low or (price is not None and not low - 1e-4 <= price <= high + 1e-4))
    ):
        flags.append("inverted_hl_range")

    if prev_quote is not None and quote.volume is not None:
        if isinstance(prev_quote, dict):
            previous_timestamp, previous_volume = prev_quote.get("timestamp"), prev_quote.get("volume")
        else:
            previous_timestamp, previous_volume = prev_quote.timestamp, prev_quote.volume
        if (
            type(previous_timestamp) in (int, float)
            and 0 < previous_timestamp <= quote.timestamp
            and type(previous_volume) in (int, float)
            and quote.volume + 1e-6 < previous_volume * 0.999
            and observed.date() == datetime.fromtimestamp(previous_timestamp, MARKET_TZ).date()
        ):
            flags.append("intraday_volume_regression")

    previous_close = quote.prev_close
    limit = _jump_limit(quote)
    if (
        limit is not None
        and price is not None
        and price > 0
        and previous_close is not None
        and previous_close > 0
        and abs(price - previous_close) > previous_close * limit + 1e-6
    ):
        flags.append("extreme_price_jump")
    return flags
