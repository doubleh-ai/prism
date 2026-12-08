"""Real request lifetime and bound-manager admission regression tests."""

import asyncio
import threading
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from server.work_adapters import WorkAdmissionMiddleware, produces_work
from server.work_lifecycle import KINDS, LifecycleError, Manager, bind_manager, get_manager


def application_manager():
    manager = Manager()
    for kind in KINDS:
        manager.declare(kind, enabled=True)
    app = SimpleNamespace(state=SimpleNamespace())
    bind_manager(app, manager)
    return app, manager


def scope(app, path, method="GET"):
    return {"type": "http", "method": method, "path": path, "app": app}


async def receive():
    return {"type": "http.request", "body": b"", "more_body": False}


@pytest.mark.parametrize(
    "method,path,expected",
    [
        ("GET", "/api/indicators/universe/summary", True),
        ("GET", "/api/quote/600519", True),
        ("GET", "/api/market/thermometer", True),
        ("GET", "/api/market/etf-flows", True),
        ("GET", "/api/valuation-percentiles", True),
        ("GET", "/api/valuation-percentiles/600519", True),
        ("GET", "/api/admin/diagnostics", False),
        ("GET", "/api/conversations", False),
        ("POST", "/api/chat/stream", True),
        ("POST", "/api/chat/cancel", False),
        ("POST", "/api/agent/chat/stream", True),
        ("POST", "/api/agent/chat/cancel", False),
        ("GET", "/api/agent/runs/example/stream", False),
        ("POST", "/api/chat/respond", False),
        ("POST", "/api/internal/capabilities/call", False),
    ],
)
def test_finite_work_routes(method, path, expected):
    assert produces_work(method, path) is expected


def assert_maintenance_hold(response):
    assert response.status_code == 503
    assert response.json() == {
        "error": "maintenance_hold",
        "detail": "服务维护中，请稍后重试；已有任务仍保留",
    }
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Retry-After"] == "60"


async def test_draining_market_requests_are_held_without_diagnostics(client, auth_cookies, monkeypatch):
    from server import etf_flows, market_breadth
    from server.database import get_db
    from server.main import app
    from server.market import valuation_percentiles

    async def unexpected_reader(*args, **kwargs):
        pytest.fail("Market data reader called during drain")

    monkeypatch.setattr(etf_flows, "fetch_etf_share_flows", unexpected_reader)
    monkeypatch.setattr(market_breadth, "fetch_breadth_summary", unexpected_reader)
    monkeypatch.setattr(valuation_percentiles, "fetch_equity_valuation_percentiles", unexpected_reader)
    _, manager = application_manager()
    monkeypatch.setattr(app.state, "work_manager", manager, raising=False)
    manager.begin_drain(manager.ticket())
    client.cookies.update(auth_cookies)
    try:
        for path in (
            "/api/market/thermometer",
            "/api/market/etf-flows",
            "/api/valuation-percentiles?symbols=600519",
            "/api/valuation-percentiles/600519",
        ):
            assert_maintenance_hold(await client.get(path))
        with get_db() as db:
            assert db.execute("SELECT COUNT(*) FROM diagnostic_events").fetchone()[0] == 0
    finally:
        manager.close_development()


async def test_activity_returns_maintenance_hold_for_uncaught_lifecycle_error():
    from server.activity import ActivityMiddleware
    from server.database import get_db

    app = FastAPI()
    app.add_middleware(ActivityMiddleware)
    app.add_middleware(WorkAdmissionMiddleware)
    _, manager = application_manager()
    bind_manager(app, manager)

    @app.get("/api/history")
    async def history():
        with get_manager().admit("market"):
            return {"ok": True}

    manager.begin_drain(manager.ticket())
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            assert_maintenance_hold(await client.get("/api/history"))
        with get_db() as db:
            assert db.execute("SELECT COUNT(*) FROM diagnostic_events").fetchone()[0] == 0
    finally:
        manager.close_development()


async def test_market_routes_translate_lifecycle_rejection(client, auth_cookies, monkeypatch):
    from server import etf_flows, market_breadth
    from server.database import get_db

    async def rejected_reader(*args, **kwargs):
        raise LifecycleError("work_lifecycle_admission_closed")

    monkeypatch.setattr(etf_flows, "fetch_etf_share_flows", rejected_reader)
    monkeypatch.setattr(market_breadth, "fetch_breadth_summary", rejected_reader)
    client.cookies.update(auth_cookies)
    for path in ("/api/market/thermometer", "/api/market/etf-flows"):
        response = await client.get(path)
        assert response.status_code == 503
        assert response.json() == {"detail": "服务维护中，请稍后重试；已有任务仍保留"}
    with get_db() as db:
        assert (
            db.execute("SELECT 1 FROM diagnostic_events WHERE kind = 'server_exception'").fetchone() is None
        )


@pytest.mark.asyncio
async def test_fence_rejects_new_work_but_keeps_bound_history():
    app, manager = application_manager()
    manager.begin_drain(manager.ticket())
    sent, called = [], []

    async def inner(_scope, _receive, send):
        called.append(True)
        assert get_manager() is manager
        with pytest.raises(LifecycleError, match="admission_closed"):
            get_manager().admit("market")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"history"})

    async def send(message):
        sent.append(message)

    middleware = WorkAdmissionMiddleware(inner)
    await middleware(scope(app, "/api/quote/600519"), receive, send)
    assert not called and sent[0]["status"] == 503
    sent.clear()
    await middleware(scope(app, "/api/conversations"), receive, send)
    assert called and sent[0]["status"] == 200
    manager.close_development()


@pytest.mark.asyncio
async def test_stream_response_owns_request_until_last_body():
    app, manager = application_manager()
    entered, finish = asyncio.Event(), asyncio.Event()

    async def inner(_scope, _receive, send):
        assert get_manager() is manager
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"partial", "more_body": True})
        entered.set()
        await finish.wait()
        await send({"type": "http.response.body", "body": b"saved", "more_body": False})

    async def send(_message):
        pass

    task = asyncio.create_task(
        WorkAdmissionMiddleware(inner)(scope(app, "/api/chat/stream", "POST"), receive, send)
    )
    await entered.wait()
    manager.begin_drain(manager.ticket())
    assert sum(manager.observe()["leases"].values()) == 1
    finish.set()
    await task
    assert sum(manager.observe()["leases"].values()) == 0
    manager.close_development()


@pytest.mark.asyncio
async def test_disconnected_request_retains_actual_worker_thread():
    app, manager = application_manager()
    entered, finish = threading.Event(), threading.Event()

    def blocked():
        entered.set()
        assert finish.wait(5)
        return "saved"

    async def inner(_scope, _receive, _send):
        await get_manager().run_blocking("market", blocked)

    async def send(_message):
        pass

    task = asyncio.create_task(WorkAdmissionMiddleware(inner)(scope(app, "/api/quote/600519"), receive, send))
    try:
        for _ in range(200):
            if entered.is_set():
                break
            await asyncio.sleep(0.005)
        assert entered.is_set()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        manager.begin_drain(manager.ticket())
        assert manager.observe()["pending_cf"] == 1
        with pytest.raises(LifecycleError):
            manager.close_development()
    finally:
        finish.set()
        for _ in range(200):
            if sum(manager.observe()["leases"].values()) == 0:
                break
            await asyncio.sleep(0.005)
    assert sum(manager.observe()["leases"].values()) == 0
    manager.close_development()


@pytest.mark.asyncio
async def test_application_lifespan_binds_one_manager_and_closes_before_replacing(monkeypatch):
    from server.main import lifespan

    monkeypatch.delenv("PRISM_WORK_CONTROL", raising=False)
    application = SimpleNamespace(state=SimpleNamespace())
    async with lifespan(application):
        first = get_manager({"app": application})
        assert first is application.state.work_runtime.manager
        assert first.observe()["producer_unknown"] == 0
        assert application.state.work_runtime.identity is None
        with pytest.raises(LifecycleError, match="work_kind_rejected"):
            first.admit("retired")
    assert first.observe()["state"] == "closed"
    async with lifespan(application):
        second = get_manager({"app": application})
        assert second is not first
    assert second.observe()["state"] == "closed"


async def test_application_shutdown_cancels_idle_diagnostic_delivery_before_yielding(monkeypatch):
    from server.agent.diagnostic_delivery import DiagnosticDelivery
    from server.main import lifespan

    monkeypatch.delenv("PRISM_WORK_CONTROL", raising=False)
    calls = []
    monkeypatch.setattr(DiagnosticDelivery, "tick", lambda _: calls.append("diagnostic"))
    application = SimpleNamespace(state=SimpleNamespace())
    async with lifespan(application):
        pass
    assert calls == []
    assert application.state.work_runtime.manager.observe()["state"] == "closed"


@pytest.mark.asyncio
async def test_observed_history_cannot_grant_business_parent_or_hide_pending_response():
    _app, manager = application_manager()
    manager.begin_drain(manager.ticket())
    generation = manager.observe()["generation"]
    observation = manager.track_request()
    assert manager.observe()["pending_requests"] == 1
    assert manager.observe()["generation"] > generation
    with pytest.raises(LifecycleError, match="foreign_or_finished_parent"):
        manager.admit("market", parent=observation)
    with pytest.raises(TypeError):
        with observation:
            pass
    with pytest.raises(LifecycleError, match="admission_closed"):
        manager.admit("market")
    assert await manager.wait_drained(0.01) is False
    with pytest.raises(LifecycleError):
        manager.close_development()
    observation.release()
    observation.release()
    assert manager.observe()["pending_requests"] == 0
    assert await manager.wait_drained(0.01) is True
    manager.close_development()


@pytest.mark.asyncio
async def test_outer_response_observation_covers_activity_write_and_blocks_readiness_after_close():
    app, manager = application_manager()
    response_finished, release_activity = asyncio.Event(), asyncio.Event()
    written, sent = [], []

    async def activity_app(_scope, _receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"history"})
        response_finished.set()
        await release_activity.wait()
        written.append("usage persisted")

    async def send(message):
        sent.append(message)

    middleware = WorkAdmissionMiddleware(activity_app)
    request = asyncio.create_task(middleware(scope(app, "/api/convs"), receive, send))
    await response_finished.wait()
    manager.begin_drain(manager.ticket())
    assert manager.observe()["pending_requests"] == 1 and not written
    assert await manager.wait_drained(0.01) is False
    release_activity.set()
    await request
    assert written and manager.observe()["pending_requests"] == 0
    manager.close_development()
    sent.clear()
    await middleware(scope(app, "/health/ready"), receive, send)
    assert sent[0]["status"] == 503 and len(written) == 1


def test_main_installs_admission_outside_activity():
    from server.activity import ActivityMiddleware
    from server.main import app

    classes = [item.cls for item in app.user_middleware]
    assert classes.index(WorkAdmissionMiddleware) < classes.index(ActivityMiddleware)
