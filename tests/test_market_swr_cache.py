import asyncio
from types import SimpleNamespace

import pytest

from server.market import swr_cache
from server.work_lifecycle import Manager, bind_context, current_lease


@pytest.fixture
def cache_clock(monkeypatch):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(swr_cache, "time", SimpleNamespace(monotonic=lambda: clock.now))
    return clock


async def test_stale_hit_returns_copies_and_starts_one_refresh(cache_clock):
    cache = swr_cache.AsyncSWRCache()
    started = asyncio.Event()
    resume = asyncio.Event()
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        if calls > 1:
            started.set()
            await resume.wait()
        return {"items": [{"revision": calls}]}

    async def read():
        return await cache.get_or_fetch("test", fresh_ttl=5, swr_ttl=20, loader=load)

    first = await read()
    first["items"].clear()
    cache_clock.now = 6
    results = await asyncio.gather(*(read() for _ in range(8)))
    assert all(
        result == {"items": [{"revision": 1}], "cached": True, "cache_hit": True} for result in results
    )
    await started.wait()
    assert calls == 2

    cache_clock.now = 21
    expired_read = asyncio.create_task(read())
    await asyncio.sleep(0)
    assert not expired_read.done()
    resume.set()
    assert await expired_read == {"items": [{"revision": 2}]}
    assert (await read())["cache_hit"] is True
    assert calls == 2


async def test_miss_keeps_shared_loader_until_last_waiter_cancels():
    cache = swr_cache.AsyncSWRCache()
    manager = Manager()
    started = asyncio.Event()
    stopped = asyncio.Event()
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        started.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    async def read():
        return await cache.get_or_fetch("test", fresh_ttl=5, swr_ttl=20, loader=load)

    with bind_context(manager):
        first, second = asyncio.create_task(read()), asyncio.create_task(read())
        await started.wait()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert calls == 1 and not stopped.is_set()
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        await stopped.wait()
    assert manager.observe()["leases"]["market"] == 0
    manager.begin_drain(manager.ticket())
    manager.close_development()


async def test_clear_cancels_queued_refresh_before_it_calls_loader(cache_clock):
    cache = swr_cache.AsyncSWRCache()
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        return {"revision": calls}

    async def read():
        return await cache.get_or_fetch("test", fresh_ttl=5, swr_ttl=20, loader=load)

    assert await read() == {"revision": 1}
    cache_clock.now = 6
    assert (await read())["cache_hit"] is True
    cache.clear()
    assert await read() == {"revision": 2}


@pytest.mark.parametrize(
    "failure",
    [
        {"status": "unavailable"},
        {"status": "error"},
        {"status": "spot_history_unavailable"},
        {"status": "partial", "items": [], "unavailable_symbols": ["510300"]},
    ],
)
async def test_failure_remains_uncached_and_recovers_on_next_call(failure):
    cache = swr_cache.AsyncSWRCache()
    healthy = {"status": "available", "items": []}
    values = iter((failure, healthy))

    async def load():
        return next(values)

    assert await cache.get_or_fetch("test", fresh_ttl=5, swr_ttl=20, loader=load) == failure
    assert await cache.get_or_fetch("test", fresh_ttl=5, swr_ttl=20, loader=load) == healthy
    assert (await cache.get_or_fetch("test", fresh_ttl=5, swr_ttl=20, loader=load))["cache_hit"] is True


async def test_detached_refresh_is_independently_owned_and_skipped_during_drain(cache_clock):
    cache = swr_cache.AsyncSWRCache()
    manager = Manager()
    started = asyncio.Event()
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        if calls > 1:
            assert current_lease().parent is None
            started.set()
            await asyncio.Future()
        return {"items": []}

    async def read():
        return await cache.get_or_fetch("test", fresh_ttl=5, swr_ttl=20, loader=load)

    with bind_context(manager):
        with manager.admit("request"):
            await read()
            cache_clock.now = 6
            assert (await read())["cache_hit"] is True
        await started.wait()
        assert manager.observe()["leases"]["market"] == 1
        manager.begin_drain(manager.ticket())
        await swr_cache.cancel_all_swr_refreshes(manager)
        assert (await read())["cache_hit"] is True
        await asyncio.sleep(0)
        assert calls == 2 and manager.observe()["leases"]["market"] == 0
    manager.close_development()
