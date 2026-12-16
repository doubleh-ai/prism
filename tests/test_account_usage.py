"""Account-only usage reads, without a live model or remote transport."""

import json

import httpx
import pytest
from fastapi import HTTPException

from server import billing_ops, config, database, model_routes, team_engine

PATH = "/api/user/model-settings"
pytestmark = pytest.mark.asyncio


def reserve(actor, req):
    model_routes.reserve("research", actor, req, "minimax-m3", expected_route_version=0)


async def test_shared_route_is_never_a_personal_denominator(client, auth_cookies, test_user, monkeypatch):
    monkeypatch.setattr(
        model_routes, "_deployment_routes", {"research": {"enabled": True, "daily_calls_max": 1}}
    )
    reserve("another", "only")
    response = await client.get(PATH, cookies=auth_cookies)
    data = response.json()
    assert response.headers["cache-control"] == "no-store"
    assert data["quota"]["daily_calls_used"] == 0
    assert data["quota"]["effective_daily_calls_limit"] is None
    assert data["quota"]["platform_daily_calls_limit"] == 1
    assert data["team_usage"] == {"status": "disabled"}
    assert "_entitlement" not in data and "another" not in response.text
    with pytest.raises(HTTPException) as failure:
        reserve(test_user["username"], "blocked")
    assert failure.value.status_code == 429

    monkeypatch.setattr(model_routes, "_deployment_routes", None)
    data = (await client.get(PATH, cookies=auth_cookies)).json()
    assert data["quota"]["platform_daily_calls_limit"] == 1000
    assert data["quota"]["effective_daily_calls_limit"] is None


async def test_missing_partial_zero_and_prior_unknown_remain_distinct(
    client, auth_cookies, test_user, monkeypatch
):
    monkeypatch.setattr(model_routes, "_deployment_routes", None)
    actor = test_user["username"]

    async def usage():
        return (await client.get(PATH, cookies=auth_cookies)).json()["usage"]

    reserve(actor, "a")
    empty = await usage()
    assert empty["as_of"].endswith("+08:00")
    for row in (empty["today"], empty["month"], empty["by_model_month"][0]):
        assert row["unknown_calls"] == row["unmetered_calls"] == row["calls"] == 1
        assert row["input_tokens"] is row["cost_usd"] is None
    model_routes.finish("a", input_tokens=50)
    partial = (await usage())["today"]
    assert partial["unknown_calls"] == 1 and partial["input_tokens"] == 50 and partial["cost_usd"] > 0
    model_routes.finish("a", input_tokens=0, output_tokens=0, complete=True)
    zero = (await usage())["today"]
    assert zero["unknown_calls"] == zero["input_tokens"] == zero["cost_usd"] == 0
    reserve(actor, "prior")
    with database.get_db() as db:
        db.execute("UPDATE model_request_reservations SET day='2001-01-31' WHERE request_id='prior'")
    updated = await usage()
    assert updated["prior_unknown"] == [{"month": "2001-01", "unknown_calls": 1}]
    assert updated["month"]["calls"] == 1


async def test_exact_budget_and_monthly_rounding_match_admission(
    client, auth_cookies, test_user, monkeypatch
):
    monkeypatch.setattr(model_routes, "_deployment_routes", None)
    actor = test_user["username"]
    billing_ops.save_admin_user_quota(
        actor, unlimited_quota=False, daily_calls_limit=10, monthly_budget_usd=0.03
    )
    reserve(actor, "first")
    model_routes.finish("first", input_tokens=99600, output_tokens=100, complete=True)
    data = (await client.get(PATH, cookies=auth_cookies)).json()
    assert data["quota"]["monthly_spend_usd"] == 0.03
    assert data["quota"]["effective_daily_calls_limit"] == 10
    with pytest.raises(HTTPException) as exc:
        reserve(actor, "second")
    assert exc.value.status_code == 429
    assert "预算" in exc.value.detail


@pytest.mark.parametrize("fault", ["timeout", "failure", "wrong_client", "malformed"])
async def test_unreachable_never_fakes_zero_or_breaks_saving(
    client, auth_cookies, test_user, monkeypatch, fault
):
    user = test_user["username"]
    billing_ops.set_user_feature_flags(user, {"team_advisory": True})
    monkeypatch.setattr(config, "TEAM_ENGINE_SECRET", "t" * 40)
    monkeypatch.setattr(config, "TEAM_ENGINE_URL", "http://test")
    reads = []

    def read(req):
        assert req.method == "POST" and req.url.path == "/api/bridge/client-usage" and not req.url.query
        assert json.loads(req.content) == {"client_id": user, "access_tier": "studio_vip"}
        reads.append(req.url.path)
        if fault == "timeout":
            raise httpx.ReadTimeout("test")
        if fault == "failure":
            return httpx.Response(503)
        if fault == "malformed":
            return httpx.Response(200, content=b"not-json")
        return httpx.Response(
            200,
            json={
                "client_id": "other",
                "access_tier": "studio_vip",
                "as_of": "2026-06-01T12:00:00+08:00",
                "current": {
                    "month": "2026-06",
                    "today_turns": 1,
                    "turns": 1,
                    "calls": 1,
                    "legacy_turns": 0,
                    "confirmed_cny": 123,
                    "held_cny": 0,
                    "estimated_calls": 0,
                    "pending_calls": 0,
                },
                "prior_holds": [],
            },
        )

    monkeypatch.setattr(team_engine, "_CUSTOM_TRANSPORT", httpx.MockTransport(read))
    assert (await client.get(PATH + "?client_id=other", cookies=auth_cookies)).status_code == 422
    headers = {"X-Requested-With": "XMLHttpRequest"}
    assert (
        await client.put(PATH, cookies=auth_cookies, headers=headers, json={"client_id": "other"})
    ).status_code == 422
    assert not reads
    get = await client.get(PATH, cookies=auth_cookies)
    put = await client.put(PATH, cookies=auth_cookies, headers=headers, json={"preferred_model": ""})
    assert len(reads) == 2
    for res in (get, put):
        assert res.status_code == 200
        assert res.json()["team_usage"] == {"status": "unavailable"}
        assert "other" not in res.text
