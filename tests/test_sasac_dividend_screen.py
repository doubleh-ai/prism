"""Offline ownership, dividend, and screener entry-point coverage."""

from datetime import date
from unittest.mock import AsyncMock

import pandas as pd
import pytest

from server import capabilities, internal_tokens, mcp_provider, platform_guide
from server.agent.tools import NativeTools
from server.database import get_db
from server.indicators import scanner
from server.indicators.models import ScanRequest
from server.market import state_ownership
from server.research import create_research_run, read_research_run
from server.research_context import EvidenceTracker, build_research_context
from server.work_lifecycle import Manager
from server.workbench_actions import ScanParams

TOOL = "ashare_sasac_dividend_screen"
CENTRAL = "国务院国有资产监督管理委员会"


def _disclosure(controller, *holders):
    return {
        "sjkzr": [{"HOLDER_NAME": name} for name in (controller, "", "-", "无实际控制人")],
        "sdgd": [
            {"HOLDER_NAME": name, "HOLD_RATIO": 34.71 - i, "END_DATE": "2026-09-30 00:00:00"}
            for i, name in enumerate(holders)
        ],
    }


@pytest.mark.parametrize(
    ("code", "payload", "tier"),
    [
        ("600900", _disclosure(CENTRAL, "中国长江三峡集团有限公司"), "central_sasac"),
        (
            "601398",
            _disclosure(None, "中央汇金投资有限责任公司", "中华人民共和国财政部"),
            "central_state_other",
        ),
        ("600036", _disclosure(None, "某投资公司", "中华人民共和国财政部"), "central_state_other"),
        ("600519", _disclosure("贵州省国资委", "中国贵州茅台酒厂（集团）有限责任公司"), "local_sasac"),
        ("000858", _disclosure(None, "宜宾市政府国有资产监督管理委员会"), "local_sasac"),
        ("000651", _disclosure(None, "珠海明骏投资合伙企业"), "non_state"),
        ("600001", {**_disclosure("自然人", "中示例实业有限公司"), "name": "中示例"}, "non_state"),
        ("600002", {}, "unverified"),
    ],
)
def test_classify_disclosed_control(code, payload, tier):
    row = state_ownership.classify_ownership_payload(code, payload)
    assert row["ownership_tier"] == tier
    if code == "601398":
        assert not row["actual_controller"]
        assert row["classification_basis"] == "controlling_shareholder"
        assert row["top_holder_name"] == "中央汇金投资有限责任公司"
        assert row["top_holder_ratio"] == pytest.approx(34.71)
        assert row["report_date"] == "2026-09-30"
        assert "code=SH601398" in row["source_url"]
        assert not state_ownership.matches_ownership_scope(tier, "central_sasac")
        assert state_ownership.matches_ownership_scope(tier, "all_central")


async def test_only_disclosed_tiers_receive_persistent_cache_and_stale_fallback(monkeypatch):
    fetch = AsyncMock(side_effect=[{}, _disclosure(CENTRAL, "某控股股东"), TimeoutError("temporary failure")])
    monkeypatch.setattr(state_ownership, "_fetch_ownership_payload", fetch)

    assert (await state_ownership.fetch_stock_ownership("600002"))["ownership_tier"] == "unverified"
    first = await state_ownership.fetch_stock_ownership("600900")
    assert first["ownership_tier"] == "central_sasac"
    from server.database import get_cache_db

    with get_cache_db() as db:
        rows = db.execute("SELECT symbol, expires_at - fetched_at FROM stock_ownership_cache").fetchall()
        assert [tuple(row) for row in rows] == [("600900", 30 * 86400)]
        db.execute("UPDATE stock_ownership_cache SET expires_at=0 WHERE symbol='600900'")
    state_ownership._OWNERSHIP_CACHE.clear()
    stale = await state_ownership.fetch_stock_ownership("600900")
    assert stale["ownership_tier"] == "central_sasac"
    assert stale["stale"] is True
    assert fetch.await_count == 3


def _payout(dps, report, ex=None):
    return {
        "per_share_cash_rmb": dps,
        "report_date": date.fromisoformat(report),
        "ex_date": date.fromisoformat(ex) if ex else None,
    }


def test_ttm_annual_dedup_preserves_interim_payouts_and_fiscal_year_continuity():
    today = date(2026, 6, 20)
    events = [
        _payout(0.30, "2023-12-31", "2024-07-01"),
        _payout(0.55, "2024-12-31", "2025-06-25"),
        _payout(0.20, "2025-06-30", "2025-09-20"),
        _payout(0.60, "2025-12-31", "2026-06-15"),
        _payout(3.00, "2026-03-31", "2026-06-25"),
        _payout(0, "2026-03-31", "2026-05-01"),
    ]
    metrics = state_ownership.compute_dividend_metrics(events, 20, today)
    assert metrics["dividend_window"] == "ttm_deduped"
    assert metrics["dividend_per_share_ttm"] == pytest.approx(0.80)
    assert metrics["dividend_yield_ttm"] == 4.00
    assert metrics["consecutive_dividend_years"] == 3

    ordinary = state_ownership.compute_dividend_metrics(events[2:], 20, today)
    assert ordinary["dividend_window"] == "ttm_365d"
    assert ordinary["consecutive_dividend_years"] == 1
    assert ordinary["dividend_yield_ttm"] == 4.00


def test_dividend_fiscal_year_fallback_and_missing_price():
    today = date(2026, 7, 25)
    previous = [_payout(0.70, "2024-12-31", "2025-07-20"), _payout(0.20, "2024-06-30", "2024-09-20")]
    metrics = state_ownership.compute_dividend_metrics(previous, None, today)
    assert metrics["dividend_window"] == "fy_2024"
    assert metrics["dividend_per_share_ttm"] == pytest.approx(0.90)
    assert metrics["dividend_yield_ttm"] is None
    assert metrics["consecutive_dividend_years"] == 1
    undated = state_ownership.compute_dividend_metrics(
        [_payout(0.80, "2025-12-31"), _payout(0.30, "2024-12-31"), _payout(4, "2026-03-31", "2026-08-01")],
        20,
        today,
    )
    assert undated["dividend_window"] == "fy_2025"
    assert undated["dividend_yield_ttm"] == 4.00


def _quoted_stock(code, name, yield_pct):
    return {
        "symbol": code,
        "name": name,
        "ownership_tier": "central_sasac",
        "ownership_label": "国务院国资委",
        "actual_controller": CENTRAL,
        "top_holder_ratio": 34.71,
        "report_date": "2026-09-30",
        "source_url": f"https://emweb.securities.eastmoney.com/PC_HSF10/ShareholderResearch/Index?type=web&code=SH{code}",
        "price": 20.0,
        "quote_data_as_of": "2026-12-09",
        "dividend_window": "ttm_deduped",
        "dividend_per_share_ttm": yield_pct / 5,
        "dividend_yield_ttm": yield_pct,
        "consecutive_dividend_years": 3,
        "pe_ttm": 10.2,
        "pb": 1.4,
    }


async def test_capability_native_evidence_and_read_only_mcp(client, test_user, monkeypatch):
    from server.agent.runtime import init_runtime_db

    init_runtime_db()
    username, conv_id, run_id = test_user["username"], "ownership-conv", "ownership-run"
    with get_db() as db:
        db.execute("INSERT INTO conversations(id,username) VALUES(?,?)", [conv_id, username])
    create_research_run(username, conv_id, "查找央企高股息股票", build_research_context(run_id=run_id))
    context = {"username": username, "conv_id": conv_id, "run_id": run_id}
    args = {"symbols": ["600900", "601088"]}
    payload = {
        "status": "ok",
        "ownership_scope": "central_sasac",
        "checked_count": 2,
        "matched_count": 2,
        "data_as_of": "2026-12-09",
        "items": [_quoted_stock("600900", "长江电力", 4.0), _quoted_stock("601088", "中国神华", 3.5)],
        "unavailable_symbols": [],
    }
    screen = AsyncMock(return_value=payload)
    monkeypatch.setattr(state_ownership, "screen_state_owned_dividend_stocks", screen)
    manager = Manager()
    lease = manager.admit("agent", persist_required=False)
    monkeypatch.setattr(capabilities, "_run_parent", lambda ctx: lease if ctx == context else None)
    try:
        capability = capabilities.REGISTRY[TOOL]
        assert capability.read_only
        native = NativeTools(context, lease, EvidenceTracker(run_id))
        assert TOOL in {entry["name"] for entry in native.definitions()}
        output = await native.execute(TOOL, args, "ownership-tool-call")
        assert output["ok"] and output["data"] == payload
        assert output["data_snapshot"]["page_count"] == 2
        document = read_research_run(username, run_id)["documents"][0]
        assert [section["symbol"] for section in document["sections"]] == args["symbols"]
        assert [section["data_period"] for section in document["sections"]] == ["2026-12-09"] * 2
        assert (
            "screener_indicators"
            in platform_guide.lookup_platform_guide(query="国务院国资委")["matched_topics"]
        )
    finally:
        lease.release()
        manager._pool.shutdown(wait=True, cancel_futures=False)

    token = "synthetic-ownership-test-" + "x" * 32
    monkeypatch.delenv(internal_tokens.DIRECTORY_ENV, raising=False)
    monkeypatch.setenv("PRISM_MCP_READ_TOKEN", token)
    mcp_provider.reset_tool_telemetry_for_tests()
    headers = {"Authorization": "Bearer " + token}
    try:
        path = "/api/internal/mcp/call"
        result = await client.post(path, headers=headers, json={"name": TOOL, "arguments": args})
        assert result.json() == {"ok": True, "tool": TOOL, "data": payload}
        probe = await client.post(path, headers=headers, json={"name": "platform_health_probe"})
        status = next(entry for entry in probe.json()["data"]["tools"] if entry["name"] == TOOL)
        assert status["status"] == "healthy"
        assert screen.await_count == 2
        assert all(
            call.kwargs == capability.schema.model_validate(args).model_dump()
            for call in screen.await_args_list
        )
    finally:
        mcp_provider.reset_tool_telemetry_for_tests()


@pytest.mark.parametrize("fundamental_only", [True, False])
async def test_quant_screener_prefilters_disclosures_and_yield_before_kline(
    client, auth_cookies, monkeypatch, fundamental_only
):
    codes = ["600900", "601088", "601398", "600519", "600019"]
    names = ["长江电力", "中国神华", "工商银行", "贵州茅台", "宝钢股份"]
    pool = [
        {"ticker": code, "name": name, "market": "SH", "board": "main"}
        for code, name in zip(codes, names, strict=True)
    ]
    discovered = AsyncMock(return_value=[*codes, "000858"])
    monkeypatch.setattr(scanner, "load_universe", AsyncMock(return_value=pool))
    monkeypatch.setattr(scanner, "discover_soe_dividend_candidates", discovered)

    quotes = {
        codes[0]: _quoted_stock(codes[0], names[0], 3.5),
        codes[1]: _quoted_stock(codes[1], names[1], 5.0),
        codes[2]: {"ownership_tier": "central_state_other"},
        codes[3]: _quoted_stock(codes[3], names[3], 3.49),
        codes[4]: {"ownership_tier": "unverified"},
    }
    enrich = AsyncMock(return_value=quotes)
    monkeypatch.setattr(scanner, "enrich_ownership_and_dividends", enrich)
    params = {"ownership_filter": "central_sasac", "min_dividend_yield": "3.5"}
    assert ScanParams(indicator_ids=["test-indicator"], **params).min_dividend_yield == 3.5
    response = await client.get(
        "/api/indicators/universe/summary?ownership_filter=central_sasac&markets=SH&boards=main",
        cookies=auth_cookies,
    )
    assert response.status_code == 200
    assert response.json()["selected"] == len(codes)
    indicators = (await client.get("/api/indicators", cookies=auth_cookies)).json()["indicators"]
    indicator = next(item for item in indicators if item["name"] == scanner.FREE_SCAN_INDICATOR_NAME)
    if not fundamental_only:
        indicator = {**indicator, "dsl": {"gt": [{"price": "close"}, {"price": "open"}]}}
    config = ScanRequest(
        scope="market", markets=["SH"], boards=["main"], trigger_window=1, **params
    ).model_dump()
    job = scanner.create_job("testuser", indicator, config)
    bars = pd.DataFrame(
        {
            "t": [1, 2],
            "open": [20.0, 20.0],
            "high": [21.5, 21.5],
            "low": [19.5, 19.5],
            "close": [21.0, 21.0],
            "volume": [3, 4],
            "amount": [60, 84],
        }
    )
    get_klines = AsyncMock(return_value=(bars, {}))
    await scanner._run_job(job, indicator, get_klines)
    result = scanner.get_job(job["id"], "testuser")
    assert result["processed"] == len(codes)
    assert result["excluded"] == 2
    assert result["insufficient"] == 1
    assert result["matched"] == 2
    assert [row["ticker"] for row in result["matches"]] == ["601088", "600900"]
    for row in result["matches"]:
        assert row["actual_controller"] == CENTRAL
        assert row["consecutive_dividend_years"] == 3
        assert "股息率" in row["reason"]
        assert bool(row.get("fundamental_only")) is fundamental_only
    if fundamental_only:
        get_klines.assert_not_awaited()
    else:
        assert {call.args[0] for call in get_klines.await_args_list} == set(codes[:2])
    enrich.assert_awaited_once_with(codes, ownership_scope="central_sasac")


async def test_screen_uses_disclosures_and_preserves_quote_and_dividend_evidence(monkeypatch, client):
    symbols = ["600900", "601088", "600519", "601398", "600019"]
    names = ["长江电力", "*ST示例", "贵州茅台", "工商银行", "宝钢股份"]
    disclosures = {
        "600900": _disclosure(CENTRAL, "中国长江三峡集团有限公司"),
        "601088": _disclosure(CENTRAL, "国家能源投资集团有限责任公司"),
        "600519": _disclosure("贵州省人民政府国有资产监督管理委员会", "中国贵州茅台酒厂有限责任公司"),
        "601398": _disclosure(None, "中央汇金投资有限责任公司", "中华人民共和国财政部"),
    }
    quotes = {
        code: {"name": name, "price": 20, "pe_ttm": 8, "pb": 1.3, "data_as_of": "2026-12-09"}
        for code, name in zip(symbols, names, strict=True)
    }
    today = state_ownership.datetime.now(state_ownership.MARKET_TZ).date()
    latest_fy = today.year - 1
    disclosure_url = "https://data.eastmoney.com/yjfp/detail/600900.html"
    payout = _payout(0.9, f"{latest_fy}-12-31", today.isoformat()) | {"source_url": disclosure_url}
    holder_fetch = AsyncMock(side_effect=lambda code: disclosures.get(code))
    dividends = AsyncMock(return_value=[payout])
    monkeypatch.setattr(state_ownership, "_fetch_ownership_payload", holder_fetch)
    monkeypatch.setattr(state_ownership, "fetch_cash_distributions", dividends)
    monkeypatch.setattr(state_ownership, "_fetch_quotes", AsyncMock(return_value=quotes))

    result = await state_ownership.screen_state_owned_dividend_stocks(symbols=symbols)
    assert result["checked_count"] == 5
    assert result["matched_count"] == 1
    assert result["unavailable_symbols"] == ["600019"]
    assert result["status"] == "partial"
    assert not result["stale"]
    assert [row["ownership_tier"] for row in result["excluded_by_ownership_examples"]] == [
        "local_sasac",
        "central_state_other",
    ]
    item = result["items"][0]
    assert item["symbol"] == "600900"
    assert item["dividend_yield_ttm"] == 4.5
    assert item["dividend_source_url"] == disclosure_url
    assert item["dividend_ex_date"] == today.isoformat()
    assert item["quote_data_as_of"] == "2026-12-09"
    assert item["report_date"] == "2026-09-30"
    assert {call.args[1] for call in dividends.await_args_list} == {"600900", "601088"}


async def test_constituent_priority_disk_reuse_and_scope_matched_cache(monkeypatch, tmp_path, client):
    seen = set()
    constituents = {
        "000825": ["600900", "601088"],
        "932039": ["601088", "600938"],
        "000922": ["600519"],
        "000926": ["600050"],
    }

    def fetch(index):
        seen.add(index)
        return constituents[index]

    monkeypatch.setattr(state_ownership.config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(state_ownership, "_fetch_csi_constituents", fetch)
    now = int(state_ownership.time.time())
    controller_rows = [
        ("601398", "central_state_other", now + 60),
        ("600019", "central_sasac", now + 60),
        ("600028", "central_sasac", now - 1),
    ]
    from server.database import get_cache_db

    with get_cache_db() as db:
        db.executemany(
            "INSERT INTO stock_ownership_cache(symbol, ownership_tier, fetched_at, expires_at) VALUES(?,?,?,?)",
            [(code, tier, now, expires) for code, tier, expires in controller_rows],
        )

    candidates = await state_ownership.discover_soe_dividend_candidates("central_sasac")
    assert candidates == ["600900", "601088", "600938", "600519", "600019", "600050"]
    assert seen == {"000825", "932039", "000922", "000824", "000926"}
    assert (tmp_path / "csi_soe_dividend_pools.json").is_file()
    state_ownership._POOL_CACHE.clear()
    seen.clear()
    candidates = await state_ownership.discover_soe_dividend_candidates("all_central")
    assert candidates == ["600900", "601088", "600938", "600519", "600019", "601398", "600050"]
    assert seen == set()


def test_source_parsers_preserve_dividend_fiscal_date_and_quote_valuations(monkeypatch):
    from server import ashare_calendar, market_thermometer

    events = ashare_calendar._eastmoney_distributions(
        [
            {
                "REPORT_DATE": "2025-12-31 00:00:00",
                "EX_DIVIDEND_DATE": "2026-06-15",
                "PRETAX_BONUS_RMB": "7.90",
            }
        ],
        "600900",
    )
    assert len(events) == 1
    assert events[0].report_date == date(2025, 12, 31)
    assert events[0].cash_per_unit == pytest.approx(0.79)

    fields = [""] * 47
    fields[1], fields[3], fields[4], fields[30] = "长江电力", "20", "19.8", "20260615150100"
    fields[39], fields[44], fields[46] = "-9.5", "222.6", "1.2"
    response = f'v_sh600900="{"~".join(fields)}";'.encode("gbk")
    monkeypatch.setattr(market_thermometer, "_fetch_public", lambda *args, **kwargs: response)
    quote = market_thermometer._fetch_quotes(["600900"])["600900"]
    assert (quote["pe_ttm"], quote["float_market_cap"], quote["pb"]) == (-9.5, 222.6, 1.2)
    assert quote["data_as_of"] == "2026-06-15T15:01:00+08:00"
