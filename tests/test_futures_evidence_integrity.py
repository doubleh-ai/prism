"""Cross-check the evidence actually displayed, saved and reconciled by the futures workspace."""

import asyncio
import json
from datetime import date, datetime, timedelta
from html import unescape

import pytest

from server import (
    database,
    futures,
    futures_auto_engine,
    futures_basis,
    futures_fundamental_research,
    futures_inventory,
    futures_journal,
    futures_ontology,
    futures_spread,
    futures_workspace,
)
from server import (
    futures_generic_research as generic,
)
from server.work_lifecycle import Manager


def at(day, hour=18):
    return datetime(2026, 12, day, hour, tzinfo=generic.SHANGHAI)


def series(symbol, values):
    bars = [{"date": at(day).date().isoformat(), "close": value} for day, value in values]
    return {
        "symbol": symbol,
        "series_type": "continuous",
        "series_symbol": symbol + "0",
        "collected_at": at(values[-1][0], 16).isoformat(),
        "data_as_of": bars[-1]["date"],
        "series_status": "collected",
        "bars": bars,
        "latest": bars[-1],
        "source": {"name": symbol, "url": f"https://example.com/{symbol}"},
    }


async def test_visible_presets_obey_instrument_coverage(client, auth_cookies):
    for symbol in futures_workspace.UNIVERSE.keys() - futures_journal.REPLAY_WINDOWS.keys():
        labels = {label for label, _ in generic.presets(symbol)}
        assert ("仓单变化" in labels) == (symbol in futures_inventory.COVERED)
        assert ("期限结构" in labels) == (symbol in futures.futures_parameters.PRODUCTS)
        assert ("期现基差" in labels) == (
            symbol in futures_basis.BASIS_PRODUCTS and symbol not in {"FG", "LH", "JD"}
        )
        assert symbol in futures._QUOTE_UNITS
    for symbol in ("AU", "IF", "AP"):
        page = await client.get("/futures", params={"symbol": symbol}, cookies=auth_cookies)
        assert page.status_code == 200
        data = unescape(page.text.split('data-presets="', 1)[1].split('"', 1)[0])
        assert json.loads(data) == [list(pair) for pair in generic.presets(symbol)]


async def test_gold_ratio_reads_both_dated_legs_inventory_reads_no_quotes(monkeypatch):
    reads = []
    ag_day = [9]

    async def prices(symbol, *, workspace):
        reads.append(symbol)
        return series(symbol, [(9, 580)] if symbol == "AU" else [(ag_day[0], 7250)])

    async def inventory(symbol):
        reads.append("inventory")
        return {"status": "collected", "data_as_of": "2026-12-09", "unit": "千克", "change": 0, "quantity": 0}

    monkeypatch.setattr(futures, "snapshot", prices)
    monkeypatch.setattr(futures_inventory, "snapshot", inventory)
    engine = generic.for_symbol("AU")
    ratio = await engine.analyze("当前沪金银比处于近5年偏高还是偏低区间？", at(9))
    assert (
        ratio["status"] == "available"
        and "80.0 倍" in ratio["explanation"]
        and "暂无历史分位" in ratio["explanation"]
    )
    assert {r["source_name"] for r in ratio["evidence"]} == {"AU", "AG"}
    assert ratio["choices"] == [] and reads == ["AU", "AG"]
    ag_day[0] = 8
    assert (await engine.analyze("金银比", at(9)))["status"] == "unavailable"
    reads.clear()
    inv = await engine.analyze("最近披露的仓单增减如何？", at(9))
    assert reads == ["inventory"] and inv["evidence"][0]["data_date"] == "2026-12-09"
    assert inv["choices"][0]["baseline"]["value"] == 0
    assert [c["id"] for c in inv["choices"]] == ["inventory_down"]
    assert (await engine.analyze("最新仓单", at(15)))["status"] == "stale"
    assert (await engine.analyze("天气怎样？", at(9)))["status"] == "unsupported"


async def test_spread_is_a_dated_settlement_not_spot_basis(monkeypatch):
    async def prices(symbol, *, workspace):
        return series(symbol, [(9, 100)])

    async def spread(symbol, day):
        assert symbol == "CU" and day == "2026-12-09"
        return {
            "status": "collected",
            "data_as_of": day,
            "near_contract": "CU2701",
            "far_contract": "CU2705",
            "near_settlement": 100,
            "far_settlement": 95,
            "far_minus_near": -5,
            "quote_unit": "元/吨",
        }

    monkeypatch.setattr(futures, "snapshot", prices)
    monkeypatch.setattr(futures_spread, "spread", spread)
    result = await generic.for_symbol("CU").analyze("近远月结算价差是多少？", at(9))
    assert (
        result["headline"] == "远月贴水"
        and "CU2701" in result["explanation"]
        and "-5" in result["explanation"]
    )
    assert result["choices"] == []


@pytest.mark.parametrize("version", [generic.RULE_VERSION, generic.LEGACY_VERSION])
async def test_late_replay_uses_first_eligible_day_without_lookahead(monkeypatch, version):
    values = [(9, 100)]

    async def prices(symbol, *, workspace):
        return series(symbol, values[:2] if len(values) > 2 and cutoff_day == 14 else values)

    cutoff_day = 14
    monkeypatch.setattr(futures, "snapshot", prices)
    engine = generic.for_symbol("AU")
    choice = (await engine.analyze("收盘", at(9)))["choices"][0]
    choice["baseline"]["version"] = version
    choice["tracking_started_at"] = at(9).isoformat()
    values.extend([(14, 101), (15, 99)])
    assert (await engine.review(choice, at(14, 10)))["status"] == "pending"
    for day in (14, 15):
        cutoff_day = day
        result = await engine.review(choice, at(day))
        assert result["status"] == "supported" and result["evidence"][0]["data_date"] == "2026-12-14"
    values[:] = [(15, 99)]
    assert (await engine.review(choice, at(15)))["status"] == "pending"
    assert (await engine.review({**choice, "tracking_started_at": at(14).isoformat()}, at(15)))[
        "status"
    ] == "unverifiable"
    for key, value in (("target", "2026-12-15"), ("unit", "元/吨"), ("symbol", "AG")):
        wrong = {**choice, "baseline": {**choice["baseline"], key: value}}
        assert (await engine.review(wrong, at(15)))["status"] == "unverifiable"


@pytest.mark.parametrize("version", [generic.RULE_VERSION, generic.LEGACY_VERSION])
async def test_missing_close_requires_exact_backfill_and_consistent_source(monkeypatch, version):
    snap = series("AU", [(9, 100)])

    async def prices(symbol, *, workspace):
        if snap is None:
            raise TimeoutError
        return snap

    monkeypatch.setattr(futures, "snapshot", prices)
    engine = generic.for_symbol("AU")
    choice = (await engine.analyze("收盘", at(9)))["choices"][0]
    choice["baseline"]["version"] = version
    for values in (
        [(9, 100), (16, 102)],
        [(9, 100), (14, 99), (14, 101)],
        [(9, 100), (14, 101), (14, 99)],
        *([(9, 100), (14, bad), (16, 102)] for bad in (0, -1, None, True, float("nan"), float("inf"))),
    ):
        snap = series("AU", values)
        result = await engine.review(choice, at(16))
        assert result["status"] == "pending" and result["evidence"] == []
        assert "2026-12-14" in result["explanation"]
    snap = series("AU", [(16, 102)])
    assert "覆盖" in (await engine.review(choice, at(16)))["explanation"]
    complete = series("AU", [(9, 100), (14, 99), (14, 99), (16, 102)])
    snap = None
    assert "尚未采集" in (await engine.review(choice, at(16)))["explanation"]
    for change in (
        {"series_status": "unavailable"},
        {"source": {}},
        {"source": {"url": "unknown"}},
        {"source": {"url": "https://example.com/AU", "status": "unavailable"}},
        {"bars": 1},
        {"symbol": "AG"},
        {"series_symbol": "AU2701"},
        {"latest": {"date": "2026-12-14", "close": 101}},
    ):
        snap = {**complete, **change}
        assert (await engine.review(choice, at(16)))["status"] == "pending"
    snap = complete
    result = await engine.review(choice, at(16))
    assert result["status"] == "contradicted"
    assert result["evidence"][0]["data_date"] == "2026-12-14"


@pytest.mark.parametrize("opening", [7, 8])
async def test_weekend_waits_for_monday_close_in_shanghai(monkeypatch, opening):
    values = [(opening, 100)]

    async def prices(symbol, *, workspace):
        return series(symbol, values)

    monkeypatch.setattr(futures, "snapshot", prices)
    engine = generic.for_symbol("AU")
    choice = (await engine.analyze("收盘", at(opening)))["choices"][0]
    values.append((14, 101))
    for cutoff in (at(13), datetime.fromisoformat("2026-12-14T07:59:59+00:00")):
        result = await engine.review(choice, cutoff)
        assert result["status"] == "pending" and "2026-12-14" in result["explanation"]
    result = await engine.review(choice, datetime.fromisoformat("2026-12-14T08:00:00+00:00"))
    assert result["status"] == "supported" and result["evidence"][0]["data_date"] == "2026-12-14"


@pytest.mark.parametrize("auto_first", [False, True])
async def test_gap_then_concurrent_review_seals_only_once(client, auth_cookies, monkeypatch, auto_first):
    now = at(9)
    values = [(9, 100)]
    entered, resume = asyncio.Event(), asyncio.Event()
    pause_next = False

    async def prices(symbol, *, workspace):
        nonlocal pause_next
        if pause_next:
            pause_next = False
            entered.set()
            await resume.wait()
        return series(symbol, values)

    monkeypatch.setattr(futures, "snapshot", prices)
    monkeypatch.setattr(futures_journal, "_now", lambda: now)
    base = "/api/futures/CU/"
    question = {"session": "current", "question": "沪铜收盘趋势"}
    doc = (await client.post(base + "research", json=question, cookies=auth_cookies)).json()
    payload = {"analysis_id": doc["analysis_id"], "choice_id": "close_up"}
    jid = (await client.post(base + "judgments", json=payload, cookies=auth_cookies)).json()["id"]

    async def manual():
        return (await client.get(f"{base}judgments/{jid}/review", cookies=auth_cookies)).json()

    async def automatic():
        return await futures_auto_engine.reconcile_pending_judgments(Manager(), now=now)

    def stored():
        with database.get_db() as db:
            row = db.execute("SELECT review_json FROM futures_research_journal WHERE id=?", (jid,)).fetchone()
            logs = db.execute(
                "SELECT status FROM futures_auto_reconcile_log WHERE judgment_id=?", (jid,)
            ).fetchall()
        return json.loads(row[0]) if row[0] else None, [r[0] for r in logs]

    now = at(15)
    values.append((15, 102))
    assert (await manual())["status"] == "pending"
    assert await automatic() == 0
    assert stored() == (None, [])

    values.insert(1, (14, 99))
    pause_next = True
    # Hold one reader in the source until the other has committed.
    slow = asyncio.create_task(manual() if auto_first else automatic())
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        winner = await automatic() if auto_first else await manual()
    finally:
        resume.set()
    loser = await slow
    result, logs = stored()
    assert result["status"] == "contradicted" and result["evidence"][0]["data_date"] == "2026-12-14"
    assert logs == (["contradicted"] if auto_first else [])
    assert (winner, loser) == ((1, result) if auto_first else (result, 0))
    values[1] = (14, 110)
    assert await automatic() == 0 and await manual() == result
    assert stored() == (result, logs)


async def test_warehouse_requires_same_unit_and_earliest_report(monkeypatch):
    calls = []
    candidate = {"unit": "手", "quantity": 8}
    missing = ["source_timeout"]

    async def inventory(symbol, observed=None):
        calls.append(observed)
        if observed == "2026-12-14":
            return {"status": "inventory_unavailable", "error_code": missing[0]}
        return {
            "status": "collected",
            "data_as_of": observed or "2026-12-09",
            "segment": "铜",
            "basis": "仓库",
            **(candidate if observed else {"unit": "吨", "quantity": 10}),
        }

    monkeypatch.setattr(futures_inventory, "snapshot", inventory)
    engine = generic.for_symbol("CU")
    choice = (await engine.analyze("仓单", at(9)))["choices"][0]
    assert (await engine.review(choice, at(15)))["status"] == "pending"
    assert calls == [None, "2026-12-14"]
    missing[0] = "report_not_found"
    assert (await engine.review(choice, at(15)))["status"] == "unverifiable"
    candidate["unit"] = "吨"
    assert (await engine.review(choice, at(15)))["status"] == "supported"
    candidate["segment"] = "其他"
    assert (await engine.review(choice, at(15)))["status"] == "unverifiable"


async def test_pending_batches_skip_future_targets_and_rotate(monkeypatch, test_user):
    monkeypatch.setattr(futures_auto_engine, "_reconcile_cursor", ("", "", ""))

    async def review(choice, cutoff):
        assert choice["baseline"]["target"] <= "2026-12-15"
        return {"status": "pending" if choice["id"] == "wait" else "supported"}

    for symbol in ("JM", "RB"):
        monkeypatch.setattr(futures_journal.RULES[symbol][1], "review", review)
    with database.get_db() as db:
        for idx in range(26):
            name = "wait" if idx < 25 else "test"
            target = "2026-12-20" if idx < 24 else "2026-12-14"
            doc = json.dumps({"choices": [{"id": name, "baseline": {"target": target}}]})
            table = "jm_research_journal" if idx < 25 else "futures_research_journal"
            extra = "" if idx < 25 else ",symbol"
            rb = "" if idx < 25 else ",'RB'"
            db.execute(
                f"""INSERT INTO {table}(id,username,session,as_of,snapshot_json,choice_id,saved_at{extra})
               VALUES (?,'testuser','current',?,?,?,?{rb})""",
                (f"{idx:032d}", at(9).isoformat(), doc, name, (at(9) + timedelta(minutes=idx)).isoformat()),
            )
    assert await futures_auto_engine.reconcile_pending_judgments(Manager(), now=at(15), limit=1) == 0
    assert await futures_auto_engine.reconcile_pending_judgments(Manager(), now=at(15), limit=1) == 1


def test_roll_badge_and_stale_basis_are_consistent():
    today = date(2026, 12, 15)
    bars = [
        {
            "date": (today - timedelta(days=23 - i)).isoformat(),
            "open": 100,
            "close": 100,
            "open_interest": 500,
        }
        for i in range(24)
    ]
    bars[-1]["open"] = 105

    def badge(card=None):
        return futures_workspace._pick_tile_signal("AU", bars, {}, card, today=today)[0]

    assert badge() == "开盘跳空"
    assert not futures.compute_roll_adjusted_metrics(bars)["roll_event_detected"]
    bars[-1]["open_interest"] = 200
    assert badge() == "疑似换月"
    assert futures.compute_roll_adjusted_metrics(bars)["roll_event_detected"]
    bars[-1]["open"] = 100
    card = {"basis": {"status": "collected", "values": {"basis_rate_pct": 3}, "data_as_of": "2026-12-09"}}
    assert futures_workspace._basis_preview("AU", card, today)["status"] == "stale"
    assert badge(card) is None
    card["basis"]["data_as_of"] = today.isoformat()
    assert "升水" in badge(card)


def test_synthesis_excludes_stale_changes_and_rejects_mismatched_cache(monkeypatch):
    module = futures_fundamental_research
    monkeypatch.setattr(module, "_TABLE_READY", False)
    card = {
        "symbol": "AU",
        "generated_at": at(15).isoformat(),
        "basis": {
            "data_as_of": "2026-12-09",
            "status": "collected",
            "values": {"basis": 20, "basis_rate_pct": 3},
        },
        "research_brief": {"fundamentals": {"rows": [{"stale": True, "label": "历史库存", "change": -999}]}},
    }
    baseline, blob, digest = module._research_packet("AU", card)
    assert "历史库存" not in blob and "basis_rate_pct" not in blob
    assert "升水" not in futures_ontology.build_causal_narrative(card)["headline"]
    module._store_ai_research("AU", digest, "synthetic", {"core_contradiction": "stored"})
    assert module.build_fundamental_research("AU", card)["ai_deep"]["core_contradiction"] == "stored"
    card["basis"]["data_as_of"] = "2026-12-15"
    assert module.build_fundamental_research("AU", card)["ai_deep"] is None
    _, _, new_digest = module._research_packet("AU", card)
    card["basis"]["values"]["basis"] = 10
    assert new_digest != module._research_packet("AU", card)[2]


def test_undated_basis_is_visible_but_does_not_drive_headline():
    from server.futures_ontology import build_causal_narrative

    card = {
        "symbol": "AU",
        "name": "黄金",
        "generated_at": "2026-11-27T12:00:00+08:00",
        "market": {"status": "collected", "data_as_of": "2026-11-27", "values": {"close": 767.62}},
        "basis": {"status": "collected", "values": {"basis": -0.55, "quote_unit": "元/克"}},
    }
    for day in (None, "2026-10-01", "2026-12-30"):
        card["basis"]["data_as_of"] = day
        assert "期货升水" not in build_causal_narrative(card)["headline"]
        assert card["basis"]["values"]["basis"] == -0.55
    card["basis"]["data_as_of"] = "2026-11-27"
    assert "期货升水" in build_causal_narrative(card)["headline"]
