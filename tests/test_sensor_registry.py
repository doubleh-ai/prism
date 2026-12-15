"""Tests for the single declarative sensor registry and MCP metadata projection."""

from __future__ import annotations

import httpx
import pytest

from server import main, mcp_provider
from server.sensor_registry import SENSOR_METADATA, verify_sensor_registry_alignment

TOKEN = "prism-sensor-registry-test-token-0123456789abcdef"


@pytest.fixture
def mcp_headers(monkeypatch):
    monkeypatch.setenv("PRISM_MCP_READ_TOKEN", TOKEN)
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
async def client(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_DATA_DIR", str(tmp_path))
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as session:
        yield session


def test_sensor_registry_aligns_with_mcp_and_native_capabilities():
    report = verify_sensor_registry_alignment()
    assert report["ok"] is True
    assert report["sensor_count"] == 23
    assert set(SENSOR_METADATA) == set(mcp_provider._TOOLS)
    for name, spec in SENSOR_METADATA.items():
        assert spec.title_cn
        assert spec.target_area
        assert spec.payload_fields
        assert spec.category_label_cn
        assert mcp_provider._TOOL_CATEGORIES[name] == spec.category


async def test_mcp_tools_list_and_rest_project_title_and_meta(client, mcp_headers):
    rest = await client.get("/api/internal/mcp/tools", headers=mcp_headers)
    assert rest.status_code == 200
    rest_tools = {row["name"]: row for row in rest.json()["tools"]}
    assert set(rest_tools) == set(SENSOR_METADATA)

    rpc = await client.post(
        "/api/internal/mcp/rpc",
        headers=mcp_headers,
        json={"jsonrpc": "2.0", "id": "meta-check", "method": "tools/list", "params": {}},
    )
    assert rpc.status_code == 200
    rpc_tools = {row["name"]: row for row in rpc.json()["result"]["tools"]}
    assert rpc_tools == rest_tools

    sasac = rpc_tools["ashare_sasac_dividend_screen"]
    assert sasac["title"] == "国资高股息筛选"
    assert sasac["annotations"] == {"readOnlyHint": True, "destructiveHint": False}
    meta = sasac["_meta"]
    assert meta["category"] == "equity"
    assert meta["category_label_cn"] == "A 股与 ETF"
    assert "items" in meta["payload_fields"]
    assert meta["probe_arguments"] == {
        "symbols": ["601088", "601398"],
        "min_dividend_yield_pct": 2.0,
        "limit": 5,
    }
    assert meta["timeout_seconds"] == 25
    assert "ashare_sasac_dividend_screen" in meta["native_capability_ids"]
