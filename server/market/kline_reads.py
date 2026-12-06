"""Shared single and bounded-batch reads for published K lines."""

import asyncio
import json
import math
from datetime import datetime

from ..source_urls import source_display_payload
from .clock import MARKET_TZ
from .factory import get_chain
from .models import KLine, PriceAdjustment, describe_kline
from .provider import NoProviderAvailable, ProviderError
from .series_store import effective_kline_adjustment

_BATCH_SECONDS = 24


def _valid_bar(bar: KLine) -> bool:
    return (
        all(math.isfinite(value) for value in (bar.low, bar.open, bar.close, bar.high, bar.volume))
        and 0 < bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high
        and bar.volume >= 0
    )


async def ashare_kline(symbol: str, period: str, limit: int, adjustment: PriceAdjustment = "none") -> dict:
    provider_period = {"daily": "1d", "weekly": "1w", "monthly": "1m"}[period]
    effective_adjustment = effective_kline_adjustment(symbol, adjustment)
    try:
        raw, stale, cache_hit = await get_chain().get_kline_with_cache(
            symbol, period=provider_period, limit=limit, adjustment=effective_adjustment
        )
    except (NoProviderAvailable, ProviderError):
        raw, stale, cache_hit = [], False, False
    bars = sorted((bar for bar in raw if _valid_bar(bar)), key=lambda bar: bar.timestamp)[-limit:]
    return _kline_payload(symbol, period, adjustment, effective_adjustment, bars, stale, cache_hit)


def _kline_payload(symbol, period, adjustment, effective_adjustment, bars, stale, cache_hit):
    provenance = describe_kline(bars, stale=stale)
    timestamp = provenance["data_timestamp"]
    data_as_of = datetime.fromtimestamp(timestamp, MARKET_TZ).date().isoformat() if timestamp else None
    return source_display_payload(
        {
            "status": "available" if bars else "unavailable",
            "symbol": symbol,
            "period": period,
            "adjustment": adjustment,
            "effective_adjustment": effective_adjustment,
            "cache_hit": cache_hit,
            "data_as_of": data_as_of,
            "timezone": "Asia/Shanghai",
            "units": {"price": "CNY", "volume": "shares", "turnover": "CNY"},
            "bars": [bar.model_dump(mode="json") for bar in bars],
            "provenance": provenance,
        }
    )


async def ashare_kline_batch(
    symbols: list[str], period: str = "daily", limit: int = 250, adjustment: PriceAdjustment = "none"
) -> dict:
    slots = asyncio.Semaphore(8)
    deadline = asyncio.get_running_loop().time() + _BATCH_SECONDS

    async def read(symbol: str) -> dict:
        try:
            async with asyncio.timeout_at(deadline), slots:
                return await ashare_kline(symbol, period, limit, adjustment)
        except TimeoutError:
            return {
                **_kline_payload(
                    symbol,
                    period,
                    adjustment,
                    effective_kline_adjustment(symbol, adjustment),
                    [],
                    False,
                    False,
                ),
                "error_code": "source_timeout",
            }

    # Reuse the same result for repeated input while preserving order and cardinality.
    unique = list(dict.fromkeys(symbols))
    reads = await asyncio.gather(*(read(symbol) for symbol in unique))
    by_symbol = dict(zip(unique, reads, strict=True))
    items = [by_symbol[symbol] for symbol in symbols]
    unavailable = [row["symbol"] for row in reads if row["status"] == "unavailable"]
    return {
        "status": "available"
        if not unavailable
        else "partial"
        if len(unavailable) < len(unique)
        else "unavailable",
        "items": items,
        "symbol_count": len(items),
        "cache_hit_count": sum(row["cache_hit"] for row in items),
        "unavailable_symbols": unavailable,
        "stale": any(row["provenance"]["stale"] for row in reads),
    }


def fit_batch_for_conversation(batch: dict, byte_limit: int) -> dict:
    """Keep every symbol and use each series' most recent bars when necessary."""
    if len(json.dumps(batch, ensure_ascii=False).encode()) <= byte_limit:
        return batch
    items = batch["items"]
    cap = max((len(row["bars"]) for row in items), default=0)
    bounded = batch
    while cap > 1:
        cap //= 2
        bounded = {
            **batch,
            "truncated": True,
            "notice": "对话保留每个标的最新 K 线。需要更多样本时可分批查询。",
            "items": [
                {**row, "bars": row["bars"][-cap:], "bars_available": len(row["bars"])} for row in items
            ],
        }
        if len(json.dumps(bounded, ensure_ascii=False).encode()) <= byte_limit:
            break
    return bounded
