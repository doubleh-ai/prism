import json
import time

import pytest
from fastapi import FastAPI, Response
from httpx import ASGITransport, AsyncClient

from server import iteration_digest
from server.activity import ActivityMiddleware
from server.database import record_activity
from server.diagnostics import (
    build_iteration_digest,
    record_agent_friction,
    record_diagnostic,
    record_native_outcome,
)
from server.release import APP_VERSION

_DIGEST = "/api/admin/diagnostics/iteration-digest"
_RESOLVE = "/api/admin/diagnostics/resolve-batch"


def _by_cluster(digest):
    return {item["cluster_id"]: item for item in digest["clusters"]}


async def test_digest_clusters_friction_and_evidence_and_batch_resolves(client, ops_headers, auth_cookies):
    for signal in ("dsml_tool_recovered", "tool_budget_capped"):
        record_agent_friction(username="sample", signal=signal, response_mode="deep", tool_count=20)
    for _ in range(2):
        record_agent_friction(
            username="sample",
            signal="tool_data_insufficient",
            response_mode="deep",
            tool_name="indicator_eval",
            error_code="data_insufficient",
        )
    record_agent_friction(
        username="sample",
        signal="tool_data_insufficient",
        workflow="PRIVATE_WORKFLOW",
        response_mode="PRIVATE_RESPONSE_MODE",
        tool_name="PRIVATE_TOOL",
        error_code="PRIVATE_ERROR",
    )
    record_native_outcome("sample", "completed", "original_required")

    denied = await client.get(_DIGEST, cookies=auth_cookies)
    assert denied.status_code == 403
    assert (await client.post(_RESOLVE, cookies=auth_cookies, json={"ids": [1]})).status_code == 403
    assert (await client.get(_DIGEST)).status_code == 401
    response = await client.get(_DIGEST, headers=ops_headers)
    assert response.status_code == 200
    digest = response.json()
    assert digest["summary"] == {
        "total_open_events": 5,
        "total_occurrences": 6,
        "p0_clusters": 1,
        "p1_clusters": 3,
        "p2_clusters": 0,
        "current_version": APP_VERSION,
    }
    assert [item["cluster_id"] for item in digest["clusters"]][:2] == [
        "agent.original_required",
        "agent.tool_data_insufficient",
    ]
    clusters = _by_cluster(digest)
    assert set(clusters) == {
        "agent.original_required",
        "agent.dsml_tool_recovered",
        "agent.tool_budget_capped",
        "agent.tool_data_insufficient",
    }
    assert clusters["agent.tool_data_insufficient"]["occurrences"] == 3
    assert len(clusters["agent.tool_data_insufficient"]["event_ids"]) == 2
    assert all(item["version_scope"] == "current_version" for item in clusters.values())
    assert all(item["event_ids"] and item["last_seen"] > 0 for item in clusters.values())
    assert all(item["root_cause_hint"] and ".py`" in item["suggested_action"] for item in clusters.values())
    assert "诊断迭代摘要" in digest["markdown_brief"]
    assert "[ ] **P0 Agent 回答因原文证据不足被拦截" in digest["markdown_brief"]
    assert "sample" not in json.dumps(digest)

    bundle = (await client.get("/api/admin/diagnostics/bundle", headers=ops_headers)).json()
    assert bundle["iteration_digest"] == digest
    assert "PRIVATE_" not in json.dumps(bundle)
    assert {event["kind"] for event in bundle["open_anomalies"]} == {
        "agent_quality_friction",
        "server_native_evidence_blocked",
    }

    ids = [event_id for cluster in digest["clusters"] for event_id in cluster["event_ids"]]
    denied_csrf = await client.post(
        _RESOLVE, headers={**ops_headers, "X-Requested-With": "wrong"}, json={"ids": ids}
    )
    assert denied_csrf.status_code == 403
    resolved = await client.post(_RESOLVE, headers=ops_headers, json={"ids": [*ids, ids[0], max(ids) + 1]})
    assert resolved.json() == {"ok": True, "resolved": len(ids)}
    assert (await client.get(_DIGEST, headers=ops_headers)).json()["clusters"] == []
    repeated = await client.post(_RESOLVE, headers=ops_headers, json={"ids": ids})
    assert repeated.json() == {"ok": True, "resolved": 0}


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {},
        {"ids": []},
        {"ids": [True]},
        {"ids": ["1"]},
        {"ids": [0]},
        {"ids": [2**63]},
        {"ids": [1], "extra": True},
        {"ids": [1] * 501},
    ],
)
async def test_batch_rejects_invalid_payload(client, ops_headers, payload):
    event_id = record_diagnostic(kind="server_exception", message="synthetic")
    response = await client.post(_RESOLVE, headers=ops_headers, content=json.dumps(payload))
    assert response.status_code == 422
    assert _by_cluster(build_iteration_digest())["api.server_5xx"]["event_ids"] == [event_id]


async def test_batch_rejects_duplicate_fields_and_oversized_payload(client, ops_headers):
    duplicate = await client.post(_RESOLVE, headers=ops_headers, content='{"ids":[1],"ids":[2]}')
    oversized = await client.post(_RESOLVE, headers=ops_headers, content=" " * 32769)
    assert duplicate.status_code == 422
    assert oversized.status_code == 413


async def test_digest_query_is_bounded_and_can_include_historical_rows(client, ops_headers):
    record_diagnostic(kind="js_error", message="synthetic", version="v0.0.1")
    for params in ({"limit": 0}, {"limit": 501}, {"unexpected": True}):
        assert (await client.get(_DIGEST, headers=ops_headers, params=params)).status_code == 422
    response = await client.get(_DIGEST, headers=ops_headers, params={"include_historical": True, "limit": 1})
    assert response.status_code == 200
    assert response.json()["clusters"][0]["version_scope"] == "historical_version"


def test_digest_groups_versions_activity_and_occurrences(monkeypatch):
    now = int(time.time())
    monkeypatch.setattr(iteration_digest, "active_release_since", lambda: now - 10)
    current_id = record_diagnostic(
        kind="js_error", message="synthetic text outside digest", version=APP_VERSION
    )
    assert (
        record_diagnostic(kind="js_error", message="synthetic text outside digest", version=APP_VERSION)
        == current_id
    )
    old_id = record_diagnostic(kind="promise_rejection", message="synthetic", version="v0.0.1")
    unattributed_id = record_diagnostic(kind="chart_blank", message="synthetic")
    record_native_outcome("sample", "failed", "provider_timeout")
    record_native_outcome("sample", "failed", "provider_http_error")
    for status, duration, meta, created_at in (
        ("failed", 50, {"status_code": 502, "app_version": APP_VERSION}, now),
        ("failed", 50, {"status_code": 503, "policy_rejection": True}, now),
        ("failed", 50, {"status_code": 404}, now),
        ("success", 3500, {"app_version": APP_VERSION}, now - 20),
        ("success", 2999, {}, now),
        ("slow", 1500, {}, now),
        ("failed", 50, {"status_code": 429, "app_version": "v0.0.1"}, now),
    ):
        record_activity(
            feature="api", action="get", status=status, duration_ms=duration, meta=meta, created_at=created_at
        )

    current = build_iteration_digest()
    scopes = _by_cluster(current)
    assert list(scopes) == [
        "api.server_5xx",
        "agent.provider_failure",
        "frontend.runtime_error",
        "api.slow_request",
    ]
    assert scopes["frontend.runtime_error"]["event_ids"] == [current_id]
    assert scopes["frontend.runtime_error"]["occurrences"] == 2
    assert scopes["agent.provider_failure"]["occurrences"] == 2
    assert scopes["api.server_5xx"]["event_ids"] == []
    assert scopes["api.server_5xx"]["occurrences"] == 1
    assert scopes["api.slow_request"]["occurrences"] == 2
    assert scopes["api.slow_request"]["last_seen"] == now
    assert current["summary"]["total_open_events"] == 3
    assert current["summary"]["total_occurrences"] == 7
    assert "synthetic text outside digest" not in json.dumps(current)

    historical = _by_cluster(build_iteration_digest(include_historical=True))
    assert historical["frontend.runtime_error"]["version_scope"] == "mixed"
    assert historical["frontend.runtime_error"]["event_ids"] == [current_id, old_id, unattributed_id]
    assert historical["frontend.runtime_error"]["occurrences"] == 4
    assert historical["api.request_failed"]["version_scope"] == "historical_version"
    assert build_iteration_digest(limit=1)["summary"]["total_open_events"] == 1


async def test_http_5xx_stays_resolved_when_activity_also_records_request(client, ops_headers):
    app = FastAPI()
    app.add_middleware(ActivityMiddleware)

    @app.get("/api/synthetic-failure")
    def synthetic_failure():
        return Response(status_code=503)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as activity_client:
        assert (await activity_client.get("/api/synthetic-failure")).status_code == 503
    cluster = _by_cluster(build_iteration_digest())["api.server_5xx"]
    assert cluster["occurrences"] == 1
    assert len(cluster["event_ids"]) == 1
    resolved = await client.post(_RESOLVE, headers=ops_headers, json={"ids": cluster["event_ids"]})
    assert resolved.json() == {"ok": True, "resolved": 1}
    assert (await client.get(_DIGEST, headers=ops_headers)).json()["clusters"] == []
