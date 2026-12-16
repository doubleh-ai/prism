"""Ordinary page opens reach admin usage totals without storing page contents."""

import json

import pytest


@pytest.mark.parametrize("feature", ["futures", "lhb", "preferences"])
async def test_page_open_is_recorded_and_visible_in_admin_overview(
    client, auth_cookies, ops_headers, monkeypatch, feature
):
    from server import auth
    from server.database import get_db

    assert "testuser" not in auth.ADMIN_USERS
    response = await client.post(
        "/api/activity",
        cookies=auth_cookies,
        json={
            "feature": feature,
            "action": "open",
            "target_type": "draft",
            "target_id": "SYNTHETIC_PRIVATE_DRAFT",
            "target_label": "SYNTHETIC_PRIVATE_CONTENT",
        },
    )
    assert response.status_code == 200
    with get_db() as db:
        row = db.execute(
            "SELECT feature,action,target_type,target_id,target_label,meta_json FROM activity_events "
            "WHERE feature=? AND action='open' ORDER BY id DESC LIMIT 1",
            [feature],
        ).fetchone()
    assert row is not None and row["feature"] == feature
    assert row["target_type"] == row["target_id"] == row["target_label"] == ""
    assert json.loads(row["meta_json"]) == {"source": "ui"}

    assert (
        await client.get("/api/admin/analytics/overview?range=7d", cookies=auth_cookies)
    ).status_code == 403
    overview = await client.get("/api/admin/analytics/overview?range=7d", headers=ops_headers)
    assert overview.status_code == 200
    assert any(item["feature"] == feature and item["events"] >= 1 for item in overview.json()["features"])


@pytest.mark.parametrize("feature", ["futures", "lhb", "preferences"])
@pytest.mark.parametrize("action", ["risk_passed", "research_complete"])
async def test_page_tracking_does_not_accept_fabricated_business_success(
    client, auth_cookies, feature, action
):
    response = await client.post(
        "/api/activity", cookies=auth_cookies, json={"feature": feature, "action": action}
    )
    assert response.status_code == 422


async def test_modern_route_classification_and_anonymized_ops_aggregates(client, auth_cookies, ops_headers):
    from starlette.requests import Request

    from server.activity import classify_activity

    def _req(
        method: str, path: str, query: str = "", headers: list[tuple[bytes, bytes]] | None = None
    ) -> Request:
        return Request(
            {
                "type": "http",
                "method": method,
                "path": path,
                "query_string": query.encode("utf-8"),
                "headers": headers or [],
            }
        )

    assert classify_activity(_req("POST", "/api/agent/chat/stream")).feature == "copilot"
    assert classify_activity(_req("GET", "/api/radar/feed")).feature == "radar"
    for method, path, action in [
        ("POST", "research", "research"),
        ("POST", "judgments", "save_judgment"),
        ("GET", "judgments", "list_judgments"),
        ("GET", "judgments/private-id/review", "review_judgment"),
        ("DELETE", "judgments/private-id", "remove_judgment"),
    ]:
        event = classify_activity(_req(method, "/api/futures/cu/" + path, "symbol=private-query"))
        assert (event.feature, event.action, event.target_id) == ("futures", action, "CU")
        assert "private" not in repr(event)
    # Background timer / boot polls (GET/HEAD with bg=1 or X-Prism-Background: 1) are suppressed,
    # whereas explicit user opens and all state-mutating methods remain audited.
    assert classify_activity(_req("GET", "/api/radar/feed", "limit=50&tier=all&bg=1")) is None
    assert classify_activity(_req("GET", "/api/quotes", "tickers=600519&bg=1")) is None
    assert classify_activity(_req("GET", "/api/market/etf-flows", "limit=8&bg=1")) is None
    assert classify_activity(_req("GET", "/api/indicators/scan-jobs/j1", "bg=1")) is None
    assert classify_activity(_req("GET", "/api/indicators/scan-jobs", "bg=1")) is None
    assert classify_activity(_req("GET", "/api/radar/feed", "", [(b"x-prism-background", b"1")])) is None
    assert classify_activity(_req("POST", "/api/radar/refresh", "bg=1")).action == "refresh"
    assert classify_activity(_req("PUT", "/api/private-agent/state", "bg=1")).feature == "private_agent"
    assert classify_activity(_req("POST", "/api/intel")).feature == "intel"
    assert classify_activity(_req("GET", "/api/intel/wechat-config")).action == "open_wechat_config"
    assert classify_activity(_req("POST", "/api/intel/ingest/wecom")).action == "ingest_wecom"
    assert (
        classify_activity(_req("POST", "/api/intel/ingest/abc1234567890123456789")).action == "ingest_webhook"
    )
    assert classify_activity(_req("PUT", "/api/admin/wecom-callback")).action == "save_wecom_callback"
    assert classify_activity(_req("POST", "/api/admin/radar-ops/ai/test")).action == "test_radar_ai"
    for method, path, action in (
        ("POST", "subscribe", "web_push_subscribe"),
        ("POST", "unsubscribe", "web_push_unsubscribe"),
        ("DELETE", "subscriptions/1", "web_push_delete_device"),
        ("PUT", "preferences", "web_push_preferences"),
        ("POST", "test", "web_push_test"),
    ):
        event = classify_activity(_req(method, "/api/web-push/" + path))
        assert event is not None
        assert (event.feature, event.action) == ("private_agent", action)
        assert event.target_id == event.target_label == ""
    assert classify_activity(_req("GET", "/api/web-push/status")) is None
    assert classify_activity(_req("GET", "/api/web-push/vapid-public-key")) is None
    assert classify_activity(_req("GET", "/api/admin/radar-ops")) is None
    assert classify_activity(_req("GET", "/api/admin/billing-ops/summary")) is None
    assert classify_activity(_req("GET", "/api/admin/users")) is None
    assert classify_activity(_req("POST", "/api/admin/diagnostics/acknowledge")) is None
    assert classify_activity(_req("PUT", "/api/private-agent/state")).feature == "private_agent"
    assert classify_activity(_req("GET", "/api/futures/overview", "symbol=RB")).feature == "futures"
    assert classify_activity(_req("GET", "/api/lhb/ashare")).feature == "lhb"
    assert classify_activity(_req("GET", "/api/lhb/futures")).feature == "lhb"
    assert classify_activity(_req("PUT", "/api/user/model-preference")).feature == "model"
    deep_act = classify_activity(_req("POST", "/api/industry/stock-radar/000977/deep-mine"))
    assert deep_act is not None and deep_act.feature == "industry" and deep_act.action == "deep_mine"

    for method, path, action, target_type, target_id in (
        ("GET", "/scan-jobs", "list_scan_jobs", "", ""),
        ("GET", "/scan-jobs/j1", "open_scan_job", "scan_job", "j1"),
        ("GET", "/scan-jobs/cancel", "open_scan_job", "scan_job", "cancel"),
        ("POST", "/scan-jobs/j1/cancel", "cancel_scan_job", "scan_job", "j1"),
        ("DELETE", "/scan-jobs/j1", "delete_scan_job", "scan_job", "j1"),
        ("POST", "/i1/scan-jobs", "start_scan_job", "indicator", "i1"),
    ):
        spec = classify_activity(_req(method, f"/api/indicators{path}"))
        assert (spec.feature, spec.action, spec.target_type, spec.target_id) == (
            "screener",
            action,
            target_type,
            target_id,
        )

    csrf = auth_cookies.get("csrf_token", "")
    save_pos = await client.put(
        "/api/private-agent/state",
        cookies=auth_cookies,
        headers={"X-CSRF-Token": csrf},
        json={
            "position_pct": 65,
            "max_single_loss_pct": 6.0,
            "cash_note": "PRIVATE_CASH_SECRET_NOTE",
            "holdings": [
                {"code": "600519", "name": "贵州茅台", "cost_price": 1500, "weight_note": "SECRET_HEAVY"}
            ],
        },
    )
    assert save_pos.status_code == 200

    users_resp = await client.get("/api/admin/users", headers=ops_headers)
    assert users_resp.status_code == 200
    wecom_put = await client.put(
        "/api/admin/wecom-callback",
        headers=ops_headers,
        json={"enabled": False},
    )
    assert wecom_put.status_code == 200
    from server.database import get_db

    with get_db() as db:
        adm_evt = db.execute(
            "SELECT username, feature, action, meta_json FROM activity_events "
            "WHERE feature='admin' AND action='save_wecom_callback' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert adm_evt is not None
    assert adm_evt["username"] != ""
    assert "ops_sso:" in adm_evt["meta_json"]
    stats_resp = await client.get("/api/admin/stats", headers=ops_headers)
    assert stats_resp.status_code == 200
    payload = stats_resp.json()
    raw_dump = json.dumps({"users": users_resp.json(), "stats": payload}, ensure_ascii=False)
    assert "PRIVATE_CASH_SECRET_NOTE" not in raw_dump
    assert "SECRET_HEAVY" not in raw_dump
    assert "600519" not in raw_dump
    pa_ops = payload["private_agent_ops"]
    assert pa_ops["position_configured_users"] >= 1
    assert set(pa_ops.keys()) == {
        "circle_intel_active",
        "circle_intel_total",
        "circle_intel_reconciled",
        "watchman_active_rules",
        "watchman_triggered_total",
        "persona_configured_users",
        "persona_traits_total",
        "position_configured_users",
        "wechat_bound_users",
        "wechat_ingest_total",
    }


@pytest.mark.asyncio
async def test_admin_futures_ops_reads_real_series_and_sqlite_tables(client, ops_headers, monkeypatch):
    from datetime import UTC, datetime

    from server import database, futures, futures_auto_engine, futures_workspace

    monkeypatch.setattr(
        futures,
        "series_history",
        lambda sym: [{"date": "2026-11-27", "close": 78500.0}] if sym in {"CU", "AU"} else None,
    )
    monkeypatch.setattr(futures_workspace, "_overview_basis_dates", {"CU": "2026-11-28", "AU": "2026-11-28"})
    monkeypatch.setattr(futures_workspace, "_overview_inventory_symbols", {"CU", "RB", "AP"})
    futures_auto_engine.store_cached_interpretation(
        "CU", "ev-cu-1", {"summary": "test"}, datetime(2026, 11, 28, 8, 0, tzinfo=UTC)
    )
    with database.get_db() as db:
        db.execute(
            """INSERT INTO futures_research_journal
               (id, username, symbol, session, as_of, snapshot_json, choice_id, saved_at, review_json)
               VALUES ('fj-1', 'admin', 'CU', 'current', '2026-11-27', '{}', 'c1', '2026-11-27T15:00:00+08:00', NULL)"""
        )

    resp = await client.get("/api/admin/futures-ops", headers=ops_headers)
    assert resp.status_code == 200
    fo = resp.json()
    assert fo["universe_size"] == 80
    assert fo["bars_symbols"] == 2
    assert fo["latest_bar_date"] == "2026-11-27"
    assert fo["spot_symbols"] == 2
    assert fo["latest_spot_date"] == "2026-11-28"
    assert fo["inventory_symbols"] == 3
    assert fo["auto_interpretations"]["ready"] >= 1
    assert fo["auto_interpretations"]["total"] >= 1
    assert isinstance(fo["auto_interpretations"]["latest_updated_at"], int)
    assert fo["journal_tracking"]["total"] >= 1
    assert fo["journal_tracking"]["pending"] >= 1


async def test_disconnects_do_not_create_server_exception_diagnostics():
    from anyio import EndOfStream
    from starlette.requests import ClientDisconnect, Request

    from server.activity import ActivityMiddleware
    from server.database import get_db

    request = Request(
        {"type": "http", "method": "GET", "path": "/api/test", "headers": [], "query_string": b""}
    )
    middleware = ActivityMiddleware(app=None)
    alternate_disconnect = type("ClientDisconnect", (Exception,), {})

    for exc in (ClientDisconnect(), alternate_disconnect(), EndOfStream(), ValueError("synthetic")):

        async def fail(_request):
            raise exc

        with pytest.raises(type(exc)) as raised:
            await middleware.dispatch(request, fail)
        assert raised.value is exc

    with get_db() as db:
        rows = db.execute("SELECT message FROM diagnostic_events WHERE kind='server_exception'").fetchall()
    assert [row["message"] for row in rows] == ["ValueError: synthetic"]


@pytest.mark.asyncio
async def test_background_poll_does_not_spam_activity_log_or_dau(client, auth_cookies):
    from server.database import get_db

    with get_db() as db:
        before = db.execute("SELECT COUNT(*) AS c FROM activity_events WHERE feature='radar'").fetchone()["c"]

    r_bg = await client.get("/api/radar/feed?limit=50&tier=all&bg=1", cookies=auth_cookies)
    assert r_bg.status_code == 200
    with get_db() as db:
        after_bg = db.execute("SELECT COUNT(*) AS c FROM activity_events WHERE feature='radar'").fetchone()[
            "c"
        ]
    assert after_bg == before

    r_fg = await client.get("/api/radar/feed?limit=50&tier=all", cookies=auth_cookies)
    assert r_fg.status_code == 200
    with get_db() as db:
        after_fg = db.execute("SELECT COUNT(*) AS c FROM activity_events WHERE feature='radar'").fetchone()[
            "c"
        ]
    assert after_fg == before + 1


@pytest.mark.asyncio
async def test_overview_excludes_connectivity_probes_and_tracks_active_release_read_p95(
    client, ops_headers, monkeypatch
):
    import time

    from server import release
    from server.database import record_activity

    now = int(time.time())
    deploy_ts = now - 600
    monkeypatch.setattr(release, "active_release_since", lambda: deploy_ts)

    # Legacy & current manual upstream connectivity probes returning 502/504 must not trigger server_failed_events
    record_activity(
        username="admin",
        feature="admin",
        action="radar-ops",
        status="failed",
        duration_ms=11200,
        meta={"method": "POST", "status_code": 502},
        created_at=now - 3 * 86400,
    )
    record_activity(
        username="admin",
        feature="admin",
        action="test_radar_ai",
        status="failed",
        duration_ms=9800,
        meta={"method": "POST", "status_code": 504},
        created_at=now - 120,
    )
    # Real server 500 on an admin PUT config write MUST still count
    record_activity(
        username="admin",
        feature="admin",
        action="save_radar_ai",
        status="failed",
        duration_ms=45,
        meta={"method": "PUT", "status_code": 500},
        created_at=now - 60,
    )

    # Pre-deploy slow cold GET + post-deploy fast SWR GETs + slow LLM POST
    record_activity(
        username="admin",
        feature="futures",
        action="card",
        duration_ms=7400,
        meta={"method": "GET", "status_code": 200},
        created_at=now - 2 * 86400,
    )
    record_activity(
        username="admin",
        feature="futures",
        action="fundamental_research",
        duration_ms=5200,
        meta={"method": "POST", "status_code": 200},
        created_at=now - 90,
    )
    for ms in (14, 18, 22, 27):
        record_activity(
            username="admin",
            feature="futures",
            action="card",
            duration_ms=ms,
            meta={"method": "GET", "status_code": 200},
            created_at=now - 45,
        )

    resp = await client.get("/api/admin/analytics/overview?range=7d", headers=ops_headers)
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["active_release_since"] == deploy_ts
    feats = {item["feature"]: item for item in payload["features"]}
    assert feats["admin"]["failed_events"] >= 3
    assert feats["admin"]["server_failed_events"] == 1
    assert feats["futures"]["p95_duration_ms"] >= 5200
    assert feats["futures"]["active_read_events"] == 4
    assert feats["futures"]["active_read_p95_ms"] <= 30


@pytest.mark.asyncio
async def test_legacy_unrefreshed_tab_sliding_poll_is_suppressed(client, auth_cookies, monkeypatch):
    from server import activity
    from server.database import get_db

    monkeypatch.setattr(activity, "_recent_poll_hits", {})
    with get_db() as db:
        before = db.execute(
            "SELECT COUNT(*) AS c FROM activity_events WHERE feature='radar' AND action='feed'"
        ).fetchone()["c"]

    # First foreground / unflagged GET records once; immediate 60s-style repeats without ?bg=1 are suppressed
    r1 = await client.get("/api/radar/feed?limit=50&tier=all", cookies=auth_cookies)
    r2 = await client.get("/api/radar/feed?limit=50&tier=all", cookies=auth_cookies)
    r3 = await client.get("/api/radar/feed?limit=50&tier=all", cookies=auth_cookies)
    assert r1.status_code == r2.status_code == r3.status_code == 200
    assert r1.headers.get("X-Prism-Asset-Version")

    with get_db() as db:
        after = db.execute(
            "SELECT COUNT(*) AS c FROM activity_events WHERE feature='radar' AND action='feed'"
        ).fetchone()["c"]
    assert after == before + 1
