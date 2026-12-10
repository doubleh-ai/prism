"""Bounded result caches with cancellation-safe, per-loop refresh coalescing."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from contextvars import Context
from copy import deepcopy
from dataclasses import dataclass
from threading import RLock
from weakref import WeakSet

from ..work_lifecycle import LifecycleError, bind_context, get_manager

_CACHES = WeakSet()
_REGISTRY_LOCK = RLock()
_FAILURE_STATUSES = frozenset({"unavailable", "error", "spot_history_unavailable"})


def _usable(value):
    if isinstance(value, (dict, list, tuple)) and not value:
        return False
    if isinstance(value, dict):
        status = value.get("status")
        if isinstance(status, str) and status in _FAILURE_STATUSES:
            return False
        if value.get("unavailable_symbols") and not value.get("items"):
            return False
    return value is not None


@dataclass
class _Flight:
    task: asyncio.Task
    background: bool
    waiters: int = 0


class AsyncSWRCache:
    def __init__(self, max_entries: int = 256):
        self._max_entries = max_entries
        self._entries = OrderedDict()
        self._inflight = {}
        self._bg_tasks = {}
        self._lock = RLock()
        with _REGISTRY_LOCK:
            _CACHES.add(self)

    def _start(self, key, flight_key, loader, can_cache, failure_ttl, *, background):
        loop, manager, _ = flight_key
        # Refreshes outlive the caller's lease and may only start while accepting work.
        context = Context() if background else None
        try:
            lease = (
                context.run(manager.admit, "market", persist_required=False)
                if context is not None
                else manager.admit("market", persist_required=False)
            )
        except LifecycleError:
            if background:
                return None
            raise

        saved = None

        async def load():
            nonlocal saved
            with bind_context(manager), lease:
                started = time.monotonic()
                value = await loader()
                if _usable(value) and (can_cache is None or can_cache(value)):
                    saved = (started, deepcopy(value), None)
                elif failure_ttl and not background:
                    saved = (time.monotonic(), deepcopy(value), failure_ttl)
                return value

        def completed(task):
            # A task cancelled before its first step never enters the lease context.
            lease.release()
            if not task.cancelled():
                task.exception()
            with self._lock:
                if self._inflight.get(flight_key) is flight:
                    self._inflight.pop(flight_key)
                    if saved is not None:
                        self._entries[key] = saved
                        self._entries.move_to_end(key)
                        if len(self._entries) > self._max_entries:
                            self._entries.popitem(last=False)
                self._bg_tasks.pop(task, None)

        coroutine = load()
        try:
            task = loop.create_task(coroutine, context=context)
        except BaseException:
            coroutine.close()
            lease.release()
            raise
        flight = self._inflight[flight_key] = _Flight(task, background)
        if background:
            self._bg_tasks[task] = manager
        if task.done():
            completed(task)
        else:
            task.add_done_callback(completed)
        return flight

    async def get_or_fetch(
        self,
        key,
        *,
        fresh_ttl: float,
        swr_ttl: float,
        loader,
        allow_background_refresh: bool = True,
        mark_cached: bool = True,
        can_cache=None,
        failure_ttl: float = 0,
    ):
        """Return a copy, refreshing stale results within the SWR age limit.

        A positive failure_ttl briefly caches an unusable foreground result.
        An unusable refresh leaves the last usable value in place.
        """
        with self._lock:
            entry = self._entries.get(key)
            age = time.monotonic() - entry[0] if entry is not None else float("inf")
            limit = entry[2] if entry is not None and entry[2] is not None else max(fresh_ttl, swr_ttl)
            if entry is not None and age <= limit:
                self._entries.move_to_end(key)
                if entry[2] is None and age > fresh_ttl and allow_background_refresh:
                    flight_key = (asyncio.get_running_loop(), get_manager(), key)
                    if flight_key not in self._inflight:
                        self._start(key, flight_key, loader, can_cache, failure_ttl, background=True)
                cached = True
            else:
                cached = False
                flight_key = (asyncio.get_running_loop(), get_manager(), key)
                flight = self._inflight.get(flight_key)
                if flight is None:
                    flight = self._start(key, flight_key, loader, can_cache, failure_ttl, background=False)
                flight.waiters += 1

        if cached:
            out = deepcopy(entry[1])
            if mark_cached and isinstance(out, dict):
                out.update(cached=True, cache_hit=True)
            return out

        try:
            return deepcopy(await asyncio.shield(flight.task))
        finally:
            with self._lock:
                flight.waiters -= 1
                if not flight.waiters and not flight.background and not flight.task.done():
                    if self._inflight.get(flight_key) is flight:
                        self._inflight.pop(flight_key)
                    flight.task.cancel()

    def clear(self):
        with self._lock:
            tasks = [flight.task for flight in self._inflight.values()]
            self._entries.clear()
            self._inflight.clear()
            self._bg_tasks.clear()
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        for task in tasks:
            loop = task.get_loop()
            if loop is current_loop:
                task.cancel()
            elif not task.done() and not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(task.cancel)
                except RuntimeError:
                    if not loop.is_closed():
                        raise


def clear_all_swr_caches():
    with _REGISTRY_LOCK:
        caches = list(_CACHES)
    for cache in caches:
        cache.clear()


async def cancel_all_swr_refreshes(manager):
    """Join detached refreshes owned by this runtime before its manager closes."""
    loop = asyncio.get_running_loop()
    tasks = []
    with _REGISTRY_LOCK:
        caches = list(_CACHES)
    for cache in caches:
        with cache._lock:
            tasks.extend(
                task
                for task, owner in cache._bg_tasks.items()
                if task.get_loop() is loop and owner is manager
            )
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
