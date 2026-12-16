"""Isolated copper research and review through the account-owned journal."""

from datetime import date, datetime

import pytest

from server import (
    exchange_futures,
    futures,
    futures_auto_engine,
    futures_basis,
    futures_generic_research,
    futures_institutional_views,
    futures_inventory,
    futures_journal,
    futures_parameters,
    futures_spread,
)
from server.work_lifecycle import Manager

API = "/api/futures/CU/"


def stamp(day, hour=18):
    return datetime.fromisoformat(f"2026-12-{day:02d}T{hour:02d}:00:00+08:00")


@pytest.fixture
def feed(monkeypatch):
    data = {
        "now": stamp(9),
        "market": {},
        "basis": {},
        "spread": {},
        "inventory": {},
        "views": [],
        "calls": [],
    }

    def row(key, observed=None):
        data["calls"].append(key)
        day = observed or data["now"].date().isoformat()
        period = date.fromisoformat(day)
        url = {
            "market": "https://finance.sina.com.cn/futures/quotes/CU0.shtml",
            "basis": futures_basis.page_url(period),
            "spread": exchange_futures.report_url("CU", period),
            "inventory": futures_inventory.shfe_report_url(period),
        }[key]
        return {
            "symbol": "CU",
            "status": "collected",
            "data_as_of": day,
            "collected_at": day + "T16:00:00+08:00",
            "source": {"name": key, "url": url, "kind": key},
        }

    async def market(symbol, *, workspace):
        assert symbol == "CU" and workspace
        obs = row("market")
        return {
            **obs,
            "series_status": "collected",
            "series_symbol": "CU0",
            "series_type": "continuous",
            "latest": {"date": obs["data_as_of"], "close": 74000},
            "workspace_technicals": {"ema20": 73800, "ema60": 73600},
            "positioning": {"open_interest": 68000, "open_interest_change": 0},
            **data["market"],
        }

    async def inventory(symbol, observed=None):
        obs = row("inventory", observed)
        obs["retrieved_at"] = obs.pop("collected_at")
        return {
            **obs,
            "segment": "铜",
            "basis": "总计",
            "quantity": 1800,
            "unit": "吨",
            "change": -80,
            **data["inventory"],
        }

    async def basis(symbol, observed=None):
        data["observed"] = observed
        return {
            **row("basis", observed),
            "spot_price": 74100,
            "futures_price": 74000,
            "basis": 100,
            "source_published_basis": data["basis"].get("basis", 100),
            "futures_contract": "2701",
            "quote_unit": "元/吨",
            **data["basis"],
        }

    async def spread(symbol, day):
        data["requested"] = day
        obs = row("spread", day)
        period = date.fromisoformat(day)
        patch = data["spread"]
        months = [
            {
                "contract": patch.get("near_contract", "cu2701"),
                "settlement": patch.get("near_settlement", 74000),
            },
            {"contract": "cu2702", "settlement": 74010},
            {
                "contract": patch.get("far_contract", "cu2705"),
                "settlement": patch.get("far_settlement", 74020),
            },
        ]
        return {
            **obs,
            "contract_months": {
                "status": "collected",
                "data_as_of": day,
                "source_url": futures_parameters.report_url("contract_dates", period),
                "months": months,
            },
            "settlement_report": {
                "status": "collected",
                "data_as_of": day,
                "source_url": obs["source"]["url"],
            },
            "pair_selection": futures_spread.PAIR_SELECTION,
            "quote_unit": "元/吨",
            "near_contract": "cu2701",
            "far_contract": "cu2705",
            "near_settlement": 74000,
            "far_settlement": 74020,
            "far_minus_near": 20,
            **data["spread"],
        }

    monkeypatch.setattr(futures_journal, "_now", lambda: data["now"])
    monkeypatch.setattr(futures, "snapshot", market)
    monkeypatch.setattr(futures_inventory, "snapshot", inventory)
    monkeypatch.setattr(futures_basis, "snapshot", basis)
    monkeypatch.setattr(futures_spread, "spread", spread)
    monkeypatch.setattr(
        futures_institutional_views, "views", lambda s, now: {"status": "available", "items": data["views"]}
    )
    return data


async def research(client, cookies, question="沪铜基差和月差如何？"):
    reply = await client.post(API + "research", cookies=cookies, json={"question": question})
    assert reply.status_code == 200
    return reply.json()


async def test_basis_and_spread_have_distinct_evidence_and_a_shared_frozen_rule(client, auth_cookies, feed):
    doc = await research(client, auth_cookies)
    assert [s["key"] for s in doc["sections"]] == ["basis", "spread"]
    assert [e["source_name"] for e in doc["evidence"]] == ["basis", "spread"]
    assert "现货" in doc["explanation"] and "远月" in doc["explanation"] and doc["conflicts"]
    assert [c["id"] for c in doc["choices"]] == ["near_strength", "near_weakness"]
    payload = {"analysis_id": doc["analysis_id"], "choice_id": "near_strength"}
    assert (
        await client.post("/api/futures/AL/judgments", cookies=auth_cookies, json=payload)
    ).status_code == 404
    res = await client.post(API + "judgments", cookies=auth_cookies, json=payload)
    assert res.status_code == 200
    saved = res.json()
    base = saved["baseline"]
    assert (base["period"], base["target"], base["unit"], base["value"], base["spread"]) == (
        "2026-12-09",
        "2026-12-14",
        "元/吨",
        100,
        20,
    )
    assert (base["futures_contract"], base["near_contract"], base["far_contract"]) == (
        "CU2701",
        "CU2701",
        "CU2705",
    )
    assert base["direction"] == payload["choice_id"]
    assert saved["sections"] == doc["sections"] and saved["conflicts"] == doc["conflicts"]
    assert (
        await client.post(
            API + "judgments", cookies=auth_cookies, json={**payload, "choice_id": "near_weakness"}
        )
    ).status_code == 409
    path = API + "judgments/" + saved["id"] + "/review"
    feed["calls"].clear()
    feed["now"] = stamp(14, 15)
    assert (await client.get(path, cookies=auth_cookies)).json()["status"] == "pending" and not feed["calls"]
    feed.update(
        now=stamp(14),
        basis={"spot_price": 74120, "basis": 120},
        spread={"far_settlement": 73980, "far_minus_near": -20},
    )
    reviewed = (await client.get(path, cookies=auth_cookies)).json()
    assert feed["observed"] == feed["requested"] == base["target"]
    assert reviewed["status"] == "supported" and len(reviewed["evidence"]) == 2
    assert set(feed["calls"]) == {"basis", "spread"}
    feed["calls"].clear()
    feed["now"] = stamp(17)
    assert (await client.get(path, cookies=auth_cookies)).json() == reviewed and not feed["calls"]
    listed = (await client.get(API + "judgments?include_review=true", cookies=auth_cookies)).json()["items"][
        0
    ]
    assert listed["baseline"] == base and listed["auto_review"] == reviewed


async def test_seven_sections_no_inferred_capital_or_views(client, auth_cookies, feed):
    item = dict(
        institution="研报甲",
        url="https://example.com/report",
        published_on="2026-12-08",
        horizon="短期",
        summary="需求回升",
        stance="bullish",
        condition="库存下降",
    )
    feed["views"] = [item, {**item, "institution": "未来乙", "published_on": "2026-12-10"}]
    doc = await research(client, auth_cookies, "沪铜行情、仓单、基差和月差，技术面、资金净流入和机构观点呢？")
    sections = {s["key"]: s for s in doc["sections"]}
    assert set(sections) == {
        "price",
        "inventory",
        "basis",
        "spread",
        "technical",
        "positioning",
        "institutions",
    }
    assert all(s["status"] == "available" and s["evidence"][0]["source_url"] for s in sections.values())
    assert feed["calls"].count("market") == 1
    assert "偏多" in sections["technical"]["text"]
    assert "0 手" in sections["positioning"]["text"] and any("净流入" in gap for gap in doc["gaps"])
    assert "研报甲" in doc["explanation"] and "短期" in doc["explanation"] and "未来乙" not in str(doc)
    assert any("偏空" in gap for gap in doc["gaps"])


async def test_partial_failure_does_not_erase_other_sections(client, auth_cookies, feed, monkeypatch):
    async def broken(symbol, day):
        raise TimeoutError()

    monkeypatch.setattr(futures_spread, "spread", broken)
    feed["inventory"]["data_as_of"] = "2026-12-01"
    doc = await research(client, auth_cookies, "沪铜市场、仓单、基差和月差")
    assert {s["key"]: s["status"] for s in doc["sections"]} == {
        "price": "available",
        "inventory": "stale",
        "basis": "available",
        "spread": "unavailable",
    }
    assert [c["id"] for c in doc["choices"]] == ["close_up", "close_down"]
    assert len(doc["gaps"]) >= 2


@pytest.mark.parametrize(
    "key,patch",
    [
        ("basis", {"basis": 10}),
        ("basis", {"collected_at": None}),
        ("basis", {"symbol": "BC"}),
        ("spread", {"quote_unit": "美元/吨"}),
        ("basis", {"collected_at": stamp(9, 15).isoformat()}),
        ("spread", {"far_contract": "cu2613"}),
        ("spread", {"far_minus_near": False}),
        ("spread", {"source": {"url": "http://localhost/test"}}),
        ("basis", {"data_as_of": "2026-12-10"}),
        ("spread", {"data_as_of": "2026-12-08"}),
    ],
)
async def test_joint_requires_consistent_post_close_proof(feed, key, patch):
    feed[key].update(patch)
    result = await futures_generic_research.for_symbol("CU").analyze("基差、月差", feed["now"])
    assert not result["choices"] and (result["gaps"] or result["conflicts"])


@pytest.mark.parametrize(
    "patch,status",
    [
        ({"basis": {"futures_contract": "2702"}}, "unverifiable"),
        ({"spread": {"far_contract": "cu2706"}}, "unverifiable"),
        ({"spread": {"quote_unit": "元/千克"}}, "unverifiable"),
        ({"basis": {"status": "basis_unavailable"}}, "pending"),
        ({"spread": {"data_as_of": "2026-12-15"}}, "pending"),
        ({"spread": {"collected_at": stamp(14, 11).isoformat()}}, "pending"),
        ({}, "observed"),
    ],
)
async def test_changed_contract_or_insufficient_evidence_never_scores(
    client, auth_cookies, feed, patch, status
):
    doc = await research(client, auth_cookies)
    payload = {"analysis_id": doc["analysis_id"], "choice_id": "near_strength"}
    saved = (await client.post(API + "judgments", cookies=auth_cookies, json=payload)).json()
    feed.update(now=stamp(15), **patch)
    for key in ("basis", "spread"):
        feed[key].setdefault("data_as_of", "2026-12-14")
    result = (await client.get(API + "judgments/" + saved["id"] + "/review", cookies=auth_cookies)).json()
    assert feed["observed"] == feed["requested"] == "2026-12-14"
    assert result["status"] == status


async def test_auto_review_and_legacy_paths(client, auth_cookies, feed):
    doc = await research(client, auth_cookies, "综合研究")
    payload = {"analysis_id": doc["analysis_id"], "choice_id": "near_weakness"}
    assert (await client.post(API + "judgments", cookies=auth_cookies, json=payload)).status_code == 200
    feed.update(
        now=stamp(14),
        basis={"spot_price": 74120, "basis": 120},
        spread={"far_settlement": 73980, "far_minus_near": -20},
    )
    assert await futures_auto_engine.reconcile_pending_judgments(Manager(), now=feed["now"]) == 1
    listed = (await client.get(API + "judgments", cookies=auth_cookies)).json()["items"][0]
    assert listed["auto_review"]["status"] == "contradicted"
    assert listed["auto_review"]["auto_reconciled"] is True
    assert set(futures_journal.REPLAY_WINDOWS) == {"JM", "RB", "M", "EC"}
    for code in futures_journal.REPLAY_WINDOWS:
        assert not isinstance(futures_journal.RULES[code][1], futures_generic_research.GenericOntologyEngine)
    old = await research(client, auth_cookies, "沪铜收盘趋势")
    assert old["rule_version"] == 2 and old["choices"][0]["id"] == "close_up"


async def test_direct_review_verifies_frozen_direction_and_target_before_reading(feed):
    engine = futures_generic_research.for_symbol("CU")
    feed["now"] = stamp(8)
    first = await engine.analyze("基差与月差", feed["now"])
    choice = first["choices"][0]
    assert choice["baseline"]["target"] == "2026-12-14"
    feed["calls"].clear()
    feed["now"] = stamp(14)
    for patch in (
        {"direction": "near_weakness"},
        {"target": "2026-12-15"},
        {"spread": 90},
        {"proof": {}},
        {"futures_contract": "CU2702"},
        {"unit": "美元/吨"},
    ):
        changed = {**choice, "baseline": {**choice["baseline"], **patch}}
        assert (await engine.review(changed, feed["now"]))["status"] == "unverifiable"
    assert not feed["calls"]
    feed["basis"].update(spot_price=74120, basis=120)
    feed["spread"].update(far_settlement=74030, far_minus_near=30)
    assert (await engine.review(choice, feed["now"]))["status"] == "observed"


@pytest.mark.parametrize(
    ("listed", "reported"),
    [((1, 2, 5), (1, 2)), ((2, 5), (1, 2, 5)), ((2, 3, 5), (1, 2, 5))],
)
async def test_partial_settlement_is_not_a_roll_using_the_exchange_producer(
    feed, monkeypatch, listed, reported
):
    engine = futures_generic_research.for_symbol("CU")
    if 1 not in listed:
        feed["basis"]["futures_contract"] = "2702"
    incomplete = False

    async def bulletin(symbol, day):
        period = date.fromisoformat(day)
        calendar = {
            "status": "collected",
            "data_as_of": day,
            "source_url": futures_parameters.report_url("contract_dates", period),
            "body_sha256": "a" * 64,
            "contracts": [
                {"contract": f"cu270{i}", "delivery_start": f"2027-0{i}-16"}
                for i in (listed if incomplete else (1, 2, 5))
            ],
        }
        settlements = {
            "status": "collected",
            "data_as_of": day,
            "source_url": exchange_futures.report_url(symbol, period),
            "body_sha256": "b" * 64,
            "contracts": [
                {"contract": f"cu270{i}", "settlement": 74000 + i * 5}
                for i in (reported if incomplete else (1, 2, 5))
            ],
        }
        months = futures_spread._observed_months(calendar, settlements)
        result = futures_spread._collected(
            symbol, period, calendar, settlements, months, [m for m in months if m["settlement"] is not None]
        )
        result["collected_at"] = feed["now"].isoformat()
        return result

    monkeypatch.setattr(futures_spread, "spread", bulletin)
    choice = (await engine.analyze("基差与月差", feed["now"]))["choices"][0]
    proof = choice["baseline"]["proof"]["spread"]
    assert proof["contract_months"]["body_sha256"] == "a" * 64
    assert proof["settlement_report"]["body_sha256"] == "b" * 64
    feed["now"] = stamp(14)
    incomplete = True
    assert (await engine.review(choice, feed["now"]))["status"] == "pending"
    incomplete = False
    assert (await engine.review(choice, feed["now"]))["status"] == "observed"


async def test_copper_draft_stays_owner_bound_and_retries_are_idempotent(client, auth_cookies, feed):
    doc = await research(client, auth_cookies)
    payload = {"analysis_id": doc["analysis_id"], "choice_id": "near_weakness"}
    wrong = await client.post(
        API + "judgments", cookies=auth_cookies, json=payload, headers={"X-Prism-Account": "someone_else"}
    )
    assert wrong.status_code == 409
    saved = await client.post(API + "judgments", cookies=auth_cookies, json=payload)
    assert saved.status_code == 200
    feed["now"] = stamp(15)
    assert (await client.post(API + "judgments", cookies=auth_cookies, json=payload)).json() == saved.json()
    assert len((await client.get(API + "judgments", cookies=auth_cookies)).json()["items"]) == 1


async def test_intraday_price_is_reference_only_and_bad_institution_data_is_isolated(feed, monkeypatch):
    def failed(*args):
        raise RuntimeError("do not expose")

    monkeypatch.setattr(futures_institutional_views, "views", failed)
    feed["now"] = stamp(9, 13)
    feed["market"]["collected_at"] = stamp(9, 12).isoformat()
    result = await futures_generic_research.for_symbol("CU").analyze("行情与技术、机构观点", feed["now"])
    assert "行情参考" in result["sections"][0]["text"]
    assert result["sections"][1]["status"] == result["sections"][2]["status"] == "unavailable"
    assert not result["choices"] and "do not expose" not in str(result)


async def test_rank_columns_not_subtracted_and_member_sample_has_own_evidence(feed):
    ranking = {
        "status": "collected",
        "data_as_of": "2026-12-09",
        "source_url": "https://example.com/rankings",
        "contract": "cu2701",
        "sides": {
            "long": {"status": "collected", "ranked_members": 10, "quantity_sum": 903},
            "short": {"status": "collected", "ranked_members": 8, "quantity_sum": 802},
        },
    }
    feed["market"]["exchange_daily"] = {"member_positioning": ranking}
    result = await futures_generic_research.for_symbol("CU").analyze("资金和持仓", feed["now"])
    assert result["evidence"][1]["source_url"] == ranking["source_url"]
    text = result["sections"][0]["text"]
    assert "903 手" in text and "802 手" in text and "101 手" not in text
    ranking["data_as_of"] = "2026-12-08"
    result = await futures_generic_research.for_symbol("CU").analyze("资金和持仓", feed["now"])
    assert "903 手" not in result["explanation"]


async def test_zero_basis_and_negative_spread_are_not_equivalent_to_missing(feed):
    feed["basis"].update(spot_price=74000, basis=0)
    feed["spread"].update(far_settlement=73995, far_minus_near=-5)
    result = await futures_generic_research.for_symbol("CU").analyze("基差和月差", feed["now"])
    assert result["choices"][0]["baseline"]["value"] == 0
    assert result["choices"][0]["baseline"]["spread"] == -5
    feed["basis"].update(spot_price=None, basis=None)
    result = await futures_generic_research.for_symbol("CU").analyze("基差和月差", feed["now"])
    assert not result["choices"] and "基差" in result["conflicts"][0]


@pytest.mark.parametrize(
    "question,key,patch",
    [
        ("沪铜基差", "basis", {"basis": -100}),
        ("沪铜仓单", "inventory", {"quantity": -1}),
        ("沪铜仓单", "inventory", {"symbol": "BC", "segment": "铜(BC)"}),
        ("沪铜月差", "spread", {"far_minus_near": -20}),
        ("沪铜月差", "spread", {"symbol": "BC"}),
    ],
)
async def test_single_copper_metrics_do_not_bypass_the_same_checks(feed, question, key, patch):
    feed[key].update(patch)
    result = await futures_generic_research.for_symbol("CU").analyze(question, feed["now"])
    assert not result["choices"] and not result["evidence"]


@pytest.mark.parametrize(
    "key,patch",
    [
        ("basis", {"futures_contract": "2405"}),
        ("basis", {"futures_contract": "2805"}),
        ("basis", {"futures_contract": "2704"}),
        ("basis", {"source_published_basis": None}),
        ("basis", {"source_published_basis": -100}),
        ("spread", {"near_contract": "cu2405"}),
        ("spread", {"contract_months": None}),
        ("spread", {"settlement_report": None}),
        (
            "spread",
            {
                "settlement_report": {
                    "status": "collected",
                    "data_as_of": "2026-12-09",
                    "date_provenance": "request_parameter",
                }
            },
        ),
    ],
)
async def test_dated_listed_contracts_must_cover_the_frozen_legs(feed, key, patch):
    feed[key].update(patch)
    result = await futures_generic_research.for_symbol("CU").analyze("基差和月差", feed["now"])
    assert not result["choices"]


@pytest.mark.parametrize("key", ["basis", "spread"])
async def test_old_report_on_same_host_and_mismatching_exchange_legs_never_score(feed, key):
    engine = futures_generic_research.for_symbol("CU")
    choice = (await engine.analyze("基差和月差", feed["now"]))["choices"][0]
    feed.update(
        now=stamp(14),
        basis={"spot_price": 74120, "basis": 120},
        spread={"far_settlement": 73980, "far_minus_near": -20},
    )
    feed[key]["source"] = choice["baseline"]["proof"][key]["source"]
    assert (await engine.review(choice, feed["now"]))["status"] == "pending"
    feed[key].pop("source")
    feed["spread"]["contract_months"] = {
        "status": "collected",
        "data_as_of": "2026-12-14",
        "source_url": futures_parameters.report_url("contract_dates", stamp(14).date()),
        "months": [{"contract": "cu2701", "settlement": 74000}, {"contract": "cu2705", "settlement": 74500}],
    }
    assert (await engine.review(choice, feed["now"]))["status"] == "pending"


@pytest.mark.parametrize(
    "patch",
    [
        {"quantity": -1},
        {"symbol": "BC"},
        {"retrieved_at": stamp(15).isoformat()},
        {"source": {"name": "交易所", "url": futures_inventory.shfe_report_url(stamp(9).date())}},
        {"source": None},
        {"requested_date": "2026-12-15"},
    ],
)
async def test_inventory_review_is_bound_to_the_original_scope_and_dated_source(feed, patch):
    engine = futures_generic_research.for_symbol("CU")
    choice = (await engine.analyze("沪铜库存", feed["now"]))["choices"][0]
    feed.update(now=stamp(14), inventory={"quantity": 0, **patch})
    assert (await engine.review(choice, feed["now"]))["status"] not in {"supported", "contradicted"}
    feed["inventory"] = {"quantity": 0}
    assert (await engine.review(choice, feed["now"]))["status"] == "supported"


@pytest.mark.parametrize("auto", [False, True])
async def test_missing_target_report_retries_but_verified_roll_survives_reload(
    client, auth_cookies, feed, auto
):
    doc = await research(client, auth_cookies)
    payload = {"analysis_id": doc["analysis_id"], "choice_id": "near_strength"}
    saved = (await client.post(API + "judgments", cookies=auth_cookies, json=payload)).json()
    path = API + "judgments/" + saved["id"] + "/review"
    feed.update(now=stamp(14), basis={"status": "basis_unavailable"})
    assert await futures_auto_engine.reconcile_pending_judgments(Manager(), now=feed["now"]) == 0
    feed["basis"] = {"futures_contract": "2702"}
    if auto:
        assert await futures_auto_engine.reconcile_pending_judgments(Manager(), now=feed["now"]) == 1
    else:
        assert (await client.get(path, cookies=auth_cookies)).json()["status"] == "unverifiable"
    feed["calls"].clear()
    page = (await client.get(API + "judgments?include_review=true", cookies=auth_cookies)).json()
    review = page["items"][0]["auto_review"]
    assert review["status"] == "unverifiable" and review["evidence"]
    assert (await client.get(path, cookies=auth_cookies)).json() == review
    assert await futures_auto_engine.reconcile_pending_judgments(Manager(), now=feed["now"]) == 0
    assert not feed["calls"]
