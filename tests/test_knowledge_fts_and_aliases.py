"""Exercise local alias expansion, searchable claims and advisory-only comparisons."""

import json
import sqlite3

import pytest

from server import config
from server.agent import knowledge as agent_knowledge
from server.database import get_db
from server.market.cache import MarketCache, provider_cache_key
from server.research import knowledge
from server.research.entity_aliases import expand_query_terms
from server.research.ledger import init_research_db


@pytest.fixture
def owners():
    init_research_db()
    with get_db() as db:
        for owner in ("alice", "bob"):
            db.execute("INSERT INTO users(username,password_hash) VALUES(?,?)", [owner, "fixture"])
            db.execute("INSERT INTO conversations(id,username) VALUES(?,?)", [owner + "-conv", owner])


def claim(identifier, entity, *, owner="alice", statement="合成研究", **fields):
    with get_db() as db:
        db.execute(
            "INSERT INTO research_runs VALUES(?,?,?,?,?)",
            [identifier, owner, owner + "-conv", "2026-02-01", json.dumps({"question": "合成研究"})],
        )
        db.execute(
            "INSERT INTO research_revisions VALUES(?,?,?)",
            ["revision-" + identifier, identifier, json.dumps({"thesis": statement + " " + entity})],
        )
        db.execute(
            "INSERT INTO research_claims VALUES(?,?,?)",
            [identifier, identifier, json.dumps({"entities": [entity], "statement": statement, **fields})],
        )


def ids(owner, query, **kwargs):
    return {row["id"] for row in knowledge.search(owner, query=query, **kwargs)["items"]}


def test_aliases_and_fts_recall_in_both_directions_and_respect_owner(owners):
    claim("stock-code", "600519")
    claim("copper-code", "CU0")
    claim("other-stock", "600519", owner="bob")
    knowledge.init_knowledge_db()
    claim("stock-name", "贵州茅台")
    claim("copper-name", "沪铜")

    assert {"600519", "贵州茅台", "茅台"} <= set(expand_query_terms("茅台"))
    assert {"CU", "CU0", "沪铜"} <= set(expand_query_terms("沪铜库存"))
    for query in ("贵州茅台", "600519", "茅台"):
        assert ids("alice", query) == {"stock-code", "stock-name"}
    for query in ("沪铜", "沪铜库存", "CU0", "CU"):
        assert ids("alice", query) == {"copper-code", "copper-name"}

    assert ids("bob", "贵州茅台") == {"other-stock"}
    agent = agent_knowledge.search("alice", "沪铜")
    assert {row["id"] for row in agent["reviewed_claims"]} == {"copper-code", "copper-name"}
    assert {row["run_id"] for row in agent["results"]} == {"copper-code", "copper-name"}
    with get_db() as db:
        db.execute("UPDATE conversations SET deleted_at=1 WHERE id='alice-conv'")
    assert ids("alice", "600519") == set()
    assert agent_knowledge.search("alice", "沪铜")["reviewed_claims"] == []


def test_local_alias_file_reloads_on_change():
    path = config.DATA_DIR / "stock_list_cache.json"
    path.write_text(json.dumps({"rows": [{"code": "601234", "name": "贵州示例"}]}), encoding="utf-8")
    assert "601234" in expand_query_terms("示例")
    replacement = path.with_suffix(".tmp")
    replacement.write_text(json.dumps({"rows": [{"code": "601234", "name": "示例新名称"}]}), encoding="utf-8")
    replacement.replace(path)
    assert "601234" in expand_query_terms("示例新名称")
    assert "601234" not in expand_query_terms("贵州示例")


def test_fts_literals_triggers_and_relevance_pagination(owners):
    claim("reviewed", "样本", statement="PE<15 AND (ROE)")
    if not knowledge.init_knowledge_db():
        pytest.skip("SQLite runtime has no FTS5")
    claim("candidate", "样本", statement="PE<15 AND (ROE)")
    claim("quoted", "其他样本", statement='带双引号 "literal" 的样本')
    claim("secret-match", "样本", statement="PE<15 AND (ROE)", owner="bob")
    with get_db() as db:
        db.execute(
            "INSERT INTO knowledge_reviews VALUES (?,?,?,?,?,?,?,?)",
            ["reviewed", "alice", 1, "reviewed", "fixture", "2099-01-01T00:00:00Z", None, 1],
        )
        assert db.execute("SELECT count(*) FROM research_claims_fts").fetchone()[0] == 4

    first = knowledge.search("alice", query="PE<15 AND (ROE)", limit=1)
    assert [row["id"] for row in first["items"]] == ["reviewed"]
    assert ids("alice", "PE<15 AND (ROE)", before=first["next_cursor"]) == {"candidate"}
    assert ids("alice", '"literal"') == {"quoted"}
    assert ids("alice", "' OR 1=1 --") == set()
    assert agent_knowledge.search("alice", "' OR 1=1 --")["reviewed_claims"] == []
    with get_db() as db:
        db.execute("DELETE FROM research_claims WHERE claim_id='candidate'")
        assert (
            db.execute("SELECT count(*) FROM research_claims_fts WHERE claim_id='candidate'").fetchone()[0]
            == 0
        )
    assert ids("alice", "PE<15 AND (ROE)") == {"reviewed"}


def test_without_fts5_search_uses_parameterized_likes(owners, monkeypatch):
    class SQLiteWithoutFTS:
        def __init__(self, db):
            self.db = db

        def execute(self, sql, params=()):
            if "CREATE VIRTUAL TABLE" in sql:
                raise sqlite3.OperationalError("no such module: fts5")
            return self.db.execute(sql, params)

    from contextlib import contextmanager

    @contextmanager
    def no_fts_db():
        with get_db() as db:
            connection = SQLiteWithoutFTS(db)
            connection.executescript = db.executescript
            yield connection

    claim("stock", "600519")
    claim("foreign", "600519", owner="bob")
    monkeypatch.setattr(knowledge, "get_db", no_fts_db)
    assert knowledge.init_knowledge_db() is False
    assert ids("alice", "贵州茅台") == {"stock"}
    assert ids("alice", "' OR 1=1 --") == set()


def test_advisories_use_only_cached_public_values_and_keep_ledger_intact(owners, monkeypatch):
    claim("stop", "贵州茅台", metric="stop_price", value="100", currency="CNY")
    monkeypatch.setattr(config, "MARKET_PROVIDERS", ["fixture"])
    before = knowledge.search("alice", query="600519")["items"][0]
    assert before["market_drift_advisory"] is None
    with get_db() as db:
        original = db.execute("SELECT payload FROM research_claims WHERE claim_id='stop'").fetchone()[0]

    key = provider_cache_key("quote", "fixture", "600519")
    MarketCache().set(key, {"price": 95.0, "timestamp": 1}, ttl=-1)
    [row] = knowledge.search("alice", query="茅台")["items"]
    assert row["market_drift_advisory"] == {
        "observed_value": 95.0,
        "recorded_value": 100.0,
        "drift_pct": -5.0,
        "threshold_breached": True,
        "advisory_only": True,
    }
    assert row["state"] == before["state"] == "candidate"
    with get_db() as db:
        assert (
            db.execute("SELECT payload FROM research_claims WHERE claim_id='stop'").fetchone()[0] == original
        )

    assert (
        knowledge.evaluate_claim_observation_drift(
            {"metric": "target_price", "value": 100}, {"price": 99, "suspect_tick": True}
        )
        is None
    )
    pe = knowledge.evaluate_claim_observation_drift({"metric": "pe_ttm", "value": 20}, {"pe_ttm": 24})
    assert pe["drift_pct"] == 20 and not pe["threshold_breached"]
