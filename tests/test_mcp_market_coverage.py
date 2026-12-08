"""Offline coverage at the web, Native Agent and read-only MCP interfaces."""

import json
from dataclasses import replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from server import capabilities, futures_spot_history, internal_tokens, mcp_provider
from server.agent.tools import PLATFORM_TOOLS
from server.database import get_db
from server.market.clock import MARKET_TZ
from server.market.models import Fundamentals
from server.market.provider import ProviderNotFound
from server.work_lifecycle import Manager


@pytest.fixture
def mcp_headers(monkeypatch):
    token = "market-sensor-fixture-" + "x" * 32
    monkeypatch.delenv(internal_tokens.DIRECTORY_ENV, raising=False)
    monkeypatch.setenv("PRISM_MCP_READ_TOKEN", token)
    mcp_provider.reset_tool_telemetry_for_tests()
    yield {"Authorization": "Bearer " + token}
    mcp_provider.reset_tool_telemetry_for_tests()


@pytest.fixture
def capability_context(test_user):
    username = test_user["username"]
    conv_id, run_id = "market-conv", "market-run"
    with get_db() as db:
        db.execute("INSERT INTO conversations(id,username) VALUES(?,?)", [conv_id, username])
    manager = Manager()
    parent = manager.admit("agent", persist_required=False)
    capabilities.issue_run_token(username, conv_id, run_id, parent_lease=parent)
    yield {"username": username, "conv_id": conv_id, "run_id": run_id, "parent_lease": parent}
    capabilities.revoke_run_token(run_id)
    parent.release()
    manager._pool.shutdown(wait=True, cancel_futures=False)


async def _mcp(client, headers, name, arguments=None):
    response = await client.post(
        "/api/internal/mcp/call",
        headers=headers,
        json={"name": name, "arguments": arguments or {}},
    )
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize(
    ("tool", "backend", "route", "arguments", "action", "target"),
    [
        (
            "ashare_calendar",
            "server.ashare_calendar",
            "/api/market/calendar",
            {"symbols": ["600519", "600000"], "as_of": "2026-10-20"},
            "calendar",
            "600519,600000",
        ),
        (
            "etf_share_flows",
            "server.etf_flows",
            "/api/market/etf-flows",
            {"limit": 8},
            "etf_flows",
            "",
        ),
        (
            "equity_valuation_percentiles",
            "server.market.valuation_percentiles",
            "/api/valuation-percentiles",
            {"symbols": ["600519", "510300"], "as_of": "2026-10-20"},
            "valuation_percentiles",
            "600519,510300",
        ),
        (
            "equity_valuation_percentiles",
            "server.market.valuation_percentiles",
            "/api/valuation-percentiles/600519",
            {"symbols": ["600519"], "as_of": "2026-10-20"},
            "valuation_percentiles",
            "600519",
        ),
    ],
)
async def test_sensor_web_capability_and_mcp_share_contract(
    client,
    auth_cookies,
    mcp_headers,
    capability_context,
    monkeypatch,
    tool,
    backend,
    route,
    arguments,
    action,
    target,
):
    payload = {
        "status": "available",
        "items": [
            {
                "symbol": (arguments.get("symbols") or ["510300"])[0],
                "source_url": "https://example.com/filing",
            }
        ],
    }
    sensor = AsyncMock(return_value=payload)
    monkeypatch.setattr(f"{backend}.fetch_{tool}", sensor)
    query = arguments.copy()
    if "symbols" in query:
        symbols = query.pop("symbols")
        if route != "/api/valuation-percentiles/600519":
            query["symbols"] = ",".join(symbols)

    assert (await client.get(route, params=query)).status_code == 401
    invalid = await client.get(
        route, params={**query, "source_url": "https://example.com"}, cookies=auth_cookies
    )
    assert invalid.status_code == 422
    assert (await _mcp(client, mcp_headers, tool, {**arguments, "unknown": True}))["error"]["code"] == (
        "invalid_arguments"
    )
    if tool == "etf_share_flows":
        future = {"start_date": "9999-12-31"}
        assert (await client.get(route, params=future, cookies=auth_cookies)).status_code == 422
        assert (await _mcp(client, mcp_headers, tool, future))["error"]["code"] == "invalid_arguments"
    sensor.assert_not_awaited()

    if tool == "etf_share_flows":
        background = await client.get(route, params={**query, "bg": "1"}, cookies=auth_cookies)
        assert background.status_code == 200, background.text
        assert background.json() == payload
        with get_db() as db:
            event = db.execute(
                "SELECT 1 FROM activity_events WHERE action='etf_flows' AND status='success'"
            ).fetchone()
        assert event is None

    web = await client.get(route, params=query, cookies=auth_cookies)
    assert web.status_code == 200, web.text
    assert web.json() == payload
    with get_db() as db:
        row = db.execute(
            """SELECT feature, action, target_id FROM activity_events
               WHERE action=? AND status='success' ORDER BY id DESC LIMIT 1""",
            [action],
        ).fetchone()
    assert tuple(row) == ("market", action, target)

    mcp = await _mcp(client, mcp_headers, tool, arguments)
    assert mcp == {"ok": True, "tool": tool, "data": payload}
    assert tool in PLATFORM_TOOLS and capabilities.REGISTRY[tool].read_only
    call = capabilities.CallRequest(name=tool, arguments=arguments, request_id="test-sensor-entry")
    result = await capabilities.dispatch_call(capability_context, call)
    assert result["ok"] and result["data"] == payload
    assert sensor.await_count == (4 if tool == "etf_share_flows" else 3)
    expected = capabilities.REGISTRY[tool].schema.model_validate(arguments).model_dump()
    assert all(call.kwargs == expected for call in sensor.await_args_list)
    if tool == "etf_share_flows":
        assert (await client.get(route, params=query, cookies=auth_cookies)).json() == payload
        with get_db() as db:
            polls = db.execute(
                "SELECT COUNT(*) FROM activity_events WHERE action='etf_flows' AND status='success'"
            ).fetchone()[0]
        assert polls == 1


async def test_health_probe_tracks_safe_per_tool_transitions(client, mcp_headers, monkeypatch):
    tool = "ashare_quotes"
    sensitive = "upstream context https://example.com/login"
    outcomes = [
        ({"status": "available"}, "healthy", None),
        ({"status": "available", "cached": True}, "cache_hit", None),
        (
            {"items": [], "unavailable_symbols": ["600519"], "error_code": "private_account_123"},
            "no_data",
            "no_data",
        ),
        (TimeoutError(sensitive), "timeout", "timeout"),
        ({"status": "available"}, "recovered", None),
        (RuntimeError(sensitive), "error", "unavailable"),
        ({"status": "partial", "cached": True}, "cache_hit", None),
        ({"status": "available", "stale": True}, "degraded", "stale_data"),
        ({"status": "available"}, "recovered", None),
        ({"status": "not_found", "error_code": "report_not_found"}, "no_data", "report_not_found"),
    ]
    reader = AsyncMock(side_effect=[outcome for outcome, _, _ in outcomes])
    monkeypatch.setitem(mcp_provider._TOOLS, tool, replace(mcp_provider._TOOLS[tool], read=reader))

    async def tool_health():
        result = await _mcp(client, mcp_headers, "platform_health_probe")
        assert result["ok"]
        serialized = json.dumps(result)
        assert sensitive not in serialized and "private_account_123" not in serialized
        assert len(result["data"]["tools"]) == 22
        return next(row for row in result["data"]["tools"] if row["name"] == tool)

    assert await tool_health() == {
        "name": tool,
        "status": "idle",
        "calls": 0,
        "last_success_at": None,
        "latency_ms": None,
        "avg_latency_ms": None,
        "last_latency_ms": None,
        "cold_latency_ms": None,
        "warm_latency_ms": None,
        "latency_warning": False,
        "error_code": None,
        "retryable": None,
    }
    last_success = None
    for calls, (outcome, status, code) in enumerate(outcomes, 1):
        response = await _mcp(client, mcp_headers, tool, {"symbols": ["600519"]})
        if isinstance(outcome, Exception):
            assert response["error"]["code"] == code and sensitive not in json.dumps(response)
        health = await tool_health()
        assert (health["calls"], health["status"], health["error_code"]) == (calls, status, code)
        assert health["avg_latency_ms"] >= 0 and health["last_latency_ms"] >= 0
        if status in {"healthy", "cache_hit", "recovered", "degraded"}:
            last_success = health["last_success_at"]
            assert isinstance(last_success, int)
        else:
            assert health["last_success_at"] == last_success


@pytest.mark.parametrize(
    ("response_fields", "status", "error_code"),
    [
        ({}, "healthy", None),
        ({"cached": True}, "cache_hit", None),
        ({"items": []}, "no_data", "partial_unavailable"),
        ({"stale": True, "cached": True}, "degraded", "stale_data"),
        ({"status": "stale"}, "degraded", "stale_data"),
    ],
)
async def test_health_probe_classifies_mixed_valuation_results(
    client, mcp_headers, monkeypatch, response_fields, status, error_code
):
    tool = "equity_valuation_percentiles"
    payload = {
        "status": "partial",
        "stale": False,
        "items": [{"symbol": "600519", "date": "2026-10-20", "pe_ttm": 25.0}],
        "unavailable_symbols": ["518880"],
        **response_fields,
    }
    monkeypatch.setattr(
        "server.market.valuation_percentiles.fetch_equity_valuation_percentiles",
        AsyncMock(return_value=payload),
    )

    response = await _mcp(client, mcp_headers, tool, {"symbols": ["600519", "518880"]})
    assert response == {"ok": True, "tool": tool, "data": payload}
    probe = await _mcp(client, mcp_headers, "platform_health_probe")
    health = next(row for row in probe["data"]["tools"] if row["name"] == tool)
    assert (health["status"], health["error_code"]) == (status, error_code)


async def test_fundamentals_preserve_zero_reporting_period_and_chain_freshness(
    client, mcp_headers, monkeypatch
):
    today = datetime.now(MARKET_TZ).date()
    periods = {
        "600519": "2026Q3",
        "600000": "实时滚动估值",
        "600030": (today - timedelta(days=210)).isoformat(),
        "601288": (today - timedelta(days=211)).isoformat(),
    }

    async def fundamentals(code):
        return (
            Fundamentals(
                ticker=code,
                source="fixture",
                timestamp=1_800_000_000,
                pe_ttm=0.0,
                net_profit=0.0,
                roe=0.0,
                deducted_net_profit_yoy_pct=0.0,
                reporting_period=periods[code],
                stale=code == "600000",
            ),
            code == "600519",
        )

    monkeypatch.setattr(mcp_provider, "get_chain", lambda: SimpleNamespace(get_fundamentals=fundamentals))
    response = await _mcp(client, mcp_headers, "ashare_fundamentals", {"symbols": list(periods)})
    observed, snapshot, fresh, expired = response["data"]["items"]
    assert observed["report_period"] == observed["reporting_period"] == "2026Q3"
    assert observed["stale"] is True and snapshot["stale"] is True
    zero_fields = {"pe_ttm", "net_profit", "roe", "deducted_net_profit_yoy_pct"}
    assert all(observed[field] == 0.0 for field in zero_fields)
    assert not zero_fields.intersection(expired["unavailable_fields"])
    base_fields = ["pe_static", "pb", "ps_ttm", "revenue", "market_cap"]
    missing_metrics = ["accounting_scope", "profit_turnaround", "roe_ttm"]
    assert observed["unavailable_fields"] == [*base_fields, "latest_quarter", *missing_metrics]
    assert snapshot["report_period"] is snapshot["reporting_period"] is None
    assert observed["reporting_period_expired"] is snapshot["reporting_period_expired"] is None
    assert fresh["reporting_period"] == periods["600030"]
    assert fresh["reporting_period_expired"] is fresh["stale"] is False
    assert expired["reporting_period"] == periods["601288"]
    assert expired["reporting_period_expired"] is expired["stale"] is True
    assert snapshot["unavailable_fields"] == [
        *base_fields,
        "reporting_period",
        "latest_quarter",
        "report_period",
        *missing_metrics,
    ]


@pytest.mark.parametrize("collected", [True, False])
async def test_spot_history_publishes_verified_glass_basis_and_missing_dates(monkeypatch, collected):
    monkeypatch.setattr(futures_spot_history, "_CACHE", {})
    statuses = {
        16: "no_publication",
        17: "not_listed",
        18: "invalid_source_data",
        19: "row" if collected else "timeout",
    }

    async def read_day(client, semaphore, symbol, day: date, deadline):
        assert symbol == "FG"
        status = statuses[day.day]
        row = {"date": day.isoformat(), "status": status}
        if status == "row":
            row.update(spot=12.25, futures=885.0)
        if status == "invalid_source_data":
            row["error_code"] = "invalid_source_data"
        return row

    monkeypatch.setattr(futures_spot_history, "_read_day", read_day)
    response = await futures_spot_history.history("FG", "2026-11-16", "2026-11-19")
    assert response["status"] == ("collected" if collected else "spot_history_unavailable")
    expected_basis = {
        "date": "2026-11-19",
        "spot_price": 12.25 * 80,
        "futures_close": 885.0,
        "basis": 95.0,
        "basis_rate_pct": round((980 / 885 - 1) * 100, 4),
        "unit": "元/吨",
    }
    assert response["aligned_basis"] == ([expected_basis] if collected else [])
    missing = response["missing_dates"]
    assert [item["status"] for item in missing] == [status for status in statuses.values() if status != "row"]
    assert missing[1]["date"] == "2026-11-17"
    assert missing[2]["error_code"] == "invalid_source_data"
    assert all(item["reason"] for item in missing)


async def test_mcp_market_coverage_partial_stocks_zero_receipt_misaligned_and_unit_mismatch(
    client, mcp_headers, monkeypatch
):
    expired_period = (datetime.now(MARKET_TZ).date() - timedelta(days=211)).isoformat()

    # 1. Partial missing stocks in ashare_fundamentals
    async def fundamentals_read(code):
        if code == "600999":
            raise ProviderNotFound("missing")
        return (
            Fundamentals(
                ticker=code,
                source="fixture",
                timestamp=1_800_000_000,
                pe_ttm=12.5,
                pb=2.1,
                roe_ttm=0.0,
                net_profit=0.0,
                reporting_period=expired_period,
            ),
            False,
        )

    monkeypatch.setattr(
        mcp_provider, "get_chain", lambda: SimpleNamespace(get_fundamentals=fundamentals_read)
    )
    fund_res = await _mcp(client, mcp_headers, "ashare_fundamentals", {"symbols": ["600519", "600999"]})
    assert fund_res["ok"]
    (fund,) = fund_res["data"]["items"]
    assert fund["symbol"] == "600519"
    assert fund["reporting_period"] == expired_period
    assert fund["reporting_period_expired"] is fund["stale"] is True
    assert fund["roe"] is None and "roe" in fund["unavailable_fields"]
    assert fund["roe_ttm"] == fund["net_profit"] == 0.0
    assert {"roe_ttm", "net_profit"}.isdisjoint(fund["unavailable_fields"])
    assert fund_res["data"]["unavailable_symbols"] == ["600999"]

    # 2. Zero warehouse receipt preserved as numeric 0 with unit and report date
    async def zero_receipt_snapshot(symbol):
        return {
            "symbol": symbol,
            "series_status": "collected",
            "warehouse_receipt": {
                "status": "collected",
                "quantity": 0,
                "change": 0,
                "unit": "吨",
                "data_as_of": "2026-10-19",
                "source_url": "https://example.com/warrants",
            },
        }

    monkeypatch.setattr(mcp_provider.futures, "snapshot", zero_receipt_snapshot)
    snap_res = await _mcp(client, mcp_headers, "futures_snapshot", {"symbol": "CU"})
    assert snap_res["ok"]
    receipt = snap_res["data"]["warehouse_receipt"]
    assert receipt["status"] == "collected"
    assert receipt["quantity"] == 0 and type(receipt["quantity"]) is int
    assert receipt["unit"] == "吨" and receipt["report_date"] == receipt["data_as_of"] == "2026-10-19"

    # 3. Misaligned dates: only same-day spot+futures pairs produce aligned_basis; items[] mirrors observations
    monkeypatch.setattr(futures_spot_history, "_CACHE", {})

    async def read_misaligned(_client, _sem, _symbol, day: date, _deadline):
        if day == date(2026, 11, 18):
            return {"date": day.isoformat(), "status": "not_listed"}
        return {"date": day.isoformat(), "status": "row", "spot": 12.25, "futures": 885.0}

    monkeypatch.setattr(futures_spot_history, "_read_day", read_misaligned)
    spot_res = await _mcp(
        client,
        mcp_headers,
        "futures_spot_history",
        {"symbol": "FG", "start_date": "2026-11-18", "end_date": "2026-11-19", "limit": 10},
    )
    assert spot_res["ok"]
    spot_data = spot_res["data"]
    assert len(spot_data["items"]) == 1
    assert {k: spot_data["items"][0][k] for k in ("date", "price", "unit", "source")} == {
        "date": "2026-11-19",
        "price": 980.0,
        "unit": "元/吨",
        "source": futures_spot_history.SOURCE_NAME,
    }
    assert [b["date"] for b in spot_data["aligned_basis"]] == ["2026-11-19"]
    assert [m["date"] for m in spot_data["missing_dates"]] == ["2026-11-18"]

    # 4. Unit mismatch: incompatible spot/futures ratio fails closed as unit_unverified without mixing units
    monkeypatch.setattr(futures_spot_history, "_CACHE", {})

    async def read_unit_mismatch(_client, _sem, _symbol, day: date, _deadline):
        return {"date": day.isoformat(), "status": "row", "spot": 980.0, "futures": 12.0}

    monkeypatch.setattr(futures_spot_history, "_read_day", read_unit_mismatch)
    bad_unit = await _mcp(
        client,
        mcp_headers,
        "futures_spot_history",
        {"symbol": "CU", "start_date": "2026-11-19", "end_date": "2026-11-19", "limit": 10},
    )
    assert bad_unit["ok"]
    assert bad_unit["data"]["status"] == "spot_history_unavailable"
    assert bad_unit["data"]["error_code"] == "unit_unverified"
    assert bad_unit["data"]["items"] == []
    assert bad_unit["data"]["aligned_basis"] == []


@pytest.mark.parametrize(
    ("symbol", "overview_has_receipt", "inventory_status", "date_provenance"),
    [
        ("TA", True, None, None),
        ("JM", False, "collected", "reported_date"),
        ("SI", False, "collected", "request_parameter"),
        ("SN", False, "inventory_unavailable", None),
        ("CU", False, "timeout", None),
        ("AP", True, None, None),
    ],
)
async def test_mcp_futures_snapshot_falls_back_to_collected_warehouse_receipt(
    client, mcp_headers, monkeypatch, symbol, overview_has_receipt, inventory_status, date_provenance
):
    market_date, warehouse_date = "2026-11-30", "2026-11-23"
    snapshot = {
        "symbol": symbol,
        "status": "partial",
        "warehouse_receipt": {"status": "not_covered"},
        "coverage": {"continuous_series": "collected", "warehouse_receipt": "not_covered"},
        "observation_dates": [market_date],
        "observation_date_gaps": [],
        "date_alignment": "not_compared",
        "cached": True,
    }
    unit = "手" if symbol in {"JM", "SI"} else "吨"
    receipt = {
        "status": "collected",
        "quantity": 0,
        "change": -12,
        "unit": unit,
        "data_as_of": warehouse_date,
    }
    source = {"name": "Fixture", "url": "https://example.com/warehouse"}
    overview_receipt = {**receipt, "source_url": source["url"]}
    monkeypatch.setattr(mcp_provider.futures, "snapshot", AsyncMock(return_value=snapshot))
    monkeypatch.setattr(
        mcp_provider.futures_workspace,
        "peek_cached_universe",
        lambda: (
            {"products": [{"symbol": symbol, "warehouse_receipt": overview_receipt}]}
            if overview_has_receipt
            else None
        ),
    )
    inventory = AsyncMock(
        side_effect=TimeoutError if inventory_status == "timeout" else None,
        return_value={
            **receipt,
            "status": inventory_status,
            "source": source,
            "date_provenance": date_provenance,
            "change_basis": "delta_vs_previous_disclosed_row",
            "cached": False,
        },
    )
    monkeypatch.setattr(mcp_provider.futures_inventory, "snapshot", inventory)

    response = await _mcp(client, mcp_headers, "futures_snapshot", {"symbol": symbol})

    assert response["ok"]
    if inventory_status is None:
        inventory.assert_not_awaited()
    else:
        inventory.assert_awaited_once_with(symbol)
    if inventory_status in {"inventory_unavailable", "timeout"} or symbol == "AP":
        assert response["data"] == snapshot
        return
    data = response["data"]
    assert data["warehouse_receipt"] == {
        **overview_receipt,
        "report_date": warehouse_date,
        **(
            {
                "source_name": source["name"],
                "date_provenance": date_provenance,
                "change_basis": "delta_vs_previous_disclosed_row",
            }
            if not overview_has_receipt
            else {}
        ),
    }
    assert data["coverage"]["warehouse_receipt"] == data["status"] == "collected"
    assert data["cached"] is overview_has_receipt
    if date_provenance == "request_parameter":
        assert data["observation_dates"] == [market_date]
        assert data["observation_date_gaps"] == ["warehouse_receipt"]
        assert data["date_alignment"] == "unverified"
    else:
        assert data["observation_dates"] == [warehouse_date, market_date]
        assert data["date_alignment"] == "mixed"


async def test_mcp_spot_history_items_use_series_unit_and_source_defaults(client, mcp_headers, monkeypatch):
    series = {
        "status": "collected",
        "unit": "元/吨",
        "source": {"name": futures_spot_history.SOURCE_NAME, "url": "https://example.com/spot"},
        "observations": [{"date": "2026-11-19", "price": 980.0}],
        "aligned_basis": [{"date": "2026-11-19", "basis": 95.0, "unit": "元/吨"}],
        "missing_dates": [{"date": "2026-11-18", "status": "not_listed"}],
    }
    monkeypatch.setattr(futures_spot_history, "history", AsyncMock(return_value=series))

    response = await _mcp(client, mcp_headers, "futures_spot_history", {"symbol": "FG"})

    assert response["ok"]
    data = response["data"]
    assert data["items"] == [
        {"date": "2026-11-19", "price": 980.0, "unit": "元/吨", "source": futures_spot_history.SOURCE_NAME}
    ]
    for field in ("observations", "aligned_basis", "missing_dates"):
        assert data[field] == series[field]
