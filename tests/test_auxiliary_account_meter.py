"""Accounting for account-triggered Native calls uses the same route ledger."""

import asyncio

import pytest
from fastapi import HTTPException

from server import billing_ops, futures_fundamental_research, industry_deep, model_routes
from server.agent import provider
from server.services import auxiliary_model


@pytest.fixture
def calls(monkeypatch):
    monkeypatch.setattr(model_routes, "_deployment_routes", None)
    dispatched = []

    async def stream(messages, **kwargs):
        dispatched.append(kwargs["max_tokens"])
        yield {"type": "usage", "input_tokens": 100, "output_tokens": 10}
        yield {"type": "text_delta", "text": "visible"}
        yield {
            "type": "done",
            "content": [{"type": "text", "text": "visible"}],
            "usage_complete": True,
            "stop_reason": "max_tokens" if "truncate" in messages[0]["content"] else "end_turn",
        }

    monkeypatch.setattr(provider, "stream", stream)
    return dispatched


def settings(actor):
    return billing_ops.get_user_model_settings_payload(actor)["quota"]


def limit(actor, amount):
    billing_ops.save_admin_user_quota(
        actor, unlimited_quota=False, daily_calls_limit=None, monthly_budget_usd=amount
    )


async def test_account_model_paths_refuse_over_budget_before_transport(
    calls, client, auth_cookies, test_user, monkeypatch
):
    actor = test_user["username"]
    limit(actor, 0.0001)
    result = await client.post("/api/explain-term", json={"term": "合成新术语"}, cookies=auth_cookies)
    assert result.status_code == 429
    result = await client.post(
        "/api/indicators/translate", json={"input": "合成星云与月行变化"}, cookies=auth_cookies
    )
    assert result.status_code == 429
    monkeypatch.setattr(futures_fundamental_research, "_research_packet", lambda *_: ({}, "{}", "sample"))
    with pytest.raises(HTTPException) as err:
        await futures_fundamental_research.generate_ai_fundamental_research(
            "CU", {"name": "铜"}, force=True, owner=actor
        )
    assert err.value.status_code == 429
    with pytest.raises(HTTPException) as err:
        await asyncio.to_thread(industry_deep._call_native_llm_sync, "sample", owner=actor)
    assert err.value.status_code == 429
    assert calls == [] and settings(actor)["daily_calls_used"] == 0


async def test_billed_truncation_does_not_persist_as_unconfirmed(calls):
    limit("meter", 0.1)
    with pytest.raises(auxiliary_model.AuxiliaryModelUnavailable):
        await auxiliary_model.run_text_async("truncate", owner="meter")
    q = settings("meter")
    assert len(calls) == 1 and q["monthly_spend_usd"] > 0 and q["monthly_held_calls"] == 0
    assert settings("other")["daily_calls_used"] == 0
    text, _ = await asyncio.to_thread(industry_deep._call_native_llm_sync, "test", owner="meter")
    assert text == "visible" and len(calls) == 2
    assert settings("meter")["monthly_spend_usd"] == pytest.approx(2 * q["monthly_spend_usd"])


async def test_term_cache_spends_once_and_never_borrows_another_owner(calls, client, auth_cookies, test_user):
    actor = test_user["username"]
    limit(actor, 0.1)
    for cached in (False, True):
        r = await client.post("/api/explain-term", json={"term": "测试缓存术语"}, cookies=auth_cookies)
        assert r.status_code == 200 and r.json()["cached"] is cached
    assert len(calls) == 1 and settings(actor)["daily_calls_used"] == 1
    assert settings("other")["daily_calls_used"] == 0
