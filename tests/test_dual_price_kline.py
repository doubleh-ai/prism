"""Exercise dual-price K-line requests with synthetic provider bars."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from server.market import kline_reads
from server.market.clock import market_timestamp
from server.market.models import KLine


def bar(day, close, adjustment):
    return KLine(
        timestamp=market_timestamp(day),
        open=close - 1,
        high=close + 1,
        low=close - 2,
        close=close,
        volume=5,
        adjustment=adjustment,
    )


@pytest.mark.parametrize("adjustment", ["qfq", "hfq"])
async def test_prices_are_matched_by_date_in_single_and_batch(monkeypatch, adjustment):
    adjusted = [
        bar("2026-02-02", 17, adjustment),
        bar("2026-02-03", 19, adjustment),
    ]
    raw = [
        bar("2026-02-04", 25, "none"),
        bar("2026-02-03", 21, "none"),
    ]

    class Chain:
        async def get_kline_with_cache(self, symbol, *, period, limit, adjustment):
            assert (symbol, period, limit) == ("600519", "1d", 5)
            return (raw if adjustment == "none" else adjusted), False, False

    monkeypatch.setattr(kline_reads, "get_chain", Chain)
    single = await kline_reads.ashare_kline("600519", "daily", 5, adjustment)
    batch = await kline_reads.ashare_kline_batch(["600519"], "daily", 5, adjustment)
    assert batch["items"] == [single]
    unmatched, matched = single["bars"]
    assert "raw_close" not in unmatched and "adj_factor" not in unmatched
    assert matched["close"] == 19
    assert [matched[field] for field in ("raw_open", "raw_high", "raw_low", "raw_close")] == [20, 22, 19, 21]
    assert matched["adj_factor"] == round(19 / 21, 6)
    assert adjusted[-1].raw_close is None


@pytest.mark.parametrize(("ticker", "adjustment"), [("600519", "none"), ("sh000300", "qfq")])
async def test_unadjusted_contract_stays_compact(monkeypatch, ticker, adjustment):
    original = bar("2026-02-03", 21, "none")
    chain = SimpleNamespace(get_kline_with_cache=AsyncMock(return_value=([original], False, False)))
    monkeypatch.setattr(kline_reads, "get_chain", lambda: chain)
    result = await kline_reads.ashare_kline(ticker, "daily", 5, adjustment)
    assert result["bars"] == [
        {
            "timestamp": original.timestamp,
            "open": 20,
            "high": 22,
            "low": 19,
            "close": 21,
            "volume": 5,
            "turnover": None,
            "adjustment": "none",
            "provenance": None,
        }
    ]
    chain.get_kline_with_cache.assert_awaited_once_with(ticker, period="1d", limit=5, adjustment="none")


async def test_optional_raw_read_can_fail_without_losing_adjusted_bars(monkeypatch):
    adjusted = bar("2026-02-03", 19, "qfq")
    chain = SimpleNamespace(
        get_kline_with_cache=AsyncMock(side_effect=[([adjusted], True, True), RuntimeError("no raw bars")])
    )
    monkeypatch.setattr(kline_reads, "get_chain", lambda: chain)
    result = await kline_reads.ashare_kline("600519", "daily", 5, "qfq")
    assert result["status"] == "available" and result["provenance"]["stale"]
    assert result["bars"][0]["close"] == 19 and "raw_close" not in result["bars"][0]


async def test_batch_deadline_preserves_returned_adjusted_series(monkeypatch):
    async def upstream(symbol, *, period, limit, adjustment):
        if adjustment == "none":
            await asyncio.Future()
        return [bar("2026-02-03", 19, adjustment)], False, False

    monkeypatch.setattr(kline_reads, "_BATCH_SECONDS", 0.03)
    monkeypatch.setattr(kline_reads, "get_chain", lambda: SimpleNamespace(get_kline_with_cache=upstream))
    result = await kline_reads.ashare_kline_batch(["600519"], "daily", 5, "qfq")
    [item] = result["items"]
    assert item["status"] == "available"
    assert item["bars"][0]["close"] == 19 and "raw_close" not in item["bars"][0]
