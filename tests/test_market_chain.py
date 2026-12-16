"""ProviderChain — failover order, dead-provider skip, stale fallback."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from server.market import chain as chain_module
from server.market.cache import MarketCache
from server.market.chain import ProviderChain
from server.market.models import Fundamentals, KLine, Quote
from server.market.provider import (
    NoProviderAvailable,
    ProviderUnavailable,
)


class FakeProvider:
    def __init__(self, name, quote=None, fail=False, raise_notfound=False):
        self.name = name
        self._quote = quote or Quote(
            ticker="X",
            price=1.0,
            timestamp=1,
            source=name,
        )
        self._fail = fail
        self._raise_notfound = raise_notfound
        self.calls = 0

    async def get_quote(self, ticker):
        self.calls += 1
        if self._raise_notfound:
            raise ProviderUnavailable(f"{self.name} simulated not-found")
        if self._fail:
            raise ProviderUnavailable(f"{self.name} down")
        return self._quote.model_copy(update={"source": self.name, "ticker": ticker})

    async def get_kline(self, ticker, period="1d", limit=120, *, adjustment="none"):
        if self._fail:
            raise ProviderUnavailable(f"{self.name} down")
        return []

    async def get_fundamentals(self, ticker):
        if self._fail:
            raise ProviderUnavailable(f"{self.name} down")
        return Fundamentals(ticker=ticker, timestamp=1, source=self.name)

    async def search(self, query, limit=10):
        if self._fail:
            raise ProviderUnavailable(f"{self.name} down")
        return []

    async def health(self):
        return not self._fail


@pytest.mark.parametrize("updates", [{"stale": True}, {"ticker": "600519"}])
async def test_fundamentals_never_promote_stale_or_foreign_filings(updates):
    bad, good = FakeProvider("bad"), FakeProvider("good")
    ticker = "600030"
    invalid = (await bad.get_fundamentals(ticker)).model_copy(update=updates)
    bad.get_fundamentals = AsyncMock(return_value=invalid)
    bad.get_fundamentals_batch = AsyncMock(return_value={ticker: invalid})
    chain = ProviderChain([bad, good], cache=MarketCache())
    for row, stale in [
        (await chain.get_fundamentals_batch([ticker]))[ticker],
        await chain.get_fundamentals(ticker),
    ]:
        assert (row.ticker, row.source, stale) == (ticker, "good", False)


async def test_adjustment_contract_separates_cache_and_rejects_wrong_fallback():
    class Bars(FakeProvider):
        async def get_kline(self, ticker, period="1d", limit=120, *, adjustment="none"):
            self.calls += 1
            actual = "unknown" if self.name == "unknown" else adjustment
            return [KLine(timestamp=1, open=10, high=10, low=10, close=10, volume=1, adjustment=actual)]

    unknown, correct = Bars("unknown"), Bars("correct")
    cache = MarketCache()
    # Old cache data cannot certify its adjustment and must not be reused.
    cache.set("kline-v2:correct:600519:1d:120", [{"timestamp": 1, "close": 999}], ttl=60)
    chain = ProviderChain([unknown, correct], cache=cache)
    for adjustment in ("none", "qfq", "hfq"):
        bars, stale = await chain.get_kline("600519", adjustment=adjustment)
        assert not stale and bars[0].adjustment == adjustment
        assert (await chain.get_kline("600519", adjustment=adjustment))[0] == bars
    assert unknown.calls == correct.calls == 3
    correct._fail = True
    with pytest.raises(NoProviderAvailable):
        await ProviderChain([unknown], cache=MarketCache()).get_kline("600519")


async def test_mismatched_stale_cache_is_not_a_valid_fallback():
    bar = KLine(timestamp=1, open=10, high=10, low=10, close=10, volume=1, adjustment="qfq")
    cache = MarketCache()
    cache.set("kline-v3:down:600519:1d:120:none", [bar.model_dump()], ttl=-1)
    with pytest.raises(NoProviderAvailable):
        await ProviderChain([FakeProvider("down", fail=True)], cache=cache).get_kline("600519")


@pytest.mark.asyncio
async def test_first_provider_succeeds():
    cache = MarketCache()
    a = FakeProvider("a")
    b = FakeProvider("b")
    chain = ProviderChain([a, b], cache=cache)
    quote, stale = await chain.get_quote("600519")
    assert quote.source == "a"
    assert stale is False
    assert a.calls == 1
    assert b.calls == 0


@pytest.mark.asyncio
async def test_failover_to_second_provider():
    cache = MarketCache()
    a = FakeProvider("a", fail=True)
    b = FakeProvider("b")
    chain = ProviderChain([a, b], cache=cache)
    quote, stale = await chain.get_quote("600519")
    assert quote.source == "b"
    assert a.calls == 1
    assert b.calls == 1


async def test_batch_quotes_keep_fresh_hits_and_single_quote_fallbacks():
    class PartialBatch(FakeProvider):
        async def get_quotes_batch(self, tickers):
            batch_calls.append(tickers)
            return {"600002": Quote(ticker="600002", price=2, timestamp=1, source=self.name)}

    class PartialSingle(FakeProvider):
        async def get_quote(self, ticker):
            single_calls.append(ticker)
            if ticker != "600003":
                raise ProviderUnavailable("missing fixture")
            return await super().get_quote(ticker)

    batch_calls, single_calls = [], []
    cache = MarketCache()
    chain = ProviderChain([PartialBatch("batch", fail=True), PartialSingle("single")], cache=cache)
    for symbol, ttl in (("600001", 60), ("600004", -1)):
        cached = Quote(ticker=symbol, price=10, timestamp=1, source="batch")
        cache.set(chain._cache_key("quote", "batch", symbol), cached.model_dump(), ttl=ttl)

    quotes = await chain.get_quotes_batch(["600001", "600002", "600003", "600004", "600005"])

    assert batch_calls == [["600002", "600003", "600004", "600005"]]
    assert sorted(single_calls) == ["600003", "600004", "600005"]
    assert quotes["600001"]["price"] == 10 and not quotes["600001"]["stale"]
    assert quotes["600002"]["price"] == 2 and not quotes["600002"]["stale"]
    assert quotes["600003"]["source"] == "single" and not quotes["600003"]["stale"]
    assert quotes["600004"]["price"] == 10 and quotes["600004"]["stale"]
    assert quotes["600005"] == {"error": "unavailable"}


@pytest.mark.parametrize("batch_failed", [False, True])
async def test_batch_quotes_bound_single_quote_wait_after_batch_attempt(monkeypatch, batch_failed):
    batch_quote = Quote(ticker="600002", price=2, timestamp=1, source="batch")

    class Batch(FakeProvider):
        async def get_quotes_batch(self, tickers):
            if batch_failed:
                raise ProviderUnavailable("batch failure")
            return {batch_quote.ticker: batch_quote}

    slow_quote_started = asyncio.Event()

    async def single_quote(ticker):
        if ticker == "600001":
            slow_quote_started.set()
            await asyncio.Future()
        return batch_quote, False

    monkeypatch.setattr(chain_module, "_QUOTE_BATCH_FALLBACK_TIMEOUT", 0.02)
    chain = ProviderChain([Batch("batch")], cache=MarketCache())
    fetch_one = AsyncMock(side_effect=single_quote)
    monkeypatch.setattr(chain, "get_quote", fetch_one)

    results = await asyncio.wait_for(chain.get_quotes_batch(["600001", "600002"]), timeout=1)

    assert slow_quote_started.is_set()
    assert results["600001"] == {"error": "unavailable"}
    assert results["600002"] == batch_quote.model_dump()
    assert fetch_one.await_count == (2 if batch_failed else 1)


async def test_batch_quotes_without_batch_provider_keep_single_quote_behavior(monkeypatch):
    monkeypatch.setattr(chain_module, "_QUOTE_BATCH_FALLBACK_TIMEOUT", 0)
    provider = FakeProvider("single")
    chain = ProviderChain([provider], cache=MarketCache())

    results = await chain.get_quotes_batch(["600001"])

    assert results["600001"]["source"] == "single"
    assert provider.calls == 1


async def test_batch_fundamentals_mix_fresh_cache_provider_and_single_fallback():
    class PartialBatch(FakeProvider):
        async def get_fundamentals_batch(self, tickers):
            batch_calls.append(tickers)
            return {"600002": Fundamentals(ticker="600002", timestamp=1, source=self.name, roe=5.0)}

    class PartialSingle(FakeProvider):
        async def get_fundamentals(self, ticker):
            single_calls.append(ticker)
            if ticker != "600003":
                raise ProviderUnavailable("missing fixture")
            return await super().get_fundamentals(ticker)

    batch_calls, single_calls = [], []
    cache = MarketCache()
    chain = ProviderChain([PartialBatch("batch", fail=True), PartialSingle("single")], cache=cache)
    for symbol, ttl in (("600001", 60), ("600004", -1)):
        fund = Fundamentals(ticker=symbol, timestamp=1, source="batch", pb=2.0)
        cache.set(chain._cache_key("fundamentals", "batch", symbol), fund.model_dump(), ttl=ttl)

    symbols = ["600001", "600002", "600003", "600004", "600005", "600002"]
    results = await chain.get_fundamentals_batch(symbols)

    assert batch_calls == [["600002", "600003", "600004", "600005"]]
    assert sorted(single_calls) == ["600003", "600004", "600005"]
    assert list(results) == symbols[:4]
    assert results["600001"][0].pb == 2.0 and results["600001"][1] is False
    assert results["600002"][0].roe == 5.0 and results["600002"][1] is False
    assert results["600003"][0].source == "single" and results["600003"][1] is False
    assert results["600004"][0].stale and results["600004"][1] is True
    assert await chain.get_fundamentals_batch(symbols[:3]) == {
        symbol: results[symbol] for symbol in symbols[:3]
    }
    assert len(batch_calls) == 1 and len(single_calls) == 3


@pytest.mark.asyncio
async def test_stale_fallback_when_all_fail():
    cache = MarketCache()
    # Pre-seed cache with an EXPIRED entry so the chain treats it as stale
    # (chain.py checks fresh cache first and returns immediately; only when
    # cache.get() returns None does it try providers and fall back to get_stale).
    import time

    cache.set(
        "quote:akshare:600519",
        {"ticker": "600519", "price": 999.0, "timestamp": 1, "source": "akshare"},
        ttl=1,
    )
    time.sleep(1.2)
    a = FakeProvider("akshare", fail=True)
    b = FakeProvider("baostock", fail=True)
    chain = ProviderChain([a, b], cache=cache)
    quote, stale = await chain.get_quote("600519")
    assert quote.price == 999.0
    assert stale is True


@pytest.mark.asyncio
async def test_no_provider_no_cache_raises():
    cache = MarketCache()
    a = FakeProvider("a", fail=True)
    b = FakeProvider("b", fail=True)
    chain = ProviderChain([a, b], cache=cache)
    with pytest.raises(NoProviderAvailable):
        await chain.get_quote("600519")


@pytest.mark.asyncio
async def test_health_reports_per_provider():
    cache = MarketCache()
    a = FakeProvider("a", fail=True)
    b = FakeProvider("b")
    chain = ProviderChain([a, b], cache=cache)
    h = await chain.health()
    assert h == {"a": False, "b": True}


@pytest.mark.asyncio
async def test_caches_successful_result():
    cache = MarketCache()
    a = FakeProvider("a")
    chain = ProviderChain([a], cache=cache, ttls={"quote": 60})
    await chain.get_quote("600519")
    # Second call: provider NOT called again, served from cache
    a.calls = 0
    quote, stale = await chain.get_quote("600519")
    assert quote.price == 1.0
    assert stale is False
    assert a.calls == 0


@pytest.mark.asyncio
async def test_concurrent_requests_coalesce_to_single_upstream_call():
    """When N callers hit a fresh-cache miss simultaneously for the same
    ticker, the chain must make exactly 1 upstream call, not N."""
    cache = MarketCache()

    class SlowProvider:
        name = "slow"

        def __init__(self):
            self.calls = 0

        async def get_quote(self, ticker):
            self.calls += 1
            # Hold the call long enough that concurrent callers pile up
            await asyncio.sleep(0.2)
            return Quote(ticker=ticker, price=10.0, timestamp=1, source=self.name)

        async def get_kline(self, *a, **k):
            return []

        async def get_fundamentals(self, *a, **k):
            return Fundamentals(ticker=a[0], timestamp=1, source=self.name)

        async def search(self, *a, **k):
            return []

        async def health(self):
            return True

    p = SlowProvider()
    chain = ProviderChain([p], cache=cache)
    results = await asyncio.gather(*[chain.get_quote("600519") for _ in range(10)])
    assert all(r[0].price == 10.0 for r in results)
    assert p.calls == 1, f"expected 1 upstream call, got {p.calls}"


@pytest.mark.asyncio
async def test_kline_chain_normalizes_daily_only_provider_and_uses_adjustment_cache_key():
    class DailyOnlyProvider(FakeProvider):
        name = "daily-only"

        async def get_kline(self, ticker, period="1d", limit=120, *, adjustment="none"):
            return [
                KLine(adjustment="none", timestamp=1706486400, open=10, high=12, low=9, close=11, volume=100),
                KLine(
                    adjustment="none", timestamp=1706832000, open=11, high=14, low=10, close=13, volume=200
                ),
                KLine(
                    adjustment="none", timestamp=1707091200, open=13, high=15, low=12, close=14, volume=300
                ),
            ]

    cache = MarketCache()
    chain = ProviderChain([DailyOnlyProvider("daily-only")], cache=cache)
    bars, stale = await chain.get_kline("600519", period="1w", limit=2)

    assert stale is False
    assert len(bars) == 2
    assert (bars[0].open, bars[0].close, bars[0].volume) == (10, 13, 300)
    cached, _ = cache.get("kline-v3:daily-only:600519:1w:2:none")
    assert cached is not None


@pytest.mark.parametrize("ttl", [60, -1])
async def test_legacy_tencent_quote_cache_cannot_reintroduce_old_units(ttl):
    cache = MarketCache()
    old = Quote(ticker="600519", price=1435.26, volume=41780, turnover=595483, timestamp=1, source="tencent")
    cache.set("quote:tencent:600519", old.model_dump(), ttl=ttl)
    provider = FakeProvider("tencent", fail=True)
    chain = ProviderChain([provider], cache=cache)
    with pytest.raises(NoProviderAvailable):
        await chain.get_quote("600519")

    provider._fail = False
    provider._quote = old.model_copy(update={"volume": 4178000, "turnover": 5954830000})
    quote, stale = await chain.get_quote("600519")
    assert (quote.volume, quote.turnover, stale) == (4178000, 5954830000, False)
    calls = provider.calls
    assert await chain.get_quote("600519") == (quote, False)
    assert provider.calls == calls
    cache.set("quote-shares-cny:tencent:600519", quote.model_dump(), ttl=-1)
    provider._fail = True
    fallback, stale = await chain.get_quote("600519")
    assert (fallback.volume, fallback.turnover, stale) == (4178000, 5954830000, True)
