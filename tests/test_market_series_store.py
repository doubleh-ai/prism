"""Offline regression tests for the finalized market-series database."""

import sqlite3
import time
from datetime import date, datetime, timedelta

import httpx
import pytest

from server import config, database, futures_spot_history, public_network
from server.market import chain as market_chain
from server.market.cache import MarketCache
from server.market.clock import MARKET_TZ, market_timestamp
from server.market.models import KLine, KLineProvenance
from server.market.series_store import SeriesStore


def _weekdays(end: date, count: int) -> list[date]:
    days = []
    while len(days) < count:
        if end.weekday() < 5:
            days.append(end)
        end -= timedelta(days=1)
    return days[::-1]


class _DailyProvider:
    name = "synthetic"

    def __init__(self, days):
        self.days = days
        self.calls = []
        self.price = 10
        self.fail_limit = None

    async def get_kline(self, ticker, period, limit, *, adjustment):
        self.calls.append((ticker, period, limit, adjustment))
        if limit == self.fail_limit:
            raise RuntimeError("synthetic provider timeout")
        return [
            KLine(
                timestamp=market_timestamp(day.isoformat()),
                open=self.price,
                low=self.price,
                high=self.price,
                close=self.price,
                volume=1200,
                turnover=12345,
                adjustment=adjustment,
                provenance=KLineProvenance(
                    source="sina",
                    source_url=f"https://finance.sina.com.cn/quotes/{ticker}",
                    adapter=self.name,
                    retrieved_at=int(time.time()),
                ),
            )
            for day in self.days[-limit:]
        ]


def _at(monkeypatch, day: str, market_time="16:00"):
    now = datetime.fromisoformat(f"{day}T{market_time}").replace(tzinfo=MARKET_TZ)
    monkeypatch.setattr(market_chain, "market_now", lambda: now)
    return now.date()


def _chain(provider):
    return market_chain.ProviderChain([provider], MarketCache())


def test_market_cache_l1_skips_sql_and_observes_direct_updates():
    cache = MarketCache()
    key = "fixture:market-cache-coherence"
    value = {"bars": [{"close": 10}]}
    cache.set(key, value, ttl=120)
    statements = []
    with database.get_cache_db() as db:
        db.set_trace_callback(statements.append)
        try:
            result, stale = cache.get(key)
            assert not stale and result == value
            result["bars"][0]["close"] = 0
            assert cache.get(key) == (value, False)
            assert statements == []

            db.execute("UPDATE market_cache SET expires_at=0 WHERE cache_key=?", [key])
            assert cache.get(key) == (None, False)
            assert cache.get_stale(key) == (None, True)

            db.execute("UPDATE market_cache SET expires_at=? WHERE cache_key=?", [time.time() + 120, key])
            assert cache.get(key) == (value, False)
        finally:
            db.set_trace_callback(None)


async def test_series_l1_returns_isolated_containers_and_observes_later_writes(monkeypatch):
    first, second = date(2026, 11, 19), date(2026, 11, 20)
    key = ("600519", "1d", "none")
    provider = _DailyProvider([first, second])
    bars = await provider.get_kline(*key[:2], limit=2, adjustment=key[2])
    store = SeriesStore()
    store.write_bars(key, {first: bars[0]}, revision=0, replace=False)
    store.write_spot_days("CU", [{"date": first.isoformat(), "spot": 1234}])
    warm, revision = store.read_bars(key, 2)
    spots = store.read_spot_days("CU", first, second)
    warm.clear()
    spots[0]["spot"] = 0

    with monkeypatch.context() as no_sql:
        no_sql.setattr(store, "_connection", lambda: pytest.fail("warm reads should use the L1 cache"))
        assert store.read_bars(key, 2) == ([bars[0]], 1)
        assert store.read_spot_days("CU", first, second)[0]["spot"] == 1234

    store.write_bars(key, {second: bars[1]}, revision=revision, replace=False)
    with sqlite3.connect(store.path) as db:
        db.execute("DELETE FROM spot_days WHERE symbol=?", ["CU"])
    assert store.read_bars(key, 2) == (bars, 2)
    assert store.read_spot_days("CU", first, second) == []


@pytest.mark.parametrize("index", ["sh000001", "sh000300", "sz399006", "sh000905", "sh000852", "sh000016"])
@pytest.mark.parametrize("adjustment", ["qfq", "hfq"])
async def test_index_adjustments_request_actual_unadjusted_bars(monkeypatch, index, adjustment):
    day = _at(monkeypatch, "2026-11-20")
    upstream = _DailyProvider(_weekdays(day, 10))
    market = _chain(upstream)
    bars, stale, hit = await market.get_kline_with_cache(
        index, period="daily", limit=10, adjustment=adjustment
    )
    assert len(bars) == 10 and not stale and not hit
    assert {bar.adjustment for bar in bars} == {"none"}
    assert upstream.calls == [(index, "1d", 10, "none")]
    assert (await market.get_kline_with_cache(index, limit=5, adjustment="none")) == (bars[-5:], False, True)


async def test_warm_daily_cache_persists_and_reads_500_bars_under_50ms(monkeypatch, tmp_path):
    day = _at(monkeypatch, "2026-11-20")
    provider = _DailyProvider(_weekdays(day, 500))
    cold, stale, hit = await _chain(provider).get_kline_with_cache("600519", limit=500)
    assert len(cold) == 500 and not stale and not hit
    assert SeriesStore().path.parent == config.DATA_DIR

    import sys

    started = time.perf_counter()
    warm = await _chain(provider).get_kline_with_cache("600519", limit=500)
    budget = 0.250 if sys.gettrace() is not None else 0.050
    assert time.perf_counter() - started < budget
    assert warm == (cold, False, True)
    assert len(provider.calls) == 1
    assert all(bar.provenance.source_url == cold[-1].provenance.source_url for bar in warm[0])

    other_dir = tmp_path / "other-market-cache"
    monkeypatch.setenv("STOCK_DATA_DIR", str(other_dir))
    monkeypatch.setattr(config, "DATA_DIR", other_dir)
    rows, revision = SeriesStore().read_bars(("600519", "1d", "none"), 500)
    assert rows == [] and revision == 0 and SeriesStore().path.parent == other_dir


async def test_incremental_tail_and_close_settlement(monkeypatch):
    friday = _at(monkeypatch, "2026-11-20")
    provider = _DailyProvider(_weekdays(friday, 15))
    market = _chain(provider)
    await market.get_kline_with_cache("600519", limit=15)

    monday = _at(monkeypatch, "2026-11-23", "14:00")
    provider.days.append(monday)
    intraday, stale, hit = await market.get_kline_with_cache("600519", limit=15)
    assert not stale and not hit
    assert len(intraday) == 15 and intraday[-1].timestamp == market_timestamp(monday.isoformat())
    assert provider.calls[-1][2] == 4
    stored, _ = SeriesStore().read_bars(("600519", "1d", "none"), 15)
    assert stored[-1].timestamp == market_timestamp(friday.isoformat())

    _at(monkeypatch, "2026-11-23", "15:35")
    provider.price = 11
    retail_time = market_chain.market_now().timestamp()
    monkeypatch.setattr(time, "time", lambda: retail_time)
    # Stamp the earlier provider snapshot before the settlement boundary.
    cache = MarketCache()
    old = [bar.model_dump() for bar in intraday[-4:]]
    for row in old:
        row["provenance"]["retrieved_at"] = int(retail_time) - 60
    cache.set("kline-v3:synthetic:600519:1d:4:none", old, ttl=300)
    closed, stale, hit = await market.get_kline_with_cache("600519", limit=15)
    assert not stale and not hit and closed[-1].close == 11
    assert provider.calls[-1][2] == 4 and len(provider.calls) == 3
    assert await _chain(provider).get_kline_with_cache("600519", limit=15) == (closed, False, True)


@pytest.mark.parametrize("adjustment", ["qfq", "hfq"])
async def test_adjustment_drift_refetches_full_window_and_removes_out_of_window_bars(monkeypatch, adjustment):
    tuesday = _at(monkeypatch, "2026-11-24")
    provider = _DailyProvider(_weekdays(tuesday, 30))
    market = _chain(provider)
    await market.get_kline_with_cache("600519", limit=30, adjustment=adjustment)

    wednesday = _at(monkeypatch, "2026-11-25")
    provider.days.append(wednesday)
    provider.price = 10.1
    bars, stale, hit = await market.get_kline_with_cache("600519", limit=20, adjustment=adjustment)
    assert not stale and not hit and len(bars) == 20 and {bar.close for bar in bars} == {10.1}
    assert [call[2] for call in provider.calls] == [30, 2, 20]
    retained, _ = SeriesStore().read_bars(("600519", "1d", adjustment), 30)
    assert retained == bars

    # The pre-adjustment TTL for a larger window can still exist, so the
    # adjusted overlap must also be checked when expanding the cached window.
    wider, stale, hit = await market.get_kline_with_cache("600519", limit=30, adjustment=adjustment)
    assert len(wider) == 30 and {bar.close for bar in wider} == {10.1}
    assert not stale and not hit and [call[2] for call in provider.calls] == [30, 2, 20, 30]


async def test_adjustment_drift_keeps_coherent_stale_window_if_refresh_fails(monkeypatch):
    day = _at(monkeypatch, "2026-11-24")
    provider = _DailyProvider(_weekdays(day, 20))
    market = _chain(provider)
    settled, _, _ = await market.get_kline_with_cache("600519", limit=20, adjustment="qfq")
    day = _at(monkeypatch, "2026-11-25")
    provider.days.append(day)
    provider.price = 11
    provider.fail_limit = 20
    assert await market.get_kline_with_cache("600519", limit=20, adjustment="qfq") == (settled, True, False)
    provider.fail_limit = None
    recent, stale, hit = await market.get_kline_with_cache("600519", limit=20, adjustment="qfq")
    assert not stale and not hit and len(recent) == 20 and {bar.close for bar in recent} == {11}


async def test_spot_history_persists_known_days_retries_transient_and_fetches_missing_tail(
    monkeypatch, tmp_path
):
    spot = futures_spot_history
    monkeypatch.setattr(spot, "_today", lambda: date(2026, 11, 24))
    calls = []
    statuses = {17: "no_publication", 18: "not_listed", 19: "timeout"}

    async def read_day(_client, _semaphore, _symbol, day, _deadline):
        calls.append(day.day)
        return {
            "date": day.isoformat(),
            "url": spot.futures_basis.page_url(day),
            "status": statuses.get(day.day, "row"),
            "spot": 1234,
            "futures": 1200,
        }

    def client(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(lambda _: pytest.fail("unexpected HTTP")))

    monkeypatch.setattr(public_network, "async_client", client)
    monkeypatch.setattr(spot, "_read_day", read_day)
    first = await spot.history("CU", "2026-11-16", "2026-11-19")
    assert not first["cache_hit"] and first["status"] == "spot_history_unavailable"
    assert calls == [16, 17, 18, 19]
    with sqlite3.connect(SeriesStore().path) as db:
        retained = db.execute("SELECT trade_date FROM spot_days ORDER BY trade_date").fetchall()
    assert [row[0] for row in retained] == ["2026-11-16", "2026-11-17", "2026-11-18"]

    statuses[19] = "row"
    updated = await spot.history("CU0", "2026-11-16", "2026-11-20")
    assert calls[-2:] == [19, 20]
    assert updated["status"] == "collected" and not updated["cache_hit"]
    assert [row["status"] for row in updated["missing_dates"]] == ["no_publication", "not_listed"]

    started = time.perf_counter()
    warm = await spot.history("CU", "2026-11-16", "2026-11-20")
    assert time.perf_counter() - started < 0.050
    assert warm["cache_hit"] and warm["requested_contract"] == "CU"
    assert warm["observations"] == updated["observations"]
    assert warm["source"] == updated["source"] and warm["collected_at"] == updated["collected_at"]
    assert calls == [16, 17, 18, 19, 19, 20]

    other_dir = tmp_path / "second-spot-series"
    monkeypatch.setenv("STOCK_DATA_DIR", str(other_dir))
    monkeypatch.setattr(config, "DATA_DIR", other_dir)
    separate = await spot.history("CU", "2026-11-16", "2026-11-20")
    assert not separate["cache_hit"] and calls[-5:] == [16, 17, 18, 19, 20]
