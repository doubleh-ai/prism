"""Offline coverage at the web, Native Agent and read-only MCP interfaces."""

import json
from dataclasses import replace
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from server import capabilities, futures_spot_history, internal_tokens, mcp_provider
from server.agent.tools import PLATFORM_TOOLS
from server.database import get_db
from server.market.models import Fundamentals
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
        assert len(result["data"]["tools"]) == 18
        return next(row for row in result["data"]["tools"] if row["name"] == tool)

    assert await tool_health() == {
        "name": tool,
        "status": "idle",
        "calls": 0,
        "last_success_at": None,
        "avg_latency_ms": None,
        "last_latency_ms": None,
        "error_code": None,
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
    async def fundamentals(code):
        return (
            Fundamentals(
                ticker=code,
                source="fixture",
                timestamp=1_800_000_000,
                pe_ttm=0.0,
                net_profit=0.0,
                reporting_period="2026Q3" if code == "600519" else "实时滚动估值",
                stale=code == "600000",
            ),
            code == "600519",
        )

    monkeypatch.setattr(mcp_provider, "get_chain", lambda: SimpleNamespace(get_fundamentals=fundamentals))
    response = await _mcp(client, mcp_headers, "ashare_fundamentals", {"symbols": ["600519", "600000"]})
    observed, snapshot = response["data"]["items"]
    assert observed["reporting_period"] == "2026Q3"
    assert observed["stale"] is True and snapshot["stale"] is True
    assert observed["pe_ttm"] == observed["net_profit"] == 0.0
    assert observed["unavailable_fields"] == ["pe_static", "pb", "ps_ttm", "roe", "revenue", "market_cap"]
    assert snapshot["reporting_period"] is None
    assert snapshot["unavailable_fields"] == [*observed["unavailable_fields"], "reporting_period"]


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
