"""DOU-50 tests: dual SQLite core/market_cache split, overseas radar backoff, and module split."""

from __future__ import annotations

import time

from server import circle_intel, database, event_radar, private_agent, radar_sources, watchman
from server.market import state_ownership
from server.market.cache import MarketCache


def test_market_cache_and_ownership_live_in_separate_cache_db(tmp_path, monkeypatch):
    core_path = tmp_path / "core.db"
    cache_path = tmp_path / "market_cache.db"
    monkeypatch.setattr(database, "DB_PATH", core_path)
    monkeypatch.setattr(database, "CACHE_DB_PATH", cache_path)
    database.reset_connection()
    database.init_db()

    with database.get_db() as core_db:
        core_tables = {
            row["name"]
            for row in core_db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert "users" in core_tables
    assert "market_cache" not in core_tables
    assert "stock_ownership_cache" not in core_tables

    cache = MarketCache(max_stale_seconds=60)
    cache.set("k:split:1", {"price": 12.5}, ttl=60)
    assert cache.get("k:split:1")[0] == {"price": 12.5}

    now = int(time.time())
    state_ownership._remember_ownership(
        {
            "symbol": "600519",
            "name": "贵州茅台",
            "ownership_tier": "local_sasac",
            "classification_basis": "贵州省国资委",
            "actual_controller": "贵州省国资委",
            "top_holder_name": "茅台集团",
            "top_holder_ratio": 54.0,
            "report_date": "2026-09-30",
            "source_url": "https://vip.stock.finance.sina.com.cn/",
            "fetched_at": now,
            "expires_at": now + 3600,
        }
    )

    with database.get_cache_db() as cdb:
        assert cdb.execute("SELECT COUNT(*) FROM market_cache WHERE cache_key='k:split:1'").fetchone()[0] == 1
        assert (
            cdb.execute("SELECT ownership_tier FROM stock_ownership_cache WHERE symbol='600519'").fetchone()[
                0
            ]
            == "local_sasac"
        )
    database.reset_connection()


def test_overseas_radar_backoff_skips_cooldown_and_recovers(monkeypatch):
    event_radar.reset_overseas_feed_cache_for_tests()
    calls: dict[str, int] = {"sec": 0}
    now_box = [10_000.0]

    monkeypatch.setattr(
        event_radar, "_fetch_json_public", lambda url, **_: {"errno": 0, "data": {"roll_data": []}}
    )
    monkeypatch.setattr(event_radar, "fetch_cross_market_tape", lambda **_: [])
    monkeypatch.setattr(event_radar, "_maybe_run_scheduled_briefing", lambda: None)
    monkeypatch.setattr(event_radar, "_auto_enrich_fresh_alerts", lambda *_: None)
    monkeypatch.setattr(event_radar.time, "time", lambda: now_box[0])

    sec_fail = [True]

    def fake_bytes(url, **_kwargs):
        if url == event_radar._SEC_8K_ATOM_URL:
            calls["sec"] += 1
            return None if sec_fail[0] else b"<feed xmlns='http://www.w3.org/2005/Atom'></feed>"
        return b"<rss><channel></channel></rss>"

    monkeypatch.setattr(event_radar, "_fetch_bytes_public", fake_bytes)

    diag_calls = []
    monkeypatch.setattr(
        event_radar.background_monitor,
        "record_streak_failure",
        lambda key, **kw: diag_calls.append((key, kw.get("kind"))),
    )
    monkeypatch.setattr(
        event_radar.background_monitor,
        "record_streak_success",
        lambda key: None,
    )

    # First 3 polls execute and reach backoff threshold (streak=3 -> 120s cooldown)
    for i in range(3):
        now_box[0] = 10_000.0 + i * 10.0
        res = event_radar.poll_once()
        assert "sec8k" in res["sources_failed"]
        assert res["sources_backoff"] == []

    assert calls["sec"] == 3
    assert diag_calls.count(("radar_source:sec8k", "server_radar_source_degraded")) == 3

    # Poll inside cooldown skips SEC network call and suppresses failure diagnostic spam
    now_box[0] = 10_050.0
    res_cool = event_radar.poll_once()
    assert calls["sec"] == 3
    assert res_cool["sources_backoff"] == ["sec8k"]
    assert "sec8k" not in res_cool["sources_failed"]
    assert diag_calls.count(("radar_source:sec8k", "server_radar_source_degraded")) == 3

    # Advance past 120s cooldown and recover
    now_box[0] = 10_150.0
    sec_fail[0] = False
    res_recover = event_radar.poll_once()
    assert calls["sec"] == 4
    assert "sec8k" in res_recover["sources_ok"]
    assert res_recover["sources_backoff"] == []
    snap = radar_sources.get_source_backoff_snapshot(now_ts=now_box[0])
    assert "sec8k" not in snap


def test_private_agent_facade_exports_circle_and_watchman():
    assert private_agent.intel_router is circle_intel.intel_router
    assert private_agent.private_router is watchman.private_router
    assert private_agent.private_admin_router is circle_intel.private_admin_router
    assert private_agent.submit_circle_intel is circle_intel.submit_circle_intel
    assert private_agent.evaluate_watchman_once is watchman.evaluate_watchman_once
    assert circle_intel.private_admin_router.tags == ["admin-ingest"]
