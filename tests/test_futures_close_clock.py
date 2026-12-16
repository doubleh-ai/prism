"""Exercise collection time, caching and immutable daily reviews using isolated price data."""

import json
import time
from datetime import datetime

import pytest
from fastapi import HTTPException

from server import database, futures, journal_hub
from server import futures_auto_engine as auto
from server import futures_journal as journal
from server.futures_generic_research import GenericOntologyEngine
from server.work_lifecycle import Manager


def at(d, hour=16, second=0):
    return datetime(2026, 12, d, hour, 0, second, tzinfo=journal.SHANGHAI)


def prices(symbol, when, value):
    rows = [
        [at(d).date().isoformat(), 100, 103, 98, p, 1000, 1000, 0] for d, p in [(8, 100), (when.day, value)]
    ]
    bars = futures.parse_bars(json.dumps(rows).encode(), when.date(), window=1300)
    return futures.analyze(symbol, bars, when.isoformat())


async def test_all_daily_engines_confirm_both_closes_from_cache(monkeypatch):
    cache = {}
    monkeypatch.setattr(futures, "_cache", cache)
    for sym, rules in journal.RULES.items():
        engine = rules[max(rules)]
        if not isinstance(engine, GenericOntologyEngine):
            continue

        def put(t, v):
            cache[sym, True] = (time.monotonic(), {**prices(sym, t, v), "cache_ttl_seconds": 300})

        put(at(9, 11), 101)
        intraday = await engine.analyze("收盘", at(9))
        assert not intraday["choices"] and "101" in intraday["explanation"]
        for base, target, result in [(99, 100, "supported"), (100, 99, "contradicted")]:
            put(at(9), base)
            choice = (await engine.analyze("收盘", at(9)))["choices"][0]
            assert choice["baseline"]["collected_at"] == at(9).isoformat()
            put(at(14).replace(hour=15, minute=59, second=59), 101)
            assert (await engine.review(choice, at(14)))["status"] == "pending"
            put(at(14), target)
            assert (await engine.review(choice, at(14)))["status"] == result


async def test_only_observed_timestamp_can_prove_a_close(monkeypatch):
    engine = journal.RULES["CU"][2]
    row = prices("CU", at(9), 99)

    async def read(*args, **kw):
        return row

    monkeypatch.setattr(futures, "snapshot", read)
    row["collected_at"] = "2026-12-09T08:00:00Z"
    choice = (await engine.analyze("收盘", at(9)))["choices"][0]
    for date in [None, "", "bad", "2026-12-09T16:00:00", "2026-12-09T07:59:59Z", at(9, 16, 1).isoformat()]:
        row["collected_at"] = date
        assert not (await engine.analyze("收盘", at(9)))["choices"]
    for bad in [
        {"symbol": "AU"},
        {"series_symbol": "AU0"},
        {"source": {}},
        {"data_as_of": "2026-12-08"},
        {"latest": {"date": "2026-12-09", "close": 102}},
    ]:
        row = {**prices("CU", at(9), 99), **bad}
        assert not (await engine.analyze("收盘", at(9)))["choices"]
    row = prices("CU", at(14), 100)
    for date in [None, True, "2026-12-14T16:00:00", at(14, 16, 1).isoformat()]:
        row["collected_at"] = date
        assert (await engine.review(choice, at(14)))["status"] == "pending"
    for day in (9, 15):
        row = prices("CU", at(14), 100)
        row["latest"] = {"date": at(day).date().isoformat(), "close": 100}
        row["data_as_of"] = row["latest"]["date"]
        assert (await engine.review(choice, at(14)))["status"] == "pending"
    row = prices("CU", at(14), 100)
    row["collected_at"] = at(15).isoformat()
    assert (await engine.review(choice, at(15)))["status"] == "supported"


async def test_live_clock_and_legacy_rows_do_not_block_first_valid_review(test_user, monkeypatch):
    now = at(9)

    async def read(symbol, **kw):
        nonlocal now
        now = at(now.day, 16, 1)
        return prices(symbol, now, 99 if now.day == 9 else 101)

    monkeypatch.setattr(journal, "_now", lambda: now)
    monkeypatch.setattr(futures, "snapshot", read)
    monkeypatch.setattr(auto, "_reconcile_cursor", ("", "", ""))
    doc = await journal.research(journal.ResearchRequest(question="沪铜收盘"), "testuser", "CU")
    assert doc["as_of"] == now.isoformat()
    payload = journal.SaveJudgment(analysis_id=doc["analysis_id"], choice_id="close_up")
    saved = await journal.save_judgment(payload, "testuser", "CU")
    doc["choices"][0]["baseline"].pop("collected_at")
    with database.get_db() as db:
        for idx in range(25):
            doc["rule_version"] = idx % 2 + 1
            if idx:
                doc["choices"][0]["baseline"]["collected_at"] = [
                    "",
                    None,
                    at(9, 11).isoformat(),
                    "2026-12-09T16:00:00",
                ][idx % 4]
            db.execute(
                """INSERT INTO futures_research_journal(id,username,symbol,session,as_of,snapshot_json,choice_id,saved_at,expires_at)
                VALUES (?,'testuser','CU','current',?,?,?,?,?)""",
                (
                    f"000-old-{idx}",
                    doc["as_of"],
                    json.dumps(doc),
                    "close_up" if idx else None,
                    at(9).isoformat() if idx else None,
                    None if idx else int(now.timestamp()) + 60,
                ),
            )
    with pytest.raises(HTTPException) as exc:
        await journal.save_judgment(payload.model_copy(update={"analysis_id": "000-old-0"}), "testuser", "CU")
    assert exc.value.status_code == 410
    now = at(14)
    assert (await journal.review_judgment("000-old-1", "testuser", "CU"))["status"] == "unverifiable"
    assert await auto.reconcile_pending_judgments(Manager(), now=now, limit=1) == 0
    assert await auto.reconcile_pending_judgments(Manager(), now=now, limit=1) == 1
    with database.get_db() as db:
        stats, rows = journal_hub.collect_user_journal_in_tx(db, "testuser")
        assert stats["unverifiable"] == 24 and stats["supported"] == 1 and stats["win_rate_pct"] == 100
        assert (
            db.execute(
                "SELECT COUNT(*) FROM futures_research_journal WHERE review_json IS NOT NULL"
            ).fetchone()[0]
            == 1
        )
        assert db.execute("SELECT judgment_id FROM futures_auto_reconcile_log").fetchone()[0] == saved["id"]
    assert (await journal.review_judgment(saved["id"], "testuser", "CU"))["status"] == "supported"
