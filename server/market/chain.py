"""ProviderChain — try providers in order, fall back to stale cache.

On a successful provider call the result is written to :class:`MarketCache`
under a stable key. On a provider failure, the chain moves to the next
provider. If every provider fails, the chain returns the most recent
cached value (even if expired) and flags ``stale=True``. If no cache
exists either, raises :class:`NoProviderAvailable`.
"""

import asyncio
import json
import logging
import math
import sqlite3
import time
from datetime import datetime
from datetime import time as clock_time
from typing import Any, Literal
from weakref import WeakValueDictionary

from ..work_adapters import async_work
from ..work_lifecycle import WorkHandle, get_manager
from .cache import MarketCache, provider_cache_key
from .clock import MARKET_TZ
from .models import Fundamentals, KLine, KLineProvenance, PriceAdjustment, Quote, SearchHit
from .provider import (
    MarketDataProvider,
    NoProviderAvailable,
    ProviderError,
    ProviderNotFound,
    ProviderUnavailable,
)
from .resample import resample_kline
from .series_store import (
    SeriesStore,
    bar_date,
    effective_kline_adjustment,
    latest_settled_weekday,
    market_now,
)
from .tick_sanity import inspect_quote_sanity

log = logging.getLogger("stock-app")
_DAILY_SESSION_START = clock_time(9, 30)
_DAILY_SESSION_SETTLED = clock_time(15, 35)
_ADJUSTMENT_DRIFT = 0.0005
_QUOTE_BATCH_FALLBACK_TIMEOUT = 2.5


def _check_kline(bars: list[KLine], adjustment: PriceAdjustment, require_amount) -> list[KLine]:
    if any(bar.adjustment != adjustment for bar in bars):
        raise ProviderUnavailable("K-line adjustment does not match request")
    if require_amount and bars:
        required = bars if require_amount == "all" else [max(bars, key=lambda bar: bar.timestamp)]
        if any(bar.turnover is None or not math.isfinite(bar.turnover) for bar in required):
            raise ProviderUnavailable("required K-line traded amount is unavailable")
    return bars


def _adjustment_changed(previous: KLine, overlap: KLine | None) -> bool:
    if overlap is None or not previous.close:
        return True
    return round(abs(overlap.close / previous.close - 1), 12) > _ADJUSTMENT_DRIFT


class ProviderChain:
    """Wraps an ordered list of providers with cache-backed failover."""

    def __init__(
        self,
        providers: list[MarketDataProvider],
        cache: MarketCache,
        ttls: dict[str, int] | None = None,
    ):
        self.providers = providers
        self.cache = cache
        self.ttls = ttls or {}  # {"quote": 60, "kline": 300, "fundamentals": 86400}
        # In-flight request coalescing: concurrent callers for the same
        # coalescing_key share a single upstream task instead of all
        # hitting the provider. Without this, N concurrent users for
        # ticker 600519 would all burn provider quota in parallel.
        self._inflight: dict[str, WorkHandle] = {}
        self._series_locks: WeakValueDictionary[tuple, asyncio.Lock] = WeakValueDictionary()

    _cache_key = staticmethod(provider_cache_key)

    async def _coalesce(self, key: str, runner):
        """Run ``runner()``; if another caller is already running for ``key``,
        await its result instead of starting a duplicate call."""
        handle = self._inflight.get(key)
        if handle is None or handle.done():

            async def execute(_lease):
                try:
                    return await runner(), None
                except Exception as exc:
                    # A completed business failure can be retried after actual
                    # resources finish. Cancellation/unknown BaseException still
                    # fails the owned task and keeps it blocked for reconciliation.
                    return None, exc

            handle = get_manager().start("market", execute)
            self._inflight[key] = handle

            def completed(done):
                if self._inflight.get(key) is done:
                    self._inflight.pop(key, None)

            handle.add_done_callback(completed)
        value, error = await handle.wait_result()
        if error is not None:
            raise error
        return value

    async def _with_failover(
        self,
        method: str,
        cache_parts: tuple,
        invoke,  # async callable: (provider) -> result
        ttl_attr: str,
    ) -> tuple[Any, bool]:
        """Run ``invoke(p)`` over each provider; cache success; fall back to stale.

        ``invoke`` is called as ``await invoke(provider)``.
        """
        last_err: Exception | None = None
        suspect = None

        for p in self.providers:
            try:
                result = await invoke(p)
            except Exception as e:
                # Failover must survive ANY provider failure — a buggy or
                # network-blocked provider raising ValidationError /
                # ProviderNotFound / timeout must not abort the chain and
                # starve the remaining (healthy) providers.
                log.warning(f"market provider {p.name} failed: {type(e).__name__}: {e}")
                last_err = e
                continue
            key = self._cache_key(method, p.name, *cache_parts)
            ttl = self.ttls.get(ttl_attr, 60)
            if method == "quote" and isinstance(result, Quote):
                quote = result.model_copy(update={"stale": False, "source": p.name})
                if (quarantined := self._quarantine_quote(quote, key)) is not None:
                    suspect = suspect or quarantined
                    continue
                self.cache.set(key, quote.model_dump(), ttl=ttl)
                return quote, False

            if method == "fundamentals" and (
                not isinstance(result, Fundamentals) or result.ticker != cache_parts[0] or result.stale
            ):
                continue
            # Success — cache the JSON-shaped value
            try:
                payload = json.loads(result.model_dump_json())
            except Exception:
                payload = result
            self.cache.set(key, payload, ttl=ttl)
            # Pydantic re-validate so we return the typed model with stale=False
            if isinstance(result, Fundamentals):
                return Fundamentals(**{**payload, "stale": False, "source": p.name}), False
            return result, False

        if method == "quote":
            if (cached := self._cached_quote(cache_parts[0], stale=True)) is not None:
                return cached, True
            if suspect is not None:
                return suspect, False

        # All providers failed — try stale cache (any provider that had a value)
        else:
            for p in self.providers:
                key = self._cache_key(method, p.name, *cache_parts)
                val, _ = self.cache.get_stale(key)
                if val is not None:
                    if method == "fundamentals":
                        try:
                            saved = Fundamentals(**{**val, "stale": True})
                        except (TypeError, ValueError):
                            continue
                        if saved.ticker != cache_parts[0]:
                            continue
                        return saved, True
                    return val, True
        raise NoProviderAvailable(f"all providers failed: {[p.name for p in self.providers]}") from last_err

    def _read_clean_quote(self, key: str, *, stale: bool) -> Quote | None:
        read = self.cache.get_stale if stale else self.cache.get
        try:
            value, _ = read(key)
            if value is not None:
                quote = Quote.model_validate(value)
                if not (quote.suspect_tick or quote.anomaly_flags or inspect_quote_sanity(quote)):
                    return quote.model_copy(update={"stale": stale})
        except (ValueError, TypeError, OverflowError, OSError, sqlite3.Error) as error:
            log.warning("market quote cache read failed for %s: %s", key, error)
        return None

    def _cached_quote(self, ticker: str, *, stale: bool) -> Quote | None:
        for p in self.providers:
            key = self._cache_key("quote", p.name, ticker)
            if (quote := self._read_clean_quote(key, stale=stale)) is not None:
                return quote
        return None

    def _quarantine_quote(self, quote: Quote, key: str) -> Quote | None:
        previous = self._read_clean_quote(key, stale=True)
        flags = list(dict.fromkeys([*quote.anomaly_flags, *inspect_quote_sanity(quote, prev_quote=previous)]))
        if not (flags or quote.suspect_tick):
            return None
        log.warning("market quote quarantined from %s for %s: %s", quote.source, quote.ticker, flags)
        return quote.model_copy(update={"suspect_tick": True, "anomaly_flags": flags})

    @async_work("market")
    async def get_quote(self, ticker: str) -> tuple[Quote, bool]:
        quote = self._cached_quote(ticker, stale=False)
        if quote is not None:
            return quote, False
        # Coalesce concurrent identical requests through one upstream call.
        co_key = f"quote:{ticker}"
        return await self._coalesce(
            co_key,
            lambda: self._with_failover("quote", (ticker,), lambda p: p.get_quote(ticker), "quote"),
        )

    @async_work("market")
    async def get_quotes_batch(self, tickers: list[str]) -> dict[str, dict]:
        symbols = list(dict.fromkeys(tickers))
        results = {}
        for symbol in symbols:
            quote = self._cached_quote(symbol, stale=False)
            if quote is not None:
                results[symbol] = quote.model_dump()

        remaining = [symbol for symbol in symbols if symbol not in results]
        ttl = self.ttls.get("quote", 60)
        batch_attempted = False
        suspects = {}
        for p in self.providers:
            if not remaining:
                break
            fetch_batch = getattr(p, "get_quotes_batch", None)
            if not callable(fetch_batch):
                continue
            batch_attempted = True
            try:
                quotes = await fetch_batch(remaining)
            except Exception as e:
                log.warning("market provider %s batch failed: %s: %s", p.name, type(e).__name__, e)
                continue
            if not isinstance(quotes, dict):
                continue
            for symbol in remaining:
                quote = quotes.get(symbol)
                if not isinstance(quote, Quote):
                    continue
                quote = quote.model_copy(update={"stale": False, "source": p.name})
                key = self._cache_key("quote", p.name, symbol)
                if (quarantined := self._quarantine_quote(quote, key)) is not None:
                    suspects.setdefault(symbol, quarantined)
                    continue
                payload = quote.model_dump()
                try:
                    self.cache.set(key, payload, ttl=ttl)
                except (ValueError, TypeError, sqlite3.Error) as e:
                    log.warning("market quote cache write failed for %s: %s", symbol, e)
                results[symbol] = payload
            remaining = [symbol for symbol in remaining if symbol not in results]

        async def _one(symbol: str) -> tuple[str, dict]:
            try:
                if batch_attempted:
                    quote, _ = await asyncio.wait_for(
                        self.get_quote(symbol), timeout=_QUOTE_BATCH_FALLBACK_TIMEOUT
                    )
                else:
                    quote, _ = await self.get_quote(symbol)
                return symbol, quote.model_dump()
            except Exception:
                quote = self._cached_quote(symbol, stale=True) or suspects.get(symbol)
                return symbol, quote.model_dump() if quote is not None else {"error": "unavailable"}

        results.update(await asyncio.gather(*(_one(symbol) for symbol in remaining)))
        return {symbol: results[symbol] for symbol in symbols}

    async def get_kline(
        self,
        ticker: str,
        period: str = "1d",
        limit: int = 120,
        *,
        adjustment: PriceAdjustment = "none",
        require_amount: bool | Literal["all"] = False,
    ) -> tuple[list[KLine], bool]:
        bars, stale, _ = await self.get_kline_with_cache(
            ticker, period, limit, adjustment=adjustment, require_amount=require_amount
        )
        return bars, stale

    @async_work("market")
    async def get_kline_with_cache(
        self,
        ticker: str,
        period: str = "1d",
        limit: int = 120,
        *,
        adjustment: PriceAdjustment = "none",
        require_amount: bool | Literal["all"] = False,
    ) -> tuple[list[KLine], bool, bool]:
        """Return bars, stale flag and whether the result required no upstream fetch."""
        if adjustment not in {"none", "qfq", "hfq"}:
            raise ValueError("unsupported price adjustment")
        adjustment = effective_kline_adjustment(ticker, adjustment)
        if period not in {"1d", "daily"}:
            return await self._get_kline_provider(ticker, period, limit, adjustment, require_amount)

        store = SeriesStore()
        key = (ticker.strip().lower(), "1d", adjustment)
        lock_key = (asyncio.get_running_loop(), store.path, *key)
        lock = self._series_locks.setdefault(lock_key, asyncio.Lock())
        async with lock:
            return await self._get_daily_series(store, key, ticker, limit, require_amount)

    async def _get_daily_series(self, store, key, ticker, limit, require_amount):
        adjustment = key[2]
        try:
            cached, revision = store.read_bars(key, limit)
        except (OSError, sqlite3.Error, ValueError):
            log.debug("daily K-line cache read failed", exc_info=True)
            return await self._get_kline_provider(ticker, "1d", limit, adjustment, require_amount)

        provider_names = {provider.name for provider in self.providers}
        if any(bar.provenance is None or bar.provenance.adapter not in provider_names for bar in cached):
            cached = []
        now = market_now()
        settled = latest_settled_weekday(now)
        market_open = now.weekday() < 5 and _DAILY_SESSION_START <= now.time() < _DAILY_SESSION_SETTLED
        try:
            usable = _check_kline(cached, adjustment, require_amount)
        except ProviderUnavailable:
            usable = []
        latest = bar_date(cached[-1]) if cached else None
        if len(usable) >= limit and latest >= settled and not market_open:
            return usable, False, True

        # Limit the incremental read to elapsed calendar days plus a prior bar
        # for factor validation. With a gap beyond the window, fetch it in full.
        tail_limit = limit
        if len(usable) >= limit:
            tail_limit = min(max(2, limit), max(2, (now.date() - latest).days + 1))
        try:
            bars, stale, hit = await self._get_kline_provider(
                ticker, "1d", tail_limit, adjustment, require_amount, settled_today=settled == now.date()
            )
        except NoProviderAvailable:
            if usable:
                return usable, True, False
            raise
        by_day = {bar_date(bar): bar for bar in bars if bar_date(bar) <= now.date()}
        if stale:
            return (usable or bars), True, False

        # Matching the latest persisted date verifies that both sides of the
        # splice use the same adjustment factors. A reset discards older rows
        # outside this window too, so a later larger request cannot join them.
        replace = (
            adjustment != "none" and bool(cached) and _adjustment_changed(cached[-1], by_day.get(latest))
        )
        if replace and (tail_limit < limit or hit):
            try:
                full, stale, _ = await self._get_kline_provider(
                    ticker, "1d", limit, adjustment, require_amount, force_refresh=True
                )
            except NoProviderAvailable:
                if usable:
                    return usable, True, False
                raise
            if stale:
                return (usable or full), True, False
            full_by_day = {bar_date(bar): bar for bar in full if bar_date(bar) <= now.date()}
            if not full_by_day or (by_day and max(full_by_day) < max(by_day)):
                return (usable or full), True, False
            by_day, hit = full_by_day, False

        merged = {} if replace else {bar_date(bar): bar for bar in usable}
        merged.update(by_day)
        result = [merged[day] for day in sorted(merged)[-limit:]]
        if not result:
            raise NoProviderAvailable("no dated daily K-line observations")
        if not hit:
            finalized = {
                day: bar
                for day, bar in by_day.items()
                if (day < now.date() or day == settled)
                and all(
                    math.isfinite(value) for value in (bar.open, bar.high, bar.low, bar.close, bar.volume)
                )
            }
            if finalized:
                try:
                    store.write_bars(key, finalized, revision, replace=replace)
                except (OSError, sqlite3.Error, ValueError):
                    log.debug("daily K-line cache write failed", exc_info=True)
        return _check_kline(result, adjustment, require_amount), False, hit

    async def _get_kline_provider(
        self, ticker, period, limit, adjustment, require_amount, *, settled_today=False, force_refresh=False
    ):

        def checked(rows):
            return _check_kline([KLine(**row) for row in rows], adjustment, require_amount)

        # Note: KLine is a list; cache the list of dicts, return as KLine list.
        async def _invoke(p):
            kls = await p.get_kline(ticker, period=period, limit=limit, adjustment=adjustment)
            # Only a completed provider call establishes acquisition time. Cache
            # reads below never stamp now or infer origin from a cache/provider key.
            completed_at = int(time.time())
            normalized = checked([k.model_dump() for k in kls])
            for bar in normalized:
                if bar.provenance is None:
                    bar.provenance = KLineProvenance(adapter=p.name, retrieved_at=completed_at)
            return checked([bar.model_dump() for bar in resample_kline(normalized, period, limit)])

        # Custom path — bypass _with_failover's list handling
        last_err = None

        # Check cache first
        if not force_refresh:
            for p in self.providers:
                key = self._cache_key("kline-v3", p.name, ticker, period, str(limit), adjustment)
                val, _ = self.cache.get(key)
                if val is not None:
                    try:
                        cached = checked(val)
                        if cached:
                            if settled_today:
                                today = market_now().date()
                                cutoff = datetime.combine(
                                    today, _DAILY_SESSION_SETTLED, MARKET_TZ
                                ).timestamp()
                                latest = cached[-1]
                                retrieved = latest.provenance.retrieved_at if latest.provenance else None
                                if bar_date(latest) == today and (retrieved is None or retrieved < cutoff):
                                    continue
                            return cached, False, True
                    except (ValueError, ProviderUnavailable):
                        pass

        # Coalesce concurrent identical requests
        co_key = (
            f"kline-v3:{ticker}:{period}:{limit}:{adjustment}:amount={require_amount}:refresh={force_refresh}"
        )

        async def _runner():
            nonlocal last_err
            for p in self.providers:
                try:
                    kls = await _invoke(p)
                except Exception as e:
                    last_err = e
                    log.warning(f"market provider {p.name} kline failed: {type(e).__name__}: {e}")
                    continue
                if not kls:
                    # An empty list is NOT a success — it means this provider
                    # has no bars for the ticker. Fall through to the next
                    # provider instead of caching/returning an empty chart.
                    last_err = ProviderNotFound(f"{p.name}: no kline for {ticker}")
                    continue
                key = self._cache_key("kline-v3", p.name, ticker, period, str(limit), adjustment)
                self.cache.set(key, [k.model_dump() for k in kls], ttl=self.ttls.get("kline", 300))
                return kls, False, False
            # All providers failed — fall back to stale
            for p in self.providers:
                key = self._cache_key("kline-v3", p.name, ticker, period, str(limit), adjustment)
                val, _ = self.cache.get_stale(key)
                if val is not None:
                    try:
                        cached = checked(val)
                        if cached:
                            return cached, True, False
                    except (ValueError, ProviderUnavailable):
                        pass
            raise NoProviderAvailable(
                f"all providers failed: {[p.name for p in self.providers]}"
            ) from last_err

        return await self._coalesce(co_key, _runner)

    @async_work("market")
    async def get_fundamentals(self, ticker: str) -> tuple[Fundamentals, bool]:
        co_key = f"fundamentals:{ticker}"
        return await self._coalesce(
            co_key,
            lambda: self._with_failover(
                "fundamentals",
                (ticker,),
                lambda p: p.get_fundamentals(ticker),
                "fundamentals",
            ),
        )

    @async_work("market")
    async def get_fundamentals_batch(self, tickers: list[str]) -> dict[str, tuple[Fundamentals, bool]]:
        symbols = list(dict.fromkeys(tickers))
        results = {}
        for symbol in symbols:
            for p in self.providers:
                key = self._cache_key("fundamentals", p.name, symbol)
                try:
                    cached, _ = self.cache.get(key)
                    if cached is not None:
                        saved = Fundamentals.model_validate(cached)
                        if saved.ticker != symbol or saved.stale:
                            continue
                        results[symbol] = saved, False
                        break
                except (ValueError, TypeError, sqlite3.Error):
                    continue

        remaining = [symbol for symbol in symbols if symbol not in results]
        ttl = self.ttls.get("fundamentals", 3600)
        for p in self.providers:
            if not remaining:
                break
            fetch_batch = getattr(p, "get_fundamentals_batch", None)
            if not callable(fetch_batch):
                continue
            try:
                fundamentals = await fetch_batch(remaining)
            except Exception as e:
                log.warning("market provider %s batch failed: %s: %s", p.name, type(e).__name__, e)
                continue
            if not isinstance(fundamentals, dict):
                continue
            for symbol in remaining:
                fund = fundamentals.get(symbol)
                if not isinstance(fund, Fundamentals) or fund.ticker != symbol or fund.stale:
                    continue
                fund = fund.model_copy(update={"stale": False, "source": p.name})
                key = self._cache_key("fundamentals", p.name, symbol)
                try:
                    self.cache.set(key, fund.model_dump(), ttl=ttl)
                except (ValueError, TypeError, sqlite3.Error) as e:
                    log.warning("market fundamentals cache write failed for %s: %s", symbol, e)
                results[symbol] = fund, False
            remaining = [symbol for symbol in remaining if symbol not in results]

        async def read(symbol: str):
            try:
                return await self.get_fundamentals(symbol)
            except ProviderError:
                return None

        fallbacks = await asyncio.gather(*(read(symbol) for symbol in remaining))
        results.update((symbol, value) for symbol, value in zip(remaining, fallbacks, strict=True) if value)
        return {symbol: results[symbol] for symbol in symbols if symbol in results}

    @async_work("market")
    async def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        """Search is best-effort across all providers; returns first non-empty list."""
        for p in self.providers:
            try:
                hits = await p.search(query, limit=limit)
                if hits:
                    return hits
            except ProviderUnavailable as e:
                log.warning(f"search provider {p.name} failed: {e}")
                continue
        return []

    @async_work("market")
    async def health(self) -> dict[str, bool]:
        return {p.name: await p.health() for p in self.providers}
