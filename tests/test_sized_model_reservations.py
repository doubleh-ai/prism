"""Per-request estimates on the temporary SQLite ledger and synthetic Native providers."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import HTTPException
from test_futures_interpretation import example
from test_futures_interpretation import source as source
from test_native_agent_evidence_review import run_script
from test_native_agent_runtime_review import engine as engine

from server import billing_ops, database, futures_auto_engine, futures_interpretation, model_routes
from server.agent import provider


@pytest.fixture(autouse=True)
def quota_limit(monkeypatch):
    monkeypatch.setattr(model_routes, "_deployment_routes", None)
    billing_ops.save_admin_user_quota(
        "demo", unlimited_quota=False, daily_calls_limit=None, monthly_budget_usd=0.03
    )


def reserve(key, size=46_000, output=1000):
    model_routes.reserve(
        "research",
        "demo",
        key,
        "minimax-m3",
        expected_route_version=0,
        input_bytes=size,
        output_limit=output,
    )


def quota():
    return billing_ops.get_user_model_settings_payload("demo")["quota"]


def test_three_competitors_can_only_reserve_two_half_budget_requests():
    start = Barrier(3)

    def enter(key):
        try:
            start.wait(timeout=5)
            reserve(key)
            return True
        except HTTPException as exc:
            assert exc.status_code == 429
            return False
        finally:
            database.reset_connection()

    with ThreadPoolExecutor(max_workers=3) as workers:
        assert sum(workers.map(enter, ["a", "b", "c"])) == 2
    q = quota()
    assert q["monthly_held_calls"] == q["monthly_in_flight_calls"] == 2
    assert q["monthly_held_usd"] == 0.03 and q["monthly_spend_usd"] is None
    assert q["monthly_pending_calls"] == 0


def test_interruption_only_retains_own_estimate_until_complete_metering():
    reserve("first")
    model_routes.finish("first")
    q = quota()
    assert q["monthly_pending_calls"] == 1 and q["monthly_in_flight_calls"] == 0
    assert q["monthly_held_usd"] == 0.015 and q["monthly_spend_usd"] is None
    reserve("next")
    model_routes.finish("first", input_tokens=10000, complete=True)
    model_routes.finish("first", output_tokens=100)
    model_routes.finish("first")
    q = quota()
    assert q["monthly_pending_calls"] == q["monthly_in_flight_calls"] == 1
    assert q["monthly_spend_usd"] == 0.00312 and q["monthly_held_usd"] == 0.02688
    with pytest.raises(HTTPException) as err:
        reserve("overspend", 1, 1)
    assert err.value.status_code == 429
    model_routes.finish("first", input_tokens=0, output_tokens=0, complete=True)
    model_routes.finish("first", input_tokens=10000, output_tokens=100, complete=True)
    assert quota()["monthly_held_usd"] == 0.015 and quota()["monthly_spend_usd"] == 0
    reserve("last")


def test_legacy_unknown_is_visible_without_an_invented_debit_and_preserves_month():
    model_routes.init_model_routes_db()
    day = datetime.now(billing_ops.SHANGHAI).date().isoformat()
    with database.get_db() as db:
        db.execute(
            "INSERT INTO model_request_reservations VALUES('old','research','demo',0,'retired',?,'unknown',NULL,NULL,0)",
            [day],
        )
    reserve("current")
    q = quota()
    assert q["monthly_legacy_unknown_calls"] == q["monthly_held_calls"] == 1
    assert q["monthly_held_usd"] == 0.015 and q["monthly_spend_usd"] is None
    with database.get_db() as db:
        db.execute("UPDATE model_request_reservations SET day='2001-01-31' WHERE request_id='current'")
    reserve("next")
    assert billing_ops.compute_user_usage_summary("demo")["prior_unknown"] == [
        {"month": "2001-01", "unknown_calls": 1}
    ]
    model_routes.finish("current", input_tokens=40000, output_tokens=8, complete=True)
    assert quota()["monthly_held_usd"] == 0.015 and quota()["monthly_spend_usd"] is None
    reserve("again")


def test_each_call_keeps_its_own_tariff_and_rejects_even_one_byte_over(monkeypatch):
    reserve("old")
    monkeypatch.setitem(billing_ops.MODEL_RATE_CARD["minimax-m3"], "input_usd_per_1m", 0.6)
    assert quota()["monthly_held_usd"] == 0.015
    with pytest.raises(HTTPException) as err:
        reserve("too-large", 23001)
    assert err.value.status_code == 429
    reserve("new", 23000)
    for key in ("old", "new"):
        model_routes.finish(key, input_tokens=10000, output_tokens=100, complete=True)
    assert quota()["monthly_spend_usd"] == 0.00924
    assert billing_ops.compute_prism_spend_summary()["prism_month"]["cost_usd"] == 0.00924
    assert billing_ops.all_users_quota_and_spend_map()["demo"]["month_cost_usd"] == 0.00924
    assert quota()["monthly_held_usd"] == 0


@pytest.mark.parametrize(("size", "output"), [(1, None), (None, 1), (0, 1), (1, False), (-1, 2), (1, 1.5)])
def test_invalid_estimate_never_consumes_a_call(size, output):
    with pytest.raises(HTTPException) as err:
        reserve("invalid", size, output)
    assert err.value.status_code == 422
    assert quota()["daily_calls_used"] == 0


def test_request_and_cost_sidecar_commit_or_rollback_together():
    model_routes.init_model_routes_db()
    with database.get_db() as db:
        db.executescript("""
          CREATE TRIGGER deny_hold BEFORE INSERT ON model_request_budgets
          BEGIN SELECT RAISE(ABORT,'hold failed'); END;
          CREATE TRIGGER deny_settlement BEFORE UPDATE ON model_request_budgets
          BEGIN SELECT RAISE(ABORT,'settlement failed'); END;
        """)
    with pytest.raises(sqlite3.IntegrityError, match="hold failed"):
        reserve("id")
    assert quota()["daily_calls_used"] == 0
    with database.get_db() as db:
        db.execute("DROP TRIGGER deny_hold")
    reserve("id")
    with pytest.raises(sqlite3.IntegrityError, match="settlement failed"):
        model_routes.finish("id", input_tokens=1, output_tokens=2, complete=True)
    q = quota()
    assert q["monthly_held_usd"] == 0.015 and q["monthly_spend_usd"] is None
    assert q["monthly_in_flight_calls"] == 1


async def test_native_research_and_review_have_separately_sized_holds(engine, monkeypatch):
    engine.model["_purpose_route"] = {"version": 0, "output_tokens_max": 2048}
    outcome, calls, _, _ = await run_script(engine, monkeypatch)
    assert calls == ["main", "review", "main"] and outcome.status == "completed"
    with database.get_db() as db:
        rows = db.execute("SELECT * FROM model_request_budgets ORDER BY rowid").fetchall()
    assert len(rows) == 3 and all(r["input_bytes"] > 0 and r["output_limit"] == 2048 for r in rows)
    assert rows[0]["input_bytes"] > rows[1]["input_bytes"] and "-review-" in rows[1]["request_id"]
    assert all(r["in_flight"] == 0 for r in rows)


async def test_manual_and_auto_interpretation_size_the_exact_provider_input_before_io(
    engine, source, monkeypatch
):
    calls = []

    async def stream(messages, *, system, tools, max_tokens, **kwargs):
        serialized = json.dumps(
            {"messages": messages, "system": system, "tools": tools},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
        with database.get_db() as db:
            current = db.execute(
                "SELECT b.input_bytes,b.output_limit,r.actor FROM model_request_budgets b JOIN model_request_reservations r USING(request_id) WHERE b.in_flight=1"
            ).fetchall()
        assert len(current) == 1 and tuple(current[0])[:2] == (len(serialized), max_tokens)
        calls.append(current[0]["actor"])
        text = json.dumps({"points": [{"text": "库存下降", "evidence": ["F1"]}]}, ensure_ascii=False)
        yield {"type": "usage", "input_tokens": 30, "output_tokens": 22}
        yield {"type": "text_delta", "text": text}
        yield {
            "type": "done",
            "content": [{"type": "text", "text": text}],
            "stop_reason": "end_turn",
            "usage_complete": True,
        }

    monkeypatch.setattr(provider, "stream", stream)
    monkeypatch.setattr(futures_interpretation, "get_manager", lambda: engine.manager)
    card = futures_interpretation.enrich(example())
    await futures_interpretation.interpret(card, "demo", str(uuid4()), card["research_brief"]["evidence_id"])
    assert await futures_auto_engine.preinterpret_due_cards(engine.manager, [example()]) == 1
    assert calls == ["demo", "_system_auto"]
    assert quota()["monthly_held_calls"] == 0


@pytest.mark.parametrize(("limit", "expected"), [(1, 1), (3, 3), (8, 3)])
async def test_preinterpret_limits_actual_attempts_even_on_failures(
    engine, source, monkeypatch, limit, expected
):
    attempts = []

    async def unavailable(prompt, *args, **kwargs):
        attempts.append(json.loads(prompt.rsplit("\n", 1)[1])["symbol"])
        raise provider.ProviderError("provider_unavailable")

    monkeypatch.setattr(futures_auto_engine, "consume_text", unavailable)
    # The repeated evidence is rejected at reservation, so it must not consume a second attempt.
    cards = [example(symbol) for symbol in ("M", "M", "RB", "JM", "EC")]
    assert await futures_auto_engine.preinterpret_due_cards(engine.manager, cards, max_calls=limit) == 0
    assert attempts == ["M", "RB", "JM"][:expected]
    stats = billing_ops.compute_user_usage_summary("_system_auto")["month"]
    assert stats["pending_calls"] == expected and stats["in_flight_calls"] == 0
    assert futures_auto_engine.active_preinterpret_count() == 0


def test_configurable_upstream_placeholder_cannot_quote_a_budget(monkeypatch):
    monkeypatch.setitem(model_routes.config.MODELS["openai"], "model", "synthetic-override")

    def request(actor):
        model_routes.reserve(
            "research",
            actor,
            "override",
            "openai",
            expected_route_version=0,
            input_bytes=100,
            output_limit=100,
        )

    with pytest.raises(HTTPException) as exc:
        request("demo")
    assert exc.value.status_code == 503 and quota()["daily_calls_used"] == 0
    # An uncapped account may still use the slot, but it cannot freeze the display-only estimate.
    request("uncapped")
    with database.get_db() as db:
        row = db.execute(
            "SELECT input_rate, output_rate FROM model_request_budgets WHERE request_id='override'"
        ).fetchone()
    assert tuple(row) == (None, None)


def test_catalog_discovery_guesses_do_not_create_billable_rates(monkeypatch):
    monkeypatch.setattr(billing_ops, "_DYNAMIC_GEMINI_MODEL_IDS", set())
    monkeypatch.setattr(billing_ops, "MODEL_RATE_CARD", billing_ops.MODEL_RATE_CARD.copy())
    with database.get_db() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS radar_discovered_models (
                model_id TEXT, display_name TEXT, input_limit INTEGER, output_limit INTEGER,
                input_usd_per_1m REAL, output_usd_per_1m REAL, updated_at REAL
            );
            INSERT INTO radar_discovered_models
              (model_id,display_name,input_limit,output_limit,input_usd_per_1m,output_usd_per_1m,updated_at)
              VALUES ('gemini-unpriced','Synthetic',10000,1000,0.5,3.0,0);
        """)
    billing_ops.sync_ops_provider_credentials()
    with pytest.raises(HTTPException) as exc:
        model_routes.reserve(
            "research",
            "demo",
            "unpriced",
            "gemini-unpriced",
            expected_route_version=0,
            input_bytes=100,
            output_limit=100,
        )
    assert exc.value.status_code == 503 and quota()["daily_calls_used"] == 0


async def test_native_request_failing_before_first_stream_event_becomes_pending(engine, monkeypatch):
    from test_native_agent_runtime_review import execute

    from server.agent import runtime

    engine.model["_purpose_route"] = {"version": 0}

    def failed(*args, **kwargs):
        raise provider.ProviderError("provider_unavailable")

    monkeypatch.setattr(runtime, "model_stream", failed)
    await execute(engine)
    stats = billing_ops.compute_user_usage_summary(engine.user)["month"]
    assert stats["pending_calls"] == 1 and stats["in_flight_calls"] == 0
    assert stats["cost_usd"] is None and stats["unknown_calls"] == 1
