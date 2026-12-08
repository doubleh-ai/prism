"""Offline Shanghai session and quote-cache quarantine checks."""

from datetime import UTC, datetime

import pytest

from server.market.cache import MarketCache, provider_cache_key
from server.market.chain import ProviderChain
from server.market.clock import MARKET_TZ, adaptive_swr_ttls, in_market_hours, market_session_phase
from server.market.models import Quote
from server.market.provider import ProviderUnavailable
from server.market.tick_sanity import inspect_quote_sanity

_SYMBOL = "600519"
_OPEN = int(datetime(2026, 3, 2, 10, tzinfo=MARKET_TZ).timestamp())


@pytest.mark.parametrize(
    ("day", "hour", "minute", "phase", "ttls"),
    [
        (2, 9, 14, "post_close", (900, 7200)),
        (2, 9, 15, "call_auction", (10, 45)),
        (2, 9, 25, "pre_open_freeze", (10, 45)),
        (2, 9, 30, "continuous", (20, 45)),
        (2, 11, 30, "midday_break", (300, 1800)),
        (2, 13, 0, "continuous", (20, 45)),
        (2, 14, 57, "closing_auction", (20, 45)),
        (2, 15, 0, "post_close", (900, 7200)),
        (7, 10, 0, "closed", (900, 7200)),
    ],
)
def test_session_boundaries_in_shanghai_and_utc(day, hour, minute, phase, ttls):
    now = datetime(2026, 3, day, hour, minute, tzinfo=MARKET_TZ)
    assert market_session_phase(now) == market_session_phase(now.astimezone(UTC)) == phase
    assert adaptive_swr_ttls(20, 45, now=now) == ttls
    if phase == "midday_break":
        assert in_market_hours(now)
        assert adaptive_swr_ttls(50, 400, now=now) == (500, 4000)


def quote(**updates):
    return Quote(
        **(
            {
                "ticker": _SYMBOL,
                "price": 100,
                "volume": 10_000,
                "prev_close": 100,
                "timestamp": _OPEN,
                "source": "fixture",
            }
            | updates
        )
    )


class Feed:
    def __init__(self, name, sample):
        self.name = name
        self.sample = sample

    async def get_quote(self, ticker):
        if self.sample is None:
            raise ProviderUnavailable("fixture unavailable")
        return self.sample

    async def get_quotes_batch(self, tickers):
        return {ticker: await self.get_quote(ticker) for ticker in tickers}


async def read(chain, batch):
    if batch:
        return (await chain.get_quotes_batch([_SYMBOL]))[_SYMBOL]
    sample, _ = await chain.get_quote(_SYMBOL)
    return sample.model_dump()


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize(
    ("changes", "flag"),
    [
        ({"price": 0}, "non_positive_price"),
        ({"high": 98, "low": 101}, "inverted_hl_range"),
        ({"high": 99, "low": 98}, "inverted_hl_range"),
        ({"volume": 8_000}, "intraday_volume_regression"),
        ({"price": 1000}, "extreme_price_jump"),
    ],
)
async def test_bad_tick_fails_over_without_cache_poisoning(batch, changes, flag):
    prior = quote(timestamp=_OPEN - 60, source="primary")
    suspect = quote(**changes)
    assert flag in inspect_quote_sanity(suspect, prev_quote=prior.model_dump())
    cache = MarketCache()
    primary_key = provider_cache_key("quote", "primary", _SYMBOL)
    cache.set(primary_key, prior.model_dump(), ttl=-1)
    chain = ProviderChain([Feed("primary", suspect), Feed("secondary", quote(price=101))], cache=cache)
    result = await read(chain, batch)
    assert result["source"] == "secondary" and result["price"] == 101 and not result["suspect_tick"]
    assert cache.get_stale(primary_key)[0] == prior.model_dump()
    assert cache.get(provider_cache_key("quote", "secondary", _SYMBOL))[0] == result


@pytest.mark.parametrize("batch", [False, True])
async def test_all_bad_returns_clean_stale_or_marks_snapshot_without_saving(batch):
    cache = MarketCache()
    key = provider_cache_key("quote", "primary", _SYMBOL)
    chain = ProviderChain([Feed("primary", quote(price=0)), Feed("secondary", None)], cache=cache)
    result = await read(chain, batch)
    assert result["suspect_tick"] and "non_positive_price" in result["anomaly_flags"]
    assert cache.get_stale(key)[0] is None

    clean = quote(source="primary", timestamp=_OPEN - 60)
    cache.set(key, clean.model_dump(), ttl=-1)
    result = await read(chain, batch)
    assert result == {**clean.model_dump(), "stale": True}
    assert cache.get_stale(key)[0] == clean.model_dump()


def test_new_sessions_and_relaxed_board_boundaries():
    assert inspect_quote_sanity(quote(volume=1), prev_quote=quote(timestamp=_OPEN - 3 * 86400)) == []
    assert inspect_quote_sanity(quote(price=0, prev_close=None), phase="pre_open_freeze") == []
    assert inspect_quote_sanity(quote(ticker="301123", price=135)) == []
    assert inspect_quote_sanity(quote(ticker="bj920123", price=145.1)) == ["extreme_price_jump"]
    assert inspect_quote_sanity(quote(name="*ST 测试", price=112.1)) == ["extreme_price_jump"]
    assert inspect_quote_sanity(quote(name="N样本", price=200)) == []
    assert inspect_quote_sanity(quote(ticker="sh000300", price=200)) == []
