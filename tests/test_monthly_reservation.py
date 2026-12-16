"""Monthly admission on a real, temporary SQLite ledger. No provider I/O."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi import HTTPException

from server import billing_ops, database, model_routes


def reserve(key, *, actor="first", model="minimax-m3"):
    model_routes.reserve("research", actor, key, model, expected_route_version=0)


def quota(actor="first"):
    return billing_ops.get_user_model_settings_payload(actor)["quota"]


def limit(actor="first", budget=0.03, *, unlimited=False):
    billing_ops.save_admin_user_quota(
        actor, unlimited_quota=unlimited, daily_calls_limit=None, monthly_budget_usd=budget
    )


@pytest.fixture(autouse=True)
def isolated_route(monkeypatch):
    monkeypatch.setattr(model_routes, "_deployment_routes", None)
    limit()


def test_two_connections_cannot_spend_the_same_balance():
    start = Barrier(2)

    def enter(key):
        try:
            start.wait(timeout=5)
            reserve(key)
            return key
        except HTTPException as exc:
            assert exc.status_code == 429 and "预算" in exc.detail
            return None
        finally:
            database.reset_connection()

    with ThreadPoolExecutor(max_workers=2) as workers:
        admitted = list(filter(None, workers.map(enter, ("a", "b"))))
    assert len(admitted) == 1
    database.reset_connection()
    held = quota()
    assert held["daily_calls_used"] == held["monthly_held_calls"] == 1
    assert held["monthly_spend_usd"] is None
    assert held["monthly_held_usd"] == 0.03
    assert held["monthly_hold_reason"] == "usage_pending"
    with pytest.raises(HTTPException) as repeated:
        reserve(admitted[0])
    assert repeated.value.status_code == 409
    model_routes.finish(admitted[0], input_tokens=99600, output_tokens=100, complete=True)
    assert quota()["monthly_spend_usd"] == 0.03
    with pytest.raises(HTTPException) as over:
        reserve("next")
    assert over.value.status_code == 429


def test_incomplete_events_keep_observations_and_do_not_release_money():
    reserve("a")
    model_routes.finish("a", input_tokens=10000, complete=True)
    model_routes.finish("a")
    model_routes.finish("a", output_tokens=100)
    stats = quota()
    assert stats["monthly_spend_usd"] == 0.00312
    assert stats["monthly_held_usd"] == 0.02688
    assert stats["monthly_hold_reason"] == "usage_pending"
    with pytest.raises(HTTPException) as denied:
        reserve("b", model="kimi-k3")
    assert denied.value.status_code == 429

    # A late complete receipt may correct partial readings. Replays cannot change it.
    model_routes.finish("a", input_tokens=0, output_tokens=0, complete=True)
    model_routes.finish("a", input_tokens=99000, output_tokens=1, complete=True)
    actual = quota()
    assert actual["monthly_held_calls"] == actual["monthly_spend_usd"] == actual["monthly_held_usd"] == 0
    assert actual["monthly_hold_reason"] is None
    reserve("b")


def test_late_receipt_remains_in_original_month_and_never_releases_current_hold():
    reserve("old")
    with database.get_db() as db:
        # Legacy "complete" rows sometimes have one missing counter.
        db.execute("UPDATE model_request_reservations SET day='2001-02-28', status='complete',input_tokens=5")
    reserve("current")
    assert billing_ops.compute_user_usage_summary("first")["prior_unknown"] == [
        {"month": "2001-02", "unknown_calls": 1}
    ]
    model_routes.finish("old", input_tokens=100000, output_tokens=0, complete=True)
    assert billing_ops.compute_user_usage_summary("first")["prior_unknown"] == []
    assert quota()["monthly_spend_usd"] is None
    with pytest.raises(HTTPException) as blocked:
        reserve("still-blocked")
    assert blocked.value.status_code == 429
    model_routes.finish("current", input_tokens=100, output_tokens=1, complete=True)
    reserve("now-free")


def test_other_accounts_and_accounts_without_money_limits_can_continue():
    reserve("pending")
    limit("second")
    reserve("independent", actor="second")
    for actor, unlimited in (("no-limit", False), ("exempt", True)):
        limit(actor, None, unlimited=unlimited)
        reserve(f"{actor}-a", actor=actor, model="no-rate")
        reserve(f"{actor}-b", actor=actor)
        assert quota(actor)["monthly_held_calls"] == 0

    # Setting a limit later must preserve both pending calls.
    limit("exempt")
    assert quota("exempt")["monthly_held_calls"] == 2
    with pytest.raises(HTTPException) as denied:
        reserve("reauthorized", actor="exempt")
    assert denied.value.status_code in (429, 503)


@pytest.mark.parametrize("rate", [None, -1, float("nan"), float("inf"), True])
def test_missing_or_invalid_tariff_cannot_be_replaced_by_a_generic_price(monkeypatch, rate):
    reserve("recorded")
    model_routes.finish("recorded", input_tokens=1000, output_tokens=1000, complete=True)
    with monkeypatch.context() as patch:
        if rate is None:
            patch.delitem(billing_ops.MODEL_RATE_CARD, "minimax-m3")
        else:
            patch.setitem(billing_ops.MODEL_RATE_CARD["minimax-m3"], "output_usd_per_1m", rate)
        stats = quota()
        assert stats["monthly_hold_reason"] == "rate_unavailable"
        assert stats["monthly_held_calls"] == 1
        assert stats["monthly_spend_usd"] is stats["monthly_held_usd"] is None
        with pytest.raises(HTTPException) as history:
            reserve("denied", model="kimi-k3")
        assert history.value.status_code == 503
        limit("second")
        with pytest.raises(HTTPException) as future:
            reserve("unpriced", actor="second")
        assert future.value.status_code == 503
        assert quota("second")["daily_calls_used"] == 0
    reserve("denied", model="kimi-k3")


def test_newly_selected_model_without_discovered_prices_is_not_billable(monkeypatch):
    # A selection can predate its provider catalog. No credentials are required.
    monkeypatch.setattr(billing_ops, "_DYNAMIC_GEMINI_MODEL_IDS", set())
    monkeypatch.setattr(billing_ops, "MODEL_RATE_CARD", billing_ops.MODEL_RATE_CARD.copy())
    with database.get_db() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS user_radar_ai_config (username TEXT, model TEXT, api_key TEXT);
            INSERT INTO user_radar_ai_config(username,model,api_key)
            VALUES ('__system__','gemini-unpriced','');
        """)
    billing_ops.sync_ops_provider_credentials()
    with pytest.raises(HTTPException) as err:
        reserve("unknown", model="gemini-unpriced")
    assert err.value.status_code == 503
    assert quota()["daily_calls_used"] == 0


async def test_account_response_separates_holds_from_observed_spend(client, auth_cookies, test_user):
    actor = test_user["username"]
    limit(actor)
    reserve("outside")
    reserve("mine", actor=actor)
    model_routes.finish("mine", input_tokens=1000)
    response = await client.get("/api/user/model-settings", cookies=auth_cookies)
    assert response.status_code == 200
    data = response.json()
    assert data["quota"]["monthly_spend_usd"] == 0.0003
    assert data["quota"]["monthly_held_usd"] == 0.0297
    assert data["quota"]["monthly_held_calls"] == data["usage"]["month"]["unknown_calls"] == 1
    assert data["quota"]["monthly_hold_reason"] == "usage_pending"
    assert "outside" not in response.text


def test_unreadable_account_quota_is_not_no_limit():
    # A read error previously allowed the call as if no budget had been set.
    with database.get_db() as db:
        db.execute("ALTER TABLE user_model_settings RENAME COLUMN monthly_budget_usd TO unreadable")
    with pytest.raises(HTTPException) as failure:
        reserve("cannot-price")
    assert failure.value.status_code == 503
    with database.get_db() as db:
        assert db.execute("SELECT COUNT(*) FROM model_request_reservations").fetchone()[0] == 0
