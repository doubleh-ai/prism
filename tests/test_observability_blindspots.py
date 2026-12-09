"""Regression coverage for browser, background, and administrative diagnostics."""

import asyncio
import base64
import hashlib
import json
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from starlette.requests import Request

from server import (
    activity,
    background_monitor,
    event_radar,
    internal_tokens,
    model_routes,
    private_agent,
    web_push,
)
from server.database import get_db
from server.diagnostics import build_iteration_digest, record_diagnostic
from server.indicators import scanner
from server.release import APP_VERSION


@pytest.fixture(autouse=True)
def reset_monitor():
    background_monitor.reset_for_tests()
    yield
    background_monitor.reset_for_tests()


def _diagnostics(kind):
    with get_db() as db:
        return db.execute("SELECT * FROM diagnostic_events WHERE kind=? ORDER BY id", [kind]).fetchall()


def test_browser_diagnostics_runtime():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for the browser diagnostics runtime tests")
    script = Path(__file__).with_name("observability_blindspots_runtime.cjs")
    subprocess.run([node, str(script)], cwd=script.parent.parent, check=True, timeout=20)


@pytest.mark.parametrize("query", ["", "?global=GC", "?symbol=AU"])
async def test_futures_page_supplies_account_for_standalone_diagnostics(client, auth_cookies, query):
    response = await client.get(f"/futures{query}", cookies=auth_cookies)
    assert response.status_code == 200
    assert 'id="futures-content" data-account="testuser"' in response.text
    assert 'src="/static/js/app.diagnostics.js?v=241" defer' in response.text
    assert response.headers["Cache-Control"] == "no-store"


def test_background_heartbeat_staleness_failure_and_recovery():
    name = "radar_collector"
    initial = background_monitor.background_loops_health()
    assert set(initial) == {name, "futures_overview", "personal_watchman"}
    assert all(loop["status"] == "not_started" and loop["last_run_at"] is None for loop in initial.values())

    meta = {"sources_ok": ["cls"], "sources_failed": ["fed"]}
    background_monitor.record_loop_success(name, cadence_seconds=90, meta=meta)
    meta["sources_ok"].clear()
    healthy = background_monitor.background_loops_health()[name]
    assert healthy["status"] == "ok"
    assert healthy["last_run_at"] == healthy["last_ok_at"]
    assert healthy["meta"]["sources_ok"] == ["cls"]
    assert background_monitor.background_loops_health(healthy["last_run_at"] + 330)[name]["status"] == "ok"
    assert (
        background_monitor.background_loops_health(healthy["last_run_at"] + 331)[name]["status"] == "degraded"
    )

    for streak, status in enumerate(("degraded", "degraded", "error", "error"), start=1):
        background_monitor.record_loop_failure(name, cadence_seconds=90, error="TimeoutError")
        health = background_monitor.background_loops_health()[name]
        assert health["status"] == status
        assert health["consecutive_failures"] == streak
        assert health["last_ok_at"] == healthy["last_ok_at"]
        assert health["last_error"] == "TimeoutError"
        assert len(_diagnostics("server_background_loop_error")) == int(streak >= 3)

    background_monitor.record_loop_success(name, cadence_seconds=30)
    recovered = background_monitor.background_loops_health()[name]
    assert recovered["status"] == "ok" and recovered["consecutive_failures"] == 0
    assert recovered["last_error"] == ""
    assert background_monitor.background_loops_health(recovered["last_run_at"] + 180)[name]["status"] == "ok"
    assert (
        background_monitor.background_loops_health(recovered["last_run_at"] + 181)[name]["status"]
        == "degraded"
    )


def test_named_streak_is_thread_safe_and_respects_cooldown(monkeypatch):
    clock = SimpleNamespace(now=100)
    monkeypatch.setattr(background_monitor, "time", SimpleNamespace(monotonic=lambda: clock.now))
    events = []
    monkeypatch.setattr(background_monitor, "record_diagnostic", lambda **event: events.append(event))

    def fail(_=None):
        return background_monitor.record_streak_failure(
            "example_source",
            kind="server_radar_source_degraded",
            component="radar.example",
            page="/api/radar/feed",
            message="Source failed {streak} consecutive polls",
        )

    assert fail() is False
    background_monitor.record_streak_success("example_source")
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(fail, range(12))) == 1
    assert events[0]["message"] == "Source failed 3 consecutive polls"
    assert events[0]["severity"] == "warning"
    background_monitor.record_streak_success("example_source")
    assert [fail(), fail(), fail()] == [False, False, False]
    clock.now += 1800
    assert fail() is True
    assert events[1]["message"] == "Source failed 4 consecutive polls"


def test_radar_counts_empty_success_and_streaks_per_source(monkeypatch):
    sources = {
        event_radar._CLS_URL: {},
        event_radar._SINA_URL: None,
        event_radar._EASTMONEY_URL: [],
        event_radar._FED_RSS_URL: None,
        event_radar._CNBC_WORLD_RSS_URL: None,
        event_radar._CNBC_TECH_RSS_URL: b"",
        event_radar._SEC_8K_ATOM_URL: b"",
    }

    def fetch(url, **_):
        result = sources[url]
        if isinstance(result, Exception):
            raise result
        return result

    for name in ("_fetch_json_public", "_fetch_bytes_public"):
        monkeypatch.setattr(event_radar, name, fetch)
    monkeypatch.setattr(event_radar, "fetch_cross_market_tape", lambda **_: [])
    monkeypatch.setattr(event_radar, "_last_poll_meta", {})
    monkeypatch.setattr(event_radar, "_maybe_run_scheduled_briefing", lambda: None)
    assert event_radar.poll_once()["sources_ok"] == ["cls", "eastmoney", "cnbc", "sec8k"]
    sources[event_radar._FED_RSS_URL] = TimeoutError()
    assert event_radar.poll_once()["sources_failed"] == ["sina", "fed"]
    assert not _diagnostics("server_radar_source_degraded")
    sources[event_radar._SINA_URL] = {}
    result = event_radar.poll_once()
    assert result["last_poll_ok"] is True and result["events_ingested"] == 0
    assert result["sources_failed"] == ["fed"]
    (event,) = _diagnostics("server_radar_source_degraded")
    assert event["component"] == "radar.fed"
    assert "failed 3 consecutive polls" in event["message"]
    assert json.loads(event["context_json"])["route"] == "/api/radar/feed"
    sources = dict.fromkeys(sources)
    assert event_radar.poll_once()["last_poll_ok"] is False


@pytest.mark.parametrize(
    ("module", "loop", "target", "name", "cadence"),
    [
        (event_radar, "run_radar_collector_loop", "poll_once", "radar_collector", 61),
        (private_agent, "run_personal_watchman_loop", "evaluate_watchman_once", "personal_watchman", 45),
    ],
)
async def test_collector_and_watchman_record_each_cycle(monkeypatch, module, loop, target, name, cadence):
    sleeps = []
    outcomes = iter([TimeoutError(), {"sources_ok": ["cls"], "sources_failed": ["fed"]}])

    async def run_blocking(_kind, work):
        assert work is getattr(module, target)
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def sleep(seconds):
        sleeps.append(seconds)
        health = background_monitor.background_loops_health()[name]
        if len(sleeps) == 2:
            assert health["status"] == "degraded" and health["last_error"] == "TimeoutError"
        if len(sleeps) == 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(
        module, "asyncio", SimpleNamespace(sleep=sleep, CancelledError=asyncio.CancelledError)
    )
    if module is event_radar:
        monkeypatch.setattr(module, "detect_trading_window", lambda: {"cadence_seconds": cadence})
    manager = SimpleNamespace(admit=lambda *_args, **_kw: nullcontext(), run_blocking=run_blocking)
    with pytest.raises(asyncio.CancelledError):
        await getattr(module, loop)(manager)
    health = background_monitor.background_loops_health()[name]
    assert health["status"] == "ok" and health["cadence_seconds"] == cadence
    assert sleeps[1:] == [cadence, cadence]
    if module is event_radar:
        assert health["meta"] == {"sources_ok": ["cls"], "sources_failed": ["fed"]}


async def test_futures_heartbeat_gates_each_stage_and_keeps_later_stages_running(monkeypatch):
    from server import dragon_tiger
    from server import futures_workspace as workspace

    stages = {
        "overview": (workspace, "_refresh_overview"),
        "lhb_cache": (dragon_tiger, "warm_lhb_caches"),
        "global_quotes": (workspace, "_warm_global_quotes"),
        "jm_sources": (workspace.futures_jm_sources, "capture_for_saved_judgments"),
        "institutional_refresh": (workspace.futures_institutional_refresh, "refresh_due"),
        "judgment_reconcile": (workspace.futures_auto_engine, "reconcile_pending_judgments"),
        "preinterpret": (workspace, "_preinterpret_overview_cards"),
        "warm_priority_cards": (workspace, "_warm_priority_cards"),
    }
    invoked = []
    bad = set(stages)

    def stage_operation(stage):
        async def run(*_args, **_kwargs):
            invoked.append(stage)
            if stage in bad:
                if stage == "lhb_cache":
                    return False
                raise TimeoutError

        return run

    for stage, (module, attr) in stages.items():
        monkeypatch.setattr(module, attr, stage_operation(stage))

    async def run_cycle():
        invoked.clear()
        await workspace._refresh_overview_cycle(None)
        assert invoked == list(stages)
        health = background_monitor.background_loops_health()["futures_overview"]
        assert health["cadence_seconds"] == workspace.OVERVIEW_SECONDS
        return health

    assert (await run_cycle())["consecutive_failures"] == 1
    bad.clear()
    assert (await run_cycle())["status"] == "ok"
    bad.update(stages)
    for _ in range(2):
        assert (await run_cycle())["status"] == "degraded"
        assert not _diagnostics("server_background_loop_error")
    assert (await run_cycle())["status"] == "error"
    events = _diagnostics("server_background_loop_error")
    assert {event["component"] for event in events} == {
        "futures_overview",
        *(f"futures_overview.{stage}" for stage in stages),
    }
    assert all(event["page"] == "/futures" for event in events)


async def test_scanner_terminal_crash_records_diagnostic_but_cancel_does_not(monkeypatch):
    indicator = {"id": "sample", "name": "Sample"}

    async def crash(_):
        raise RuntimeError("synthetic scan outage")

    monkeypatch.setattr(scanner, "_scan_rows", crash)
    monkeypatch.setattr(scanner, "_GATES", {})
    job = scanner.create_job("sample", indicator, {})
    await scanner._run_job(job, indicator, None)
    assert scanner.get_job(job["id"], "sample")["status"] == "failed"
    (event,) = _diagnostics("server_scan_job_failed")
    assert (event["username"], event["severity"], event["component"], event["repair_scope"]) == (
        "sample",
        "error",
        "indicator_scanner",
        "indicators",
    )
    assert event["message"] == "RuntimeError: synthetic scan outage"

    async def cancel(_):
        raise asyncio.CancelledError

    monkeypatch.setattr(scanner, "_scan_rows", cancel)
    cancelled = scanner.create_job("sample", indicator, {})
    with pytest.raises(asyncio.CancelledError):
        await scanner._run_job(cancelled, indicator, None)
    assert scanner.get_job(cancelled["id"], "sample")["status"] == "cancelled"
    assert len(_diagnostics("server_scan_job_failed")) == 1


def test_briefing_streak_requires_two_failed_generations(monkeypatch):
    event_radar.init_event_radar_db()
    morning = datetime(2026, 12, 7, 8, 50, tzinfo=event_radar.SHANGHAI)
    outcomes = iter([False, True, False, False, False])

    def generate(**kwargs):
        assert kwargs == {"slot": "morning", "force": False}
        if not next(outcomes):
            raise RuntimeError("synthetic briefing outage")
        return {}

    monkeypatch.setattr(event_radar, "generate_global_briefing", generate)
    monkeypatch.setattr(event_radar, "dispatch_briefing_to_channels", lambda _: 0)
    for _ in range(3):
        event_radar._maybe_run_scheduled_briefing(morning)
        assert not _diagnostics("server_radar_source_degraded")
    event_radar._maybe_run_scheduled_briefing(morning)
    event_radar._maybe_run_scheduled_briefing(morning)
    (event,) = _diagnostics("server_radar_source_degraded")
    assert event["component"] == "radar.briefing"


def _add_web_push_device(owner, name):
    endpoint = f"https://fcm.googleapis.com/fcm/send/{name}"
    # The public P-256 generator is a valid synthetic subscription key.
    point = bytes.fromhex(
        "04"
        "6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296"
        "4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5"
    )
    p256dh = base64.urlsafe_b64encode(point).decode().rstrip("=")
    auth = base64.urlsafe_b64encode(bytes(16)).decode().rstrip("=")
    endpoint_id = hashlib.sha256(endpoint.encode()).hexdigest()[:24]
    web_push.init_web_push_db()
    with get_db() as db:
        db.execute(
            """
            INSERT INTO web_push_subscriptions
                (username, endpoint, endpoint_id, p256dh, auth, device_label, enabled,
                 min_tier, notify_watchlist, notify_watchman, notify_briefing, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 1, 'T0', 1, 1, 0, 0, 0)
            """,
            [owner, endpoint, endpoint_id, p256dh, auth, name],
        )


def _mock_web_push_gateway(monkeypatch, handler):
    monkeypatch.setattr(
        web_push.public_network,
        "sync_client",
        lambda **kwargs: httpx.Client(transport=httpx.MockTransport(handler), **kwargs),
    )


def test_web_push_streaks_are_per_device_and_redact_failures(monkeypatch, test_user):
    for name in ("fixture-failing", "fixture-working", "fixture-expired"):
        _add_web_push_device(test_user["username"], name)

    def respond(request):
        name = request.url.path.rsplit("/", 1)[-1]
        if name == "fixture-failing":
            raise httpx.ConnectError(str(request.url), request=request)
        return httpx.Response(201 if name == "fixture-working" else 410)

    _mock_web_push_gateway(monkeypatch, respond)
    for index in range(4):
        events = [{"id": str(index), "tier": "T0"}]
        assert event_radar.dispatch_alerts_for_events(events) == 1
        assert event_radar.dispatch_alerts_for_events(events) == 0
        assert len(_diagnostics("server_push_delivery_failed")) == int(index >= 2)

    (event,) = _diagnostics("server_push_delivery_failed")
    assert event["component"] == "push.web_push"
    assert "fcm.googleapis.com" not in event["message"]
    assert "fixture-failing" not in event["message"]
    with get_db() as db:
        assert not db.execute(
            "SELECT 1 FROM web_push_subscriptions WHERE device_label='fixture-expired'"
        ).fetchone()


def test_watchman_only_counts_attempted_pushes_and_resets_after_success(monkeypatch, test_user):
    owner = test_user["username"]
    monkeypatch.setattr(
        private_agent, "fetch_fast_quotes", lambda _: {"600519": {"price": 1465, "change_pct": -2.1}}
    )
    attempted = []
    outcomes = iter([502, 502, 201, 502, 502, 502])

    def respond(request):
        attempted.append(request)
        return httpx.Response(next(outcomes))

    _mock_web_push_gateway(monkeypatch, respond)

    def trigger():
        private_agent.create_watchman_rule(owner, "600519 跌破 1480 提醒我")
        assert private_agent.evaluate_watchman_once(owner) == {"checked": 1, "triggered": 1}

    for _ in range(3):
        trigger()
    assert not attempted and not _diagnostics("server_push_delivery_failed")
    _add_web_push_device(owner, "fixture-watchman")
    for _ in range(5):
        trigger()
        assert not _diagnostics("server_push_delivery_failed")
    trigger()
    (event,) = _diagnostics("server_push_delivery_failed")
    assert event["component"] == "push.web_push"
    assert len(attempted) == 6


def _set_model_route(*, enabled, model_id):
    model_routes.init_model_routes_db()
    stored = {"purpose": "research", "configured": True, "enabled": enabled, "model_id": model_id}
    with get_db() as db:
        db.execute("INSERT OR REPLACE INTO model_routes VALUES ('research', 1, ?)", [json.dumps(stored)])


async def test_admin_health_model_routes_and_four_loop_matrix(client, ops_headers, monkeypatch):
    from server import main

    monkeypatch.setattr(model_routes, "_deployment_routes", None)
    default = model_routes.config.DEFAULT_MODEL
    baseline = model_routes.inspect_routes_health()
    assert baseline == {
        "status": "ok",
        "broken_purposes": [],
        "routes": [
            {
                "purpose": "research",
                "configured": False,
                "enabled": True,
                "model_id": default,
                "model_ready": True,
                "status": "ok",
            }
        ],
    }
    background_monitor.record_loop_success("radar_collector", cadence_seconds=60)
    model = model_routes.config.MODELS[default]
    monkeypatch.setitem(model, "api_key", "")
    _set_model_route(enabled=True, model_id=default)
    assert model_routes.inspect_routes_health(sync_diagnostics=False)["status"] == "degraded"
    assert not _diagnostics("server_model_route_invalid")
    for _ in range(2):
        response = await client.get("/api/admin/health", headers=ops_headers)
        assert response.status_code == 200
        payload = response.json()
        assert payload["ok"] is False
        assert payload["model_routes"] == {
            "status": "degraded",
            "broken_purposes": ["research"],
            "routes": [
                {
                    "purpose": "research",
                    "configured": True,
                    "enabled": True,
                    "model_id": default,
                    "model_ready": False,
                    "status": "misconfigured",
                }
            ],
        }
        assert set(payload["background"]) == {
            "native_diagnostics",
            "radar_collector",
            "futures_overview",
            "personal_watchman",
        }
        assert payload["background"]["radar_collector"]["status"] == "ok"
    (event,) = _diagnostics("server_model_route_invalid")
    assert event["occurrences"] == 1 and event["resolved_at"] is None
    _set_model_route(enabled=False, model_id="retired-model")
    recovered = model_routes.inspect_routes_health()
    assert recovered["status"] == "ok" and recovered["routes"][0]["status"] == "disabled"
    assert _diagnostics("server_model_route_invalid")[0]["resolved_at"] is not None

    _set_model_route(enabled=True, model_id="https://example.test?token=synthetic")
    malformed = model_routes.inspect_routes_health(sync_diagnostics=False)
    assert malformed["status"] == "degraded" and malformed["routes"][0]["model_id"] == ""

    def unavailable():
        raise RuntimeError("synthetic health probe failure")

    monkeypatch.setattr(main, "inspect_routes_health", unavailable)
    response = await client.get("/api/admin/health", headers=ops_headers)
    assert response.status_code == 200 and response.json()["model_routes"] == {"status": "unavailable"}


def test_new_diagnostic_kinds_have_actionable_p1_clusters():
    for kind in (
        "server_background_loop_error",
        "server_radar_source_degraded",
        "server_scan_job_failed",
        "server_push_delivery_failed",
        "server_model_route_invalid",
    ):
        record_diagnostic(kind=kind, message="synthetic failure")
    clusters = {row["cluster_id"]: row for row in build_iteration_digest()["clusters"]}
    assert set(clusters) == {"background.task_failure", "ops.route_misconfigured"}
    assert clusters["background.task_failure"]["occurrences"] == 4
    assert all(
        cluster["priority"] == "P1" and ".py`" in cluster["suggested_action"] for cluster in clusters.values()
    )


@pytest.fixture
def mcp_auth(monkeypatch):
    synthetic_token = "synthetic-mcp-bearer-" + "x" * 24
    monkeypatch.delenv(internal_tokens.DIRECTORY_ENV, raising=False)
    monkeypatch.setenv("PRISM_MCP_READ_TOKEN", synthetic_token)
    return {"Authorization": f"Bearer {synthetic_token}"}


@pytest.fixture
def reset_mcp_telemetry():
    from server import mcp_provider

    mcp_provider.reset_tool_telemetry_for_tests()
    yield
    mcp_provider.reset_tool_telemetry_for_tests()


async def test_admin_mcp_ops_requires_ops_auth_and_reports_categories(
    client, auth_cookies, ops_headers, mcp_auth
):
    path = "/api/admin/mcp-ops"
    assert (await client.get(path)).status_code == 401
    assert (await client.get(path, cookies=auth_cookies)).status_code == 403

    response = await client.get(path, headers=ops_headers)
    assert response.status_code == 200
    payload = response.json()
    assert payload["token_configured"] is True
    assert payload["totals"]["sensor_count"] == len(payload["sensors"]) == 22
    assert {sensor["category"] for sensor in payload["sensors"]} == {
        "equity",
        "futures",
        "cross_market",
        "intel_radar",
        "system",
    }
    assert mcp_auth["Authorization"].removeprefix("Bearer ") not in response.text


@pytest.mark.usefixtures("reset_mcp_telemetry")
async def test_admin_mcp_ops_reflects_tool_calls_and_failed_requests(client, ops_headers, mcp_auth):
    path = "/api/admin/mcp-ops"
    tool = "platform_health_probe"
    initial = (await client.get(path, headers=ops_headers)).json()
    assert initial["status"] == "ok"
    assert initial["totals"]["total_calls_since_boot"] == initial["totals"]["healthy_sensors"] == 0
    assert initial["totals"]["last_call_at"] is None
    assert initial["totals"]["anomalies_24h"]["failed_requests"] == 0

    response = await client.post("/api/internal/mcp/call", headers=mcp_auth, json={"name": tool})
    assert response.status_code == 200 and response.json()["ok"] is True
    response = await client.post(
        "/api/internal/mcp/call", headers=mcp_auth, json={"name": tool, "arguments": {"unexpected": True}}
    )
    assert response.status_code == 200 and response.json()["error"]["code"] == "invalid_arguments"

    response = await client.get(path, headers=ops_headers)
    assert response.status_code == 200
    payload = response.json()
    totals = payload["totals"]
    sensor = next(sensor for sensor in payload["sensors"] if sensor["name"] == tool)
    assert payload["status"] == "degraded"
    assert totals["healthy_sensors"] == totals["total_calls_since_boot"] == sensor["calls"] == 1
    assert sensor["status"] == "healthy"
    assert initial["checked_at"] <= sensor["last_call_at"] <= payload["checked_at"]
    assert totals["last_call_at"] == sensor["last_call_at"]
    assert totals["anomalies_24h"]["failed_requests"] == 1


@pytest.mark.usefixtures("mcp_auth", "reset_mcp_telemetry")
def test_admin_mcp_ops_rate_limit_preserves_rejections_after_recent_calls_expire(monkeypatch):
    from server import mcp_provider

    clock = SimpleNamespace(monotonic=100.0)
    monkeypatch.setattr(
        mcp_provider,
        "time",
        SimpleNamespace(monotonic=lambda: clock.monotonic, time=mcp_provider.time.time),
    )
    limit = mcp_provider._CALLS_PER_MINUTE
    assert limit == 360
    for _ in range(limit):
        assert mcp_provider._admit_call()
    assert not mcp_provider._admit_call()

    full = mcp_provider.get_mcp_ops_summary()
    assert full["status"] == "degraded"
    assert full["rate_limit"] == {
        "window_seconds": 60,
        "limit_per_minute": limit,
        "recent_1m_calls": limit,
        "utilization_pct": 100.0,
        "rate_limited_since_boot": 1,
    }

    clock.monotonic += 61
    expired = mcp_provider.get_mcp_ops_summary()
    assert expired["status"] == "degraded"
    assert expired["rate_limit"] == {
        **full["rate_limit"],
        "recent_1m_calls": 0,
        "utilization_pct": 0.0,
    }

    assert mcp_provider._admit_call()
    mcp_provider.reset_tool_telemetry_for_tests()
    reset = mcp_provider.get_mcp_ops_summary()
    assert reset["status"] == "ok"
    assert reset["rate_limit"] == {**expired["rate_limit"], "rate_limited_since_boot": 0}


def test_admin_mcp_ops_is_skipped_by_activity_classifier():
    request = Request(
        {"type": "http", "method": "GET", "path": "/api/admin/mcp-ops", "headers": [], "query_string": b""}
    )
    assert activity.classify_activity(request) is None


def _mcp_activity():
    with get_db() as db:
        return db.execute("SELECT * FROM activity_events WHERE feature='mcp' ORDER BY id").fetchall()


async def test_mcp_records_authenticated_contract_errors_only(client, mcp_auth):
    prefix = "/api/internal/mcp"
    tool = "platform_health_probe"
    body = {"name": tool, "arguments": {"unexpected": True}}
    assert (await client.post(f"{prefix}/call", json=body)).status_code == 401
    assert (await client.get(f"{prefix}/rpc", headers=mcp_auth)).status_code == 405
    assert not _mcp_activity()

    response = await client.post(f"{prefix}/call?bg=1", headers=mcp_auth, json=body)
    assert response.status_code == 200 and response.json()["ok"] is False
    assert (await client.post(f"{prefix}/call", headers=mcp_auth, json={})).status_code == 422
    assert (await client.post(f"{prefix}/rpc", headers=mcp_auth, content=b"x" * 32769)).status_code == 413
    assert (await client.post(f"{prefix}/rpc", headers=mcp_auth, content=b"bad")).status_code == 400
    rpc_body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": body}
    response = await client.post(f"{prefix}/rpc", headers=mcp_auth, json=rpc_body)
    assert response.status_code == 200 and response.json()["error"]["code"] == -32602
    rows = _mcp_activity()
    assert [(row["action"], row["target_id"]) for row in rows] == [
        ("call", tool),
        ("call", ""),
        ("rpc", ""),
        ("rpc", ""),
        ("rpc", tool),
    ]
    assert all((row["username"], row["status"]) == ("mcp", "failed") for row in rows)
    meta = [json.loads(row["meta_json"]) for row in rows]
    assert [item["error_code"] for item in meta] == [
        "invalid_arguments",
        "invalid_request",
        "-32600",
        "-32700",
        "-32602",
    ]
    assert [item["status_code"] for item in meta] == [200, 422, 413, 400, 200]
    assert all(item["app_version"] == APP_VERSION for item in meta)
    assert not _diagnostics("server_http_5xx")


async def test_mcp_tool_iserror_and_exact_slow_threshold(client, mcp_auth, monkeypatch):
    from server import mcp_provider

    prefix = "/api/internal/mcp"
    tool = "platform_health_probe"
    ticks = iter([0, 2.9995, 10, 13, 20, 20.01, 30, 34])
    monkeypatch.setattr(
        activity, "time", SimpleNamespace(perf_counter=lambda: next(ticks), time=activity.time.time)
    )

    async def read_tool(call):
        return {"ok": True, "tool": call.name, "data": {}}

    monkeypatch.setattr(mcp_provider, "_execute", read_tool)
    for _ in range(2):
        response = await client.post(f"{prefix}/call", headers=mcp_auth, json={"name": tool})
        assert response.json()["ok"] is True
    (slow,) = _mcp_activity()
    assert (slow["status"], slow["duration_ms"], slow["target_type"], slow["target_id"]) == (
        "slow",
        3000,
        "mcp_tool",
        tool,
    )

    async def failed(_call):
        return {"ok": False, "error": {"code": "timeout", "message": "synthetic timeout"}}

    monkeypatch.setattr(mcp_provider, "_execute", failed)
    rpc_body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool}}
    response = await client.post(f"{prefix}/rpc", headers=mcp_auth, json=rpc_body)
    assert response.status_code == 200 and response.json()["result"]["isError"] is True
    assert (await client.get(f"{prefix}/rpc", headers=mcp_auth)).status_code == 405
    _, error = _mcp_activity()
    assert (error["status"], error["target_id"]) == ("failed", tool)
    assert json.loads(error["meta_json"])["error_code"] == "timeout"
