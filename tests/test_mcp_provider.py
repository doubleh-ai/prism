"""Offline integration tests for the standalone MCP data surface."""

import asyncio
import io
import json
import time
from dataclasses import replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import get_args
from urllib.parse import urlsplit

import pytest

from server import (
    capabilities_mcp,
    dragon_tiger,
    futures,
    futures_equity_bridge,
    futures_global,
    futures_inventory,
    futures_spot_history,
    futures_term_structure,
    futures_workspace,
    internal_tokens,
    market_breadth,
    market_thermometer,
    mcp_provider,
    release,
    source_urls,
)
from server.capabilities import FuturesSymbol, safe_result
from server.database import get_db
from server.event_radar import init_event_radar_db
from server.market import factory
from server.market.cache import MarketCache
from server.market.chain import ProviderChain
from server.market.clock import MARKET_TZ, market_timestamp
from server.market.models import Fundamentals, KLine
from server.market.provider import NoProviderAvailable, ProviderUnavailable
from server.market.series_store import latest_settled_weekday
from server.market.tencent_provider import TencentProvider
from server.private_agent import init_private_agent_db
from server.work_lifecycle import Manager

PREFIX = "/api/internal/mcp"
TOKEN = "synthetic-mcp-read-" + "x" * 32
WRONG_TOKEN = "synthetic-other-role-" + "y" * 32
TOOL_NAMES = {
    "market_thermometer",
    "etf_opportunity_pool",
    "ashare_observations",
    "ashare_quotes",
    "ashare_kline",
    "ashare_kline_batch",
    "market_breadth_sentiment",
    "margin_and_capital_flows",
    "futures_term_structure",
    "ashare_fundamentals",
    "ashare_industry_constituents",
    "ashare_calendar",
    "ashare_sasac_dividend_screen",
    "etf_share_flows",
    "equity_valuation_percentiles",
    "futures_wind_vane",
    "futures_snapshot",
    "supply_chain_bridge",
    "dragon_tiger_overview",
    "global_macro_parity",
    "futures_spot_history",
    "radar_recent_events",
    "circle_public_intel",
    "platform_health_probe",
}


@pytest.fixture
def mcp_headers(monkeypatch):
    monkeypatch.delenv(internal_tokens.DIRECTORY_ENV, raising=False)
    monkeypatch.setenv("PRISM_MCP_READ_TOKEN", TOKEN)
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def clean_tool_telemetry():
    mcp_provider.reset_tool_telemetry_for_tests()
    yield
    mcp_provider.reset_tool_telemetry_for_tests()


@pytest.fixture
def market_fixtures(monkeypatch):
    factory.reset_chain_for_tests()
    monkeypatch.setattr(factory, "MARKET_PROVIDERS", ["tencent"])
    quote_date = date(2026, 10, 19)
    provenance_date = quote_date.isoformat()
    basis = {"status": "collected", "data_as_of": provenance_date, "values": {"basis_rate_pct": 1.2}}
    preview = {"close": 4200, "change_pct": 0.2, "pct_5y": 50, "data_as_of": provenance_date}
    universe = {
        "products": [
            {"symbol": "AU", "name": "黄金", "quote_preview": preview, "basis_preview": basis},
            {"symbol": "IF", "name": "沪深300期货", "quote_preview": preview, "basis_preview": basis},
        ]
    }
    bars = [
        {
            "day": (quote_date - timedelta(days=offset)).isoformat(),
            "open": "10",
            "high": "13",
            "low": "9",
            "close": "11",
            "volume": "100",
        }
        for offset in range(24, 0, -1)
    ]
    bars.append({"day": "invalid", "open": "10", "high": "13", "low": "9", "close": "11", "volume": "100"})
    encoded_bars = json.dumps(bars)

    def quotes(symbols):
        return {
            symbol: {
                "price": 12,
                "name": f"合成行情 {symbol}",
                "status": "available",
                "change_pct": 1.5,
                "volume": 150,
                "turnover_yi": 6,
                "data_timestamp": market_timestamp(provenance_date + " 15:00:00", "%Y-%m-%d %H:%M:%S"),
                "data_as_of": provenance_date + "T15:00:00+08:00",
                "source_url": "https://qt.gtimg.cn/q=" + symbol,
            }
            for symbol in symbols
            if symbol != "000001"
        }

    def futures_universe(*, include_basis=False):
        assert include_basis
        return universe

    async def breadth_summary():
        return market_breadth.summarize_breadth(None)

    market_thermometer.reset_thermometer_caches_for_tests()
    monkeypatch.setattr(market_breadth, "fetch_breadth_summary", breadth_summary)
    monkeypatch.setattr(market_thermometer, "_fetch_quotes", quotes)
    monkeypatch.setattr(market_thermometer.futures_workspace, "universe", futures_universe)
    monkeypatch.setattr(
        TencentProvider, "_fetch_kline_sync", staticmethod(lambda request, timeout: encoded_bars)
    )
    yield basis
    factory.reset_chain_for_tests()


async def call_tool(client, headers, name, arguments=None):
    body = {"name": name}
    if arguments is not None:
        body["arguments"] = arguments
    response = await client.send(client.build_request("POST", f"{PREFIX}/call", headers=headers, json=body))
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True and payload["tool"] == name, payload
    return payload["data"]


def rpc_message(method, params=None, request_id=1):
    message = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        message["params"] = params
    if request_id is not None:
        message["id"] = request_id
    return message


async def rpc_request(client, headers, method, params=None, request_id=1):
    return await client.send(
        client.build_request(
            "POST", f"{PREFIX}/rpc", headers=headers, json=rpc_message(method, params, request_id)
        )
    )


def assert_read_only_tools(tools):
    assert {tool["name"] for tool in tools} == TOOL_NAMES
    assert len(tools) == len(TOOL_NAMES) == 24
    for tool in tools:
        assert tool["annotations"]["readOnlyHint"] is True
        assert tool["annotations"]["destructiveHint"] is False
        assert tool["inputSchema"]["type"] == "object"
        assert tool["inputSchema"]["additionalProperties"] is False


@pytest.mark.parametrize(
    ("operation", "method", "body"),
    [
        ("tools", "GET", None),
        ("call", "POST", {"name": "platform_health_probe"}),
        ("rpc", "POST", rpc_message("ping")),
    ],
)
async def test_all_endpoints_require_configured_bearer(client, monkeypatch, operation, method, body):
    monkeypatch.delenv(internal_tokens.DIRECTORY_ENV, raising=False)
    monkeypatch.delenv("PRISM_MCP_READ_TOKEN", raising=False)

    async def denied(headers):
        request = client.build_request(method, f"{PREFIX}/{operation}", headers=headers, json=body)
        response = await client.send(request)
        assert response.status_code == 401
        assert response.json()["detail"] == "MCP 授权不可用"
        assert response.headers["www-authenticate"] == "Bearer"
        assert TOKEN not in response.text and WRONG_TOKEN not in response.text
        assert not mcp_provider._telemetry

    await denied({"Authorization": f"Bearer {TOKEN}"})
    monkeypatch.setenv("PRISM_MCP_READ_TOKEN", TOKEN)
    await denied({})
    await denied({"Authorization": f"Bearer {WRONG_TOKEN}"})


async def test_disallowed_origin_does_not_echo_request_or_record_a_tool_call(
    client, mcp_headers, monkeypatch
):
    monkeypatch.setattr(mcp_provider.config, "ALLOWED_ORIGINS", ["https://allowed.example.com"])
    origin = "https://untrusted.example.com"
    response = await client.post(
        f"{PREFIX}/call",
        headers={**mcp_headers, "Origin": origin},
        json={"name": "platform_health_probe"},
    )
    assert response.status_code == 403
    assert response.json() == {"detail": "MCP 来源不可用"}
    assert origin not in response.text and TOKEN not in response.text
    assert response.headers["cache-control"] == "no-store"
    assert not mcp_provider._telemetry


async def test_http_lists_closed_read_only_tools(client, mcp_headers):
    response = await client.get(f"{PREFIX}/tools", headers=mcp_headers)
    assert response.status_code == 200
    assert_read_only_tools(response.json()["tools"])


async def test_sasac_screen_caches_valid_empty_results_by_scope(client, mcp_headers, monkeypatch):
    from server.market import state_ownership

    tool = "ashare_sasac_dividend_screen"
    fetches = []

    async def read(**arguments):
        fetches.append(arguments)
        scope = arguments["ownership_scope"]
        unavailable = scope == "local_sasac"
        return {
            "status": "unavailable" if unavailable else "ok",
            "ownership_scope": scope,
            "checked_count": 1,
            "matched_count": 0,
            "items": [],
            "unavailable_symbols": ["600519"] if unavailable else [],
        }

    monkeypatch.setattr(state_ownership, "screen_state_owned_dividend_stocks", read)
    assert mcp_provider._TOOLS[tool].timeout == 25
    arguments = {"symbols": ["600519"]}
    first = await call_tool(client, mcp_headers, tool, arguments)
    assert first["ownership_scope"] == "central_sasac"
    assert first.get("cached") is None
    assert (await call_tool(client, mcp_headers, tool, arguments))["cached"] is True
    assert len(fetches) == 1

    arguments["ownership_scope"] = "local_sasac"
    for _ in range(2):
        result = await call_tool(client, mcp_headers, tool, arguments)
        assert result["ownership_scope"] == "local_sasac"
        assert result["status"] == "unavailable" and not result.get("cached")
    assert len(fetches) == 3

    probe = await call_tool(client, mcp_headers, "platform_health_probe")
    row = next(row for row in probe["tools"] if row["name"] == tool)
    assert row["calls"] == 4
    assert row["status"] == row["error_code"] == "no_data"


@pytest.mark.parametrize("version", ["2024-11-05", "2025-03-26", "2025-06-18"])
async def test_http_mcp_initialize_list_and_call(client, mcp_headers, market_fixtures, version):
    initialized = await rpc_request(client, mcp_headers, "initialize", {"protocolVersion": version})
    assert initialized.status_code == 200
    assert initialized.json()["result"]["protocolVersion"] == version
    assert "tools" in initialized.json()["result"]["capabilities"]

    notification = await rpc_request(client, mcp_headers, "notifications/initialized", request_id=None)
    assert notification.status_code == 202 and not notification.content
    assert (await rpc_request(client, mcp_headers, "ping")).json()["result"] == {}

    listed = await rpc_request(client, mcp_headers, "tools/list", request_id="tools")
    assert listed.json()["id"] == "tools"
    assert_read_only_tools(listed.json()["result"]["tools"])
    called = await rpc_request(
        client, mcp_headers, "tools/call", {"name": "market_thermometer"}, request_id=2
    )
    assert called.json()["id"] == 2
    result = called.json()["result"]
    assert result["isError"] is False
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    thermometer = result["structuredContent"]["data"]
    assert thermometer["status"] == "available"
    assert [row["symbol"] for row in thermometer["futures_wind_vane"]] == ["IF", "AU"]
    assert thermometer["futures_wind_vane"][0]["basis_preview"] == market_fixtures


@pytest.mark.parametrize("ok", [True, False])
async def test_rpc_serialized_text_matches_structured_content(client, mcp_headers, monkeypatch, ok):
    value = {"title": '沪深\n"快照"', "numbers": [0, 1.25, None]}
    result = {"ok": True, "data": value} if ok else mcp_provider._tool_error("timeout", value["title"])

    async def execute(_):
        return result

    monkeypatch.setattr(mcp_provider, "_execute", execute)
    response = await rpc_request(
        client, mcp_headers, "tools/call", {"name": "ashare_quotes"}, request_id='查询\n"1"'
    )
    payload = response.json()
    assert payload["id"] == '查询\n"1"'
    assert response.headers["cache-control"] == "no-store"
    assert payload["result"]["isError"] is not ok
    assert payload["result"]["structuredContent"] == result
    assert payload["result"]["content"] == [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1",
        "//10.0.0.1/x",
        r"\/\/127.0.0.1/x",
        "https%3a//127.0.0.1",
        "https://example.com/x?token=secret",
    ],
)
def test_source_display_fast_path_keeps_unsafe_url_redaction(url):
    message = f"来源 {url}"
    expected = f"来源 {source_urls.HIDDEN_SOURCE_URL}"
    assert source_urls.redact_source_text(message) == expected
    assert source_urls.source_display_payload({message: "公开行情"}) == {expected: "公开行情"}
    assert safe_result("?token=secret") == "?token=[redacted]"


async def test_observations_etf_quotes_and_bars_preserve_provenance(client, mcp_headers, market_fixtures):
    observations = await call_tool(
        client, mcp_headers, "ashare_observations", {"symbols": ["600519", "000001"]}
    )
    priced, missing = observations
    assert priced["symbol"] == "600519" and priced["price"] == 12
    assert priced["ma20"] == 11 and priced["above_ma20"] is True
    assert "symbol=sh600519" in priced["kline_source_url"]
    assert missing["symbol"] == "000001" and missing["status"] == "unavailable" and missing["price"] is None

    etfs = await call_tool(client, mcp_headers, "etf_opportunity_pool")
    gold_etf = next(item for item in etfs if item["symbol"] == "518880")
    assert gold_etf["t0_eligible"] is True and gold_etf["linked_future"] == "AU"
    assert gold_etf["futures_basis"] == market_fixtures

    wind_vane = await call_tool(client, mcp_headers, "futures_wind_vane", {"limit": 1})
    assert len(wind_vane) == 1 and wind_vane[0]["symbol"] == "IF"
    assert wind_vane[0]["basis_preview"] == market_fixtures

    quotes = await call_tool(client, mcp_headers, "ashare_quotes", {"symbols": ["600519"]})
    assert quotes["600519"]["data_as_of"].endswith("+08:00")
    assert quotes["600519"]["source_url"].endswith("600519")

    data = await call_tool(client, mcp_headers, "ashare_kline", {"symbol": "600519", "limit": 5})
    assert data["adjustment"] == "none"
    assert len(data["bars"]) == 5
    assert {key: data["bars"][0][key] for key in ("open", "high", "low", "close", "volume")} == {
        "open": 10,
        "high": 13,
        "low": 9,
        "close": 11,
        "volume": 100,
    }
    assert data["provenance"]["source"] == "sina"
    assert "symbol=sh600519" in data["provenance"]["source_url"]


async def test_adjusted_kline_fails_over_and_preserves_cached_provenance(client, mcp_headers, monkeypatch):
    calls = []
    first_day = date(2026, 1, 1)

    async def failed(ticker, *, period, limit, adjustment):
        calls.append(("primary", ticker, period, limit, adjustment))
        raise ProviderUnavailable("fixture primary unavailable")

    async def secondary(ticker, *, period, limit, adjustment):
        calls.append(("secondary", ticker, period, limit, adjustment))
        return [
            KLine(
                timestamp=market_timestamp((first_day + timedelta(days=offset)).isoformat(), "%Y-%m-%d"),
                open=10,
                high=13,
                low=9,
                close=11,
                volume=100,
                adjustment=adjustment,
            )
            for offset in range(320, -1, -1)
        ]

    fallback = SimpleNamespace(name="secondary", get_kline=secondary)
    chain = ProviderChain(
        [SimpleNamespace(name="primary", get_kline=failed), fallback],
        MarketCache(),
    )
    monkeypatch.setattr(factory, "_chain", chain)
    args = {"symbol": "600519", "limit": 320, "adjustment": "qfq"}
    data = await call_tool(client, mcp_headers, "ashare_kline", args)
    assert calls == [
        ("primary", "600519", "1d", 320, "qfq"),
        ("secondary", "600519", "1d", 320, "qfq"),
        ("primary", "600519", "1d", 320, "none"),
        ("secondary", "600519", "1d", 320, "none"),
    ]
    assert len(data["bars"]) == 320 and data["adjustment"] == "qfq"
    assert data["data_as_of"] == (first_day + timedelta(days=320)).isoformat()
    assert [bar["timestamp"] for bar in data["bars"]] == [
        market_timestamp((first_day + timedelta(days=offset)).isoformat(), "%Y-%m-%d")
        for offset in range(1, 321)
    ]
    assert data["provenance"]["adapter"] == "secondary"
    assert data["provenance"]["adjustment"] == "qfq"
    assert data["provenance"]["stale"] is False
    assert data["bars"][-1]["raw_close"] == 11 and data["bars"][-1]["adj_factor"] == 1

    fallback.get_kline = failed
    from server.database import get_cache_db

    with get_cache_db() as db:
        db.execute("UPDATE market_cache SET expires_at=?", [time.time() - 1])
    stale = await call_tool(client, mcp_headers, "ashare_kline", args)
    assert stale["bars"] == data["bars"]
    assert stale["provenance"] == {**data["provenance"], "stale": True}


async def test_kline_without_providers_is_explicitly_unavailable(client, mcp_headers, monkeypatch):
    monkeypatch.setattr(factory, "_chain", ProviderChain([], MarketCache()))
    data = await call_tool(client, mcp_headers, "ashare_kline", {"symbol": "600519"})
    assert data["status"] == "unavailable"
    assert data["data_as_of"] is None and data["bars"] == []


@pytest.mark.parametrize("adjustment", ["qfq", "hfq"])
async def test_index_adjustment_fallback_for_single_and_batch(client, mcp_headers, monkeypatch, adjustment):
    calls = []
    fixed_now = datetime(2026, 12, 4, 16, 0, tzinfo=MARKET_TZ)
    monkeypatch.setattr("server.market.chain.market_now", lambda: fixed_now)
    last = latest_settled_weekday(fixed_now)
    dates = [
        last - timedelta(days=i) for i in reversed(range(10)) if (last - timedelta(days=i)).weekday() < 5
    ]

    async def upstream(ticker, **kwargs):
        calls.append((ticker, kwargs["adjustment"]))
        if ticker == "600000":
            raise ProviderUnavailable("fixture missing")
        return [
            KLine(
                timestamp=market_timestamp(day.isoformat()),
                open=10,
                high=10,
                low=10,
                close=10,
                volume=100,
                adjustment=kwargs["adjustment"],
            )
            for day in dates
        ][-kwargs["limit"] :]

    chain = ProviderChain([SimpleNamespace(name="fixture", get_kline=upstream)], MarketCache())
    monkeypatch.setattr(factory, "_chain", chain)
    indexes = ["sh000300", "sh000001", "sz399006"]
    for symbol in indexes:
        item = await call_tool(
            client,
            mcp_headers,
            "ashare_kline",
            {"symbol": symbol.upper(), "adjustment": adjustment, "limit": 5},
        )
        assert item["symbol"] == symbol
        assert item["adjustment"] == adjustment and item["effective_adjustment"] == "none"
        assert len(item["bars"]) == 5 and item["cache_hit"] is False

    result = await call_tool(
        client,
        mcp_headers,
        "ashare_kline_batch",
        {
            "symbols": [*indexes, "600519", "600000"],
            "limit": 5,
            "adjustment": adjustment,
        },
    )
    assert result["symbol_count"] == 5
    assert result["cache_hit_count"] == 3
    assert result["unavailable_symbols"] == ["600000"]
    assert result["status"] == "partial"
    assert [row["effective_adjustment"] for row in result["items"]] == ["none"] * 3 + [adjustment] * 2
    assert [row["cache_hit"] for row in result["items"]] == [True] * 3 + [False] * 2
    assert calls[:3] == [(symbol, "none") for symbol in indexes]
    assert [symbol for symbol, _ in calls].count("sh000300") == 1

    warm = await call_tool(
        client, mcp_headers, "ashare_kline_batch", {"symbols": indexes, "limit": 5, "adjustment": adjustment}
    )
    assert warm["cache_hit_count"] == 3
    probe = await call_tool(client, mcp_headers, "platform_health_probe")
    telemetry = {row["name"]: row for row in probe["tools"]}
    assert telemetry["ashare_kline_batch"]["status"] == "cache_hit"
    assert telemetry["ashare_kline_batch"]["calls"] == 2


async def test_largest_batch_has_at_most_sixteen_pending_reads(client, mcp_headers, monkeypatch):
    from server.market import kline_reads

    current = maximum = 0

    async def unavailable(symbol, *, period, limit, adjustment):
        nonlocal current, maximum
        current += 1
        maximum = max(current, maximum)
        await asyncio.sleep(0)
        current -= 1
        return [], False, False

    symbols = [str(600000 + index) for index in range(30)]
    monkeypatch.setattr(kline_reads, "get_chain", lambda: SimpleNamespace(get_kline_with_cache=unavailable))
    result = await call_tool(client, mcp_headers, "ashare_kline_batch", {"symbols": symbols})
    assert result["unavailable_symbols"] == symbols
    assert result["status"] == "unavailable"
    assert maximum == 16


async def test_kline_batch_retains_ready_items_when_one_read_times_out(client, mcp_headers, monkeypatch):
    from server.market import kline_reads

    async def read(symbol, *, period, limit, adjustment):
        if symbol == "sh000300":
            await asyncio.Event().wait()
        bar = KLine(
            timestamp=market_timestamp("2026-02-03"),
            open=10,
            high=13,
            low=9,
            close=11,
            volume=100,
            adjustment=adjustment,
        )
        return [bar], False, True

    monkeypatch.setattr(kline_reads, "_BATCH_SECONDS", 0.01)
    monkeypatch.setattr(kline_reads, "get_chain", lambda: SimpleNamespace(get_kline_with_cache=read))
    batch = await call_tool(
        client, mcp_headers, "ashare_kline_batch", {"symbols": ["sh000300", "600519"], "adjustment": "hfq"}
    )
    assert batch["status"] == "partial" and batch["cache_hit_count"] == 1
    assert batch["unavailable_symbols"] == ["sh000300"]
    assert batch["items"][0]["error_code"] == "source_timeout"
    assert batch["items"][0]["effective_adjustment"] == "none"


async def test_fundamentals_preserve_order_nulls_and_partial_availability(client, mcp_headers, monkeypatch):
    active = max_active = 0
    requested = []
    symbols = ["600519", "000001", "600000", "601318", "600036", "600030", "600887", "600900"]
    timestamp = 1_792_393_200
    reporting_period = (datetime.now(MARKET_TZ).date() - timedelta(days=60)).isoformat()
    source_url = "https://example.com/fundamentals"

    async def get_fundamentals(symbol):
        nonlocal active, max_active
        requested.append(symbol)
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0)
        active -= 1
        if symbol == "000001":
            raise NoProviderAvailable("fixture symbol unavailable")
        stale = symbol == "600000"
        return (
            Fundamentals(
                ticker=symbol,
                name=f"Fixture {symbol}",
                pe_ttm=12.5,
                pb=2,
                revenue=350_000,
                market_cap=1_500_000,
                timestamp=timestamp,
                data_timestamp=None if stale else timestamp - 60,
                reporting_period=reporting_period,
                currency="CNY",
                source="fixture",
                original_source_url=f"{source_url}?token=synthetic" if stale else source_url,
                stale=stale,
            ),
            stale,
        )

    monkeypatch.setattr(factory, "_chain", SimpleNamespace(get_fundamentals=get_fundamentals))
    data = await call_tool(client, mcp_headers, "ashare_fundamentals", {"symbols": [symbols[0], *symbols]})
    assert sorted(requested) == sorted(symbols)
    assert max_active == 6
    assert data["unavailable_symbols"] == ["000001"]
    assert [item["symbol"] for item in data["items"] if item["status"] == "available"] == [
        symbol for symbol in symbols if symbol != "000001"
    ]
    priced = next(item for item in data["items"] if item["symbol"] == "600519")
    assert priced == {
        "symbol": "600519",
        "status": "available",
        "name": "Fixture 600519",
        "pe_ttm": 12.5,
        "pe_static": None,
        "pb": 2,
        "ps_ttm": None,
        "roe": None,
        "revenue": 350_000,
        "net_profit": None,
        "market_cap": 1_500_000,
        "reporting_period": reporting_period,
        "reporting_period_expired": False,
        "latest_quarter": None,
        "report_period": reporting_period,
        "accounting_scope": None,
        "deducted_net_profit_yoy_pct": None,
        "profit_turnaround": None,
        "roe_ttm": None,
        "unavailable_fields": [
            "pe_static",
            "ps_ttm",
            "roe",
            "net_profit",
            "latest_quarter",
            "accounting_scope",
            "deducted_net_profit_yoy_pct",
            "profit_turnaround",
            "roe_ttm",
        ],
        "currency": "CNY",
        "source": "fixture",
        "source_url": source_url,
        "stale": False,
        "data_timestamp": timestamp - 60,
    }
    stale = next(item for item in data["items"] if item["symbol"] == "600000")
    assert stale["stale"] is True and stale["data_timestamp"] == timestamp
    assert stale["source_url"] is None


async def test_futures_snapshot_reads_from_existing_public_cache(client, mcp_headers, monkeypatch):
    snapshot = {
        "symbol": "IF",
        "latest": {"close": 4200},
        "data_as_of": "2026-10-19",
        "source": {"name": "Fixture", "url": "https://example.com/futures"},
    }
    monkeypatch.setattr(futures, "_cache", {"IF": (time.monotonic(), snapshot)})
    assert await call_tool(client, mcp_headers, "futures_snapshot", {"symbol": "IF"}) == {
        **snapshot,
        "cached": True,
        "warehouse_receipt": {
            "status": "not_covered",
            "applicable": False,
            "settlement_type": "cash_settled",
            "reason_code": "cash_settled_no_warrant",
            "reason": futures_inventory.UNCOVERED_REASONS["IF"],
        },
    }


async def test_supply_chain_reads_cached_margins_and_one_live_quote_batch(client, mcp_headers, monkeypatch):
    ferrous = futures_equity_bridge.SUPPLY_CHAINS["ferrous"]
    anchors = [equity.ticker for equity in ferrous.equities]
    today = datetime.now(MARKET_TZ).date().isoformat()
    histories = {
        symbol: [{"date": today, "close": close}]
        for symbol, close in {"RB": 3400, "I": 700, "JM": 1000}.items()
    }
    batches = []
    universe_calls = []

    def universe(*, include_basis):
        universe_calls.append(include_basis)
        return {
            "products": [
                {"symbol": "RB", "quote_preview": {"close": 3400, "change_pct": 3.5, "data_as_of": today}},
                {"symbol": "I", "quote_preview": {"close": 700, "change_pct": 2.5, "data_as_of": today}},
                {"symbol": "AU", "quote_preview": {"status": "cached", "close": 4200, "change_pct": -8.0}},
            ]
        }

    async def quotes(symbols):
        batches.append(symbols)
        return {anchors[0]: {"status": "available", "price": 30, "change_pct": -0.5}}

    monkeypatch.setattr(futures_workspace, "universe", universe)
    monkeypatch.setattr(futures, "series_history", histories.get)
    monkeypatch.setattr(market_thermometer, "fetch_autopilot_quotes", quotes)
    monkeypatch.setattr(factory, "_chain", ProviderChain([], MarketCache()))

    data = await call_tool(client, mcp_headers, "supply_chain_bridge", {"symbol": "RB"})
    assert universe_calls == [True] and batches == [anchors]
    assert data["status"] == "available" and len(data["chains"]) == 1
    result = data["chains"][0]
    assert result["chain_id"] == "ferrous" and result["chain_name"] == ferrous.name
    assert result["industry_category"] == ferrous.industry_category
    assert result["transmission_note"] == ferrous.transmission_note
    assert "I" in result["upstream_futures"] and "RB" in result["downstream_futures"]
    assert [item["symbol"] for item in result["equities"]] == anchors
    assert result["equities"][0]["price"] == 30
    assert result["equities"][0]["role"] == ferrous.equities[0].role
    assert result["equities"][0]["stage"] == "upstream"
    assert result["equities"][1]["change_pct"] is None
    assert result["lead_lag"]["status"] == "futures_leading"
    assert result["lead_lag"]["futures_avg_change_pct"] == 3
    assert result["lead_lag"]["equity_avg_change_pct"] == -0.5

    computed = next(margin for margin in result["margins"] if margin["id"] == "rb_raw_margin")
    assert computed["status"] == "collected" and computed["data_as_of"] == today
    assert computed["values"]["current"] == 1780
    preview = next(margin for margin in result["margins"] if margin["id"] == "hc_rb_spread")
    assert preview["status"] == "unavailable" and preview["values"] is None
    assert preview["leg_previews"]["RB"]["price"] == 3400

    unknown = await call_tool(client, mcp_headers, "supply_chain_bridge", {"chain_id": "unknown"})
    assert unknown == {"status": "not_found", "chains": []}
    assert universe_calls == [True] and batches == [anchors]


async def test_supply_chain_checks_observation_freshness_and_prior_close(client, mcp_headers, monkeypatch):
    ferrous = futures_equity_bridge.SUPPLY_CHAINS["ferrous"]
    old_symbol, no_close_symbol, fresh_symbol = [eq.ticker for eq in ferrous.equities[:3]]
    now = datetime.now(MARKET_TZ)
    current = int(now.timestamp())
    day = now.date().isoformat()

    def universe(*, include_basis):
        return {"products": [{"symbol": "RB", "quote_preview": {"change_pct": 3, "data_as_of": day}}]}

    async def quotes(symbols):
        return {}

    chain = ProviderChain([SimpleNamespace(name="fixture")], MarketCache())

    def cache_quote(symbol, observed_at, previous_close):
        chain.cache.set(
            chain._cache_key("quote", "fixture", symbol),
            {"price": 100, "prev_close": previous_close, "change_pct": 0, "data_timestamp": observed_at},
            ttl=300,
        )

    cache_quote(old_symbol, int((now - timedelta(days=20)).timestamp()), 90)
    cache_quote(no_close_symbol, current, None)
    monkeypatch.setattr(factory, "_chain", chain)
    monkeypatch.setattr(futures_workspace, "universe", universe)
    monkeypatch.setattr(futures, "series_history", lambda _: None)
    monkeypatch.setattr(market_thermometer, "fetch_autopilot_quotes", quotes)

    arguments = {"chain_id": "ferrous"}
    data = await call_tool(client, mcp_headers, "supply_chain_bridge", arguments)
    result = data["chains"][0]
    equities = {row["symbol"]: row for row in result["equities"]}
    assert equities[old_symbol]["status"] == "stale" and equities[old_symbol]["price"] == 100
    assert equities[no_close_symbol]["change_pct"] is None
    assert result["lead_lag"]["status"] == "awaiting_quotes"

    cache_quote(fresh_symbol, current, 100)
    futures_equity_bridge._SUPPLY_CHAIN_SWR.clear()
    data = await call_tool(client, mcp_headers, "supply_chain_bridge", arguments)
    lead_lag = data["chains"][0]["lead_lag"]
    assert lead_lag["status"] == "futures_leading"
    assert lead_lag["equity_quote_count"] == 1 and lead_lag["equity_avg_change_pct"] == 0


async def test_radar_and_circle_respect_data_and_visibility_boundaries(client, mcp_headers):
    init_event_radar_db()
    init_private_agent_db()
    now = int(time.time())
    with get_db() as db:
        db.executemany(
            """INSERT INTO radar_events
               (id, source, tier, score, title, body, url, published_at, created_at, cluster_key,
                tickers_json, futures_json)
               VALUES (?, 'fixture', 'T0', 10, ?, 'stored text', 'https://example.com/radar', '2026-10-19',
                       ?, 'test', ?, ?)""",
            [
                ("recent", "First event", now, '["600519"]', '["IF"]'),
                ("old", "Malformed radar fields", now - 5, "broken JSON", '{"wrong": "type"}'),
            ],
        )
        db.executemany(
            """INSERT INTO circle_intel_items
               (id, author, visibility, anonymous, raw_text, headline, created_at, expires_at)
               VALUES (?, ?, ?, ?, 'synthetic intel', ?, ?, ?)""",
            [
                ("private", "private-owner", "private", 0, "Private title", now, now + 60),
                ("anonymous", "anonymous-owner", "circle", 1, "Anonymous title", now - 1, now + 60),
                ("shared", "named-owner", "circle", 0, "Shared title", now - 2, now + 60),
                ("expired", "expired-owner", "circle", 0, "Expired title", now - 3, now - 1),
            ],
        )

    radar = await call_tool(client, mcp_headers, "radar_recent_events", {"limit": 2})
    assert [event["title"] for event in radar] == ["First event", "Malformed radar fields"]
    assert radar[0]["tickers"] == ["600519"] and radar[0]["futures"] == ["IF"]
    assert radar[0]["url"] == "https://example.com/radar" and radar[0]["source"] == "fixture"
    assert radar[1]["tickers"] == radar[1]["futures"] == []

    circle = await call_tool(client, mcp_headers, "circle_public_intel", {"limit": 2})
    assert [row["headline"] for row in circle] == ["Anonymous title", "Shared title"]
    assert all(row["visibility"] == "circle" for row in circle)
    assert circle[1]["author"] == "named-owner"
    assert "anonymous-owner" not in json.dumps(circle) and "private-owner" not in json.dumps(circle)


async def test_radar_filters_event_tier_before_limit_and_projects_safe_verdict(client, mcp_headers):
    init_event_radar_db()
    playbook = {
        "direction": "bullish",
        "tape_verdict": "Cross-asset confirmation",
        "fixture_extra": "not included in the projection",
    }
    now = int(time.time())
    with get_db() as db:
        db.executemany(
            """INSERT INTO radar_events
               (id, source, tier, score, theme, title, body, url, published_at, created_at,
                cluster_key, echo_count, window_tag, playbook_json, tickers_json, futures_json)
               VALUES (?, 'fixture', ?, ?, 'rates', ?, 'stored text', ?, '2026-10-19', ?, 'test',
                       3, 'overnight', ?, '["600519"]', '["IF"]')""",
            [
                (
                    "top",
                    "T0",
                    95,
                    "Top tier",
                    "https://example.com/events/top",
                    now - 2,
                    json.dumps(playbook),
                ),
                ("mid", "T1", 70, "Mid tier", "https://example.com/events/mid", now - 1, "[]"),
                ("low", "T2", 45, "Low tier", "https://example.com/events?token=synthetic", now, "broken"),
            ],
        )
    top = await call_tool(client, mcp_headers, "radar_recent_events", {"min_tier": "T0", "limit": 1})
    assert top == [
        {
            "title": "Top tier",
            "tickers": ["600519"],
            "futures": ["IF"],
            "url": "https://example.com/events/top",
            "source": "fixture",
            "created_at": now - 2,
            "tier": "T0",
            "score": 95,
            "theme": "rates",
            "echo_count": 3,
            "window_tag": "overnight",
            "macro_theme": "汇率与全球流动性",
            "direction": "tailwind",
            "related_assets": [
                {"symbol": "511010", "name": "国债ETF", "asset_kind": "etf", "impact": "tailwind"},
                {"symbol": "513180", "name": "恒生科技ETF", "asset_kind": "etf", "impact": "tailwind"},
                {"symbol": "AU", "name": "黄金", "asset_kind": "futures", "impact": "tailwind"},
            ],
            "tape_verdict": "Cross-asset confirmation",
            "policy_authority_tier": None,
            "has_hard_numbers": False,
        }
    ]
    tier_one = await call_tool(client, mcp_headers, "radar_recent_events", {"min_tier": "T1"})
    assert [row["tier"] for row in tier_one] == ["T1", "T0"]
    tier_two = await call_tool(client, mcp_headers, "radar_recent_events", {"min_tier": "T2"})
    assert [row["tier"] for row in tier_two] == ["T2", "T1", "T0"]
    assert tier_two[0]["url"] is None


async def test_radar_preserves_legacy_event_rows(client, mcp_headers):
    with get_db() as db:
        db.execute("DROP TABLE IF EXISTS radar_events")
        db.execute(
            """CREATE TABLE radar_events
               (id TEXT PRIMARY KEY, source TEXT, title TEXT, url TEXT,
                created_at REAL, tickers_json TEXT, futures_json TEXT)"""
        )
        db.execute(
            """INSERT INTO radar_events VALUES
               ('legacy', 'fixture', 'Legacy event', 'https://example.com/events/legacy', 10, '[]', '[]')"""
        )
    assert await call_tool(client, mcp_headers, "radar_recent_events") == [
        {
            "title": "Legacy event",
            "tickers": [],
            "futures": [],
            "url": "https://example.com/events/legacy",
            "source": "fixture",
            "created_at": 10,
            "policy_authority_tier": None,
            "has_hard_numbers": False,
            "macro_theme": None,
            "direction": "neutral",
            "related_assets": [],
        }
    ]


async def test_absent_optional_tables_are_not_created_by_tools(client, mcp_headers):
    with get_db() as db:
        db.execute("DROP TABLE IF EXISTS radar_events")
        db.execute("DROP TABLE IF EXISTS circle_intel_items")
    assert await call_tool(client, mcp_headers, "radar_recent_events") == []
    assert await call_tool(client, mcp_headers, "circle_public_intel") == []
    with get_db() as db:
        assert (
            db.execute(
                "SELECT name FROM sqlite_master WHERE name IN ('radar_events', 'circle_intel_items')"
            ).fetchall()
            == []
        )


@pytest.mark.parametrize("kind", ["ashare", "futures", "both"])
async def test_dragon_tiger_overview_bounds_each_selected_board(client, mcp_headers, monkeypatch, kind):
    calls = []
    day = "2026-10-19"
    source_url = "https://example.com/stock-rankings"
    stocks = {
        "trade_date": day,
        "source": {"name": "Fixture stock rankings", "url": source_url},
        "summary": {"inst_buy_stocks": 2},
        "items": [
            {"ticker": "600519", "inst_net_amt": 500_000, "retail_concentration_alert": "high"},
            {"ticker": "000001", "inst_net_amt": 100_000},
        ],
    }
    commodities = {
        "data_as_of": day,
        "summary": {"bull_leader": {"symbol": "AU", "net_chg": 400}},
        "items": [
            {"symbol": "AU", "net_chg": 400, "source_url": "https://example.com/futures?token=synthetic"},
            {"symbol": "RB", "net_chg": -300},
        ],
    }

    async def ashare(target_date):
        calls.append(("ashare", target_date))
        return stocks

    async def futures_board():
        calls.append(("futures", None))
        return commodities

    monkeypatch.setattr(dragon_tiger, "fetch_ashare_lhb", ashare)
    monkeypatch.setattr(dragon_tiger, "fetch_futures_lhb", futures_board)
    result = await call_tool(
        client, mcp_headers, "dragon_tiger_overview", {"kind": kind, "date": day, "limit": 1}
    )
    expected = {"ashare", "futures"} if kind == "both" else {kind}
    assert set(result).intersection({"ashare", "futures"}) == expected
    assert sorted(calls) == sorted((name, day if name == "ashare" else None) for name in expected)
    if "ashare" in result:
        assert result["ashare"]["trade_date"] == day
        assert result["ashare"]["source"]["url"] == source_url
        assert result["ashare"]["summary"]["inst_buy_stocks"] == 2
        assert result["ashare"]["items"] == stocks["items"][:1]
    if "futures" in result:
        assert result["futures"]["data_as_of"] == day
        assert result["futures"]["summary"]["bull_leader"] == {"symbol": "AU", "net_chg": 400}
        assert len(result["futures"]["items"]) == 1
        assert result["futures"]["items"][0]["net_chg"] == 400
        assert result["futures"]["items"][0]["source_url"] is None
    assert len(stocks["items"]) == len(commodities["items"]) == 2


async def test_global_macro_parity_all_benchmarks_and_cross_spreads(client, mcp_headers, monkeypatch):
    day = "2026-10-19"
    prices = {"CL": 80, "OIL": 85, "GC": 2400, "SI": 30, "HG": 450, "CAD": 9900}
    quote_calls = 0

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 19, 16, tzinfo=MARKET_TZ).astimezone(tz)

    monkeypatch.setattr(futures_global, "datetime", Clock)
    stamp = {
        "data_as_of": day,
        "quote_time": "16:00:00",
        "collected_at": Clock.now(MARKET_TZ).isoformat(),
        "source": {"name": "fixture"},
    }
    monkeypatch.setitem(futures_global._quote_cache, "fx", {**stamp, "rate": 7.1})

    async def quotes():
        nonlocal quote_calls
        quote_calls += 1
        return {
            code: {
                **stamp,
                "code": code,
                "quote_unit": futures_global.GLOBAL_BENCHMARKS[code].quote_unit,
                "price": price,
                "change_pct": 1.5,
            }
            for code, price in prices.items()
        }, 7.1

    monkeypatch.setattr(futures_global, "refresh_global_quotes", quotes)
    data = await call_tool(client, mcp_headers, "global_macro_parity")
    assert quote_calls == 1 and data["usdcnh"] == 7.1
    items = {item["code"]: item for item in data["items"]}
    assert set(items) == set(futures_global.GLOBAL_BENCHMARKS)
    wti = items["CL"]
    assert wti["name"] and wti["exchange"] == "NYMEX" and wti["role_note"]
    assert wti["quote_unit"] == "美元/桶" and "SC" in wti["domestic_symbols"]
    assert (wti["price"], wti["change_pct"], wti["data_as_of"]) == (80, 1.5, day)
    assert items["NG"].get("price") is None
    assert len(data["cross_spreads"]) == 3
    spread_values = {item["value"] for item in data["cross_spreads"]}
    assert {"+5.00 美元/桶", "80.0 倍", "+20.8 美元/吨"} == spread_values


async def test_global_macro_parity_for_domestic_symbol_preserves_linkage(client, mcp_headers, monkeypatch):
    parity = {"rmb_equiv": 70100, "rmb_unit": "元/吨", "note": "Fixture import parity"}
    spread = {"label": "Fixture copper spread", "value": "+20.8 美元/吨"}

    async def linkage(symbol):
        assert symbol == "CU"
        return {
            "status": "collected",
            "usdcnh": 7.1,
            "items": [
                {
                    "code": "CAD",
                    "parity": parity,
                    "source_url": "https://example.com/copper?token=synthetic",
                }
            ],
            "cross_spreads": [spread],
        }

    monkeypatch.setattr(futures_global, "read_global_linkage", linkage)
    data = await call_tool(client, mcp_headers, "global_macro_parity", {"symbol": "CU"})
    assert data["status"] == "collected" and data["usdcnh"] == 7.1
    assert data["cross_spreads"] == [spread]
    assert data["items"][0]["code"] == "CAD" and data["items"][0]["parity"] == parity
    assert "token=synthetic" not in json.dumps(data)


@pytest.mark.parametrize(
    ("series_key", "limit"),
    [("observations", 600), ("points", 5), ("rows", 5), ("aligned_basis", 5), ("missing_dates", 5)],
)
async def test_futures_spot_history_returns_latest_bounded_observations(
    client, mcp_headers, monkeypatch, series_key, limit
):
    first_day = date(2024, 1, 1)
    observations = [
        {"date": (first_day + timedelta(days=offset)).isoformat(), "price": 70000 + offset}
        for offset in range(620)
    ]
    start, end = observations[0]["date"], observations[-1]["date"]
    source_url = "https://example.com/spot-history"
    result = {
        "status": "collected",
        "unit": "元/吨",
        "last_date": end,
        "source": {"name": "Fixture spot series", "url": source_url},
        series_key: observations,
    }
    if series_key != "observations":
        result.update(data_as_of=end, source_url=f"{source_url}?token=synthetic")

    async def history(symbol, start_date, end_date):
        assert (symbol, start_date, end_date) == ("CU", start, end)
        return result

    monkeypatch.setattr(futures_spot_history, "history", history)
    data = await call_tool(
        client,
        mcp_headers,
        "futures_spot_history",
        {"symbol": "CU", "start_date": start, "end_date": end, "limit": limit},
    )
    assert data[series_key] == observations[-limit:]
    assert data["status"] == "collected" and data["unit"] == "元/吨"
    assert data["data_as_of"] == end
    assert data["source_url"] == (source_url if series_key == "observations" else None)
    assert len(result[series_key]) == 620


async def test_spot_history_reuses_collected_results_with_the_same_limit(monkeypatch):
    loads = 0

    async def history(symbol, start_date, end_date):
        nonlocal loads
        loads += 1
        if loads == 1:
            return {"status": "unavailable"}
        return {"status": "collected", "observations": [{"price": price} for price in range(10)]}

    monkeypatch.setattr(futures_spot_history, "history", history)
    read = mcp_provider.futures_spot_history_read
    assert (await read("CU", None, None, 5))["status"] == "unavailable"
    collected = await read("CU", None, None, 5)
    assert await read("CU", None, None, 5) == collected
    assert loads == 2
    assert len((await read("CU", None, None, 8))["items"]) == 8
    assert loads == 3


async def test_health_probe_only_reports_aggregate_diagnostics(client, mcp_headers, monkeypatch, tmp_path):
    revision_path = tmp_path / "revision"
    revision = "a" * 40
    revision_path.write_text(revision, encoding="utf-8")
    monkeypatch.setattr(release, "DEPLOY_REVISION_PATH", revision_path)
    now = int(time.time())
    with get_db() as db:
        db.executemany(
            """INSERT INTO diagnostic_events (username, kind, severity, message, fingerprint,
                                              first_seen, last_seen)
               VALUES ('diagnostic-user', 'test', ?, 'diagnostic-detail', 'fingerprint', ?, ?)""",
            [
                ("error", now - 50, now),
                ("warning", now - 50, now),
                ("error", now - 90000, now - 90000),
            ],
        )
    probe = await call_tool(client, mcp_headers, "platform_health_probe")
    assert probe == {
        "status": "ready",
        "version": release.APP_VERSION,
        "deployed_revision": revision,
        "diagnostics_24h_errors": 1,
        "latency_warning_ms": 800,
        "timestamp": probe["timestamp"],
        "tools": [
            {
                "name": name,
                "status": "idle",
                "calls": 0,
                "last_success_at": None,
                "latency_ms": None,
                "avg_latency_ms": None,
                "last_latency_ms": None,
                "cold_latency_ms": None,
                "warm_latency_ms": None,
                "last_cache_hit": None,
                "latency_warning": False,
                "error_code": None,
                "retryable": None,
            }
            for name in mcp_provider._TOOLS
        ],
    }
    assert isinstance(probe["timestamp"], int) and now <= probe["timestamp"] <= int(time.time())


def test_health_probe_error_count_cache_expires_and_resets(monkeypatch, tmp_path):
    from server import database

    clock = SimpleNamespace(monotonic=lambda: 10.0, time=time.time)
    monkeypatch.setattr(mcp_provider, "time", clock)
    assert mcp_provider._TOOLS["platform_health_probe"].timeout == 3

    def insert_error():
        now = int(time.time())
        with get_db() as db:
            db.execute(
                """INSERT INTO diagnostic_events (username, kind, severity, message, fingerprint,
                                                  first_seen, last_seen)
                   VALUES ('diagnostic-user', 'test', 'critical', 'detail', 'fingerprint', ?, ?)""",
                [now, now],
            )

    def count():
        return mcp_provider.platform_health_probe()["diagnostics_24h_errors"]

    assert count() == 0
    insert_error()
    assert count() == 0
    clock.monotonic = lambda: 12.0
    assert count() == 1
    insert_error()
    assert count() == 1
    mcp_provider.reset_tool_telemetry_for_tests()
    assert count() == 2

    database.reset_connection()
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "other.db")
    assert count() == 0


async def test_warm_health_probe_reads_without_a_worker_or_filesystem(monkeypatch):
    monkeypatch.setattr(mcp_provider, "_read_deployed_revision", lambda: "a" * 40)
    cold = mcp_provider.platform_health_probe()
    assert cold["diagnostics_24h_errors"] == 0

    def unexpected_io(*args, **kwargs):
        pytest.fail("warm health probe used blocking I/O")

    monkeypatch.setattr(mcp_provider, "_read_database", unexpected_io)
    monkeypatch.setattr(mcp_provider, "get_db", unexpected_io)
    monkeypatch.setattr(mcp_provider, "_read_deployed_revision", unexpected_io)
    warm = await mcp_provider._TOOLS["platform_health_probe"].read()
    assert warm["diagnostics_24h_errors"] == 0 and warm["deployed_revision"] == cold["deployed_revision"]


def test_futures_overview_cache_respects_reader_identity_ttl_and_telemetry_reset(monkeypatch):
    clock = SimpleNamespace(ticks=100.0)
    monkeypatch.setattr(futures_workspace, "time", SimpleNamespace(monotonic=lambda: clock.ticks))
    reads = []

    def reader(*, include_basis):
        assert include_basis is True
        reads.append("original")
        return {"products": []}

    def replacement(*, include_basis):
        assert include_basis is True
        reads.append("replacement")
        return {"products": [{"symbol": "CU"}]}

    monkeypatch.setattr(futures_workspace, "universe", reader)
    cached = futures_workspace.cached_universe_with_basis
    first = cached()
    clock.ticks = 114.99
    assert cached() is first
    clock.ticks = 115.0
    assert cached() is not first

    monkeypatch.setattr(futures_workspace, "universe", replacement)
    assert cached()["products"] == [{"symbol": "CU"}]
    mcp_provider.reset_tool_telemetry_for_tests()
    assert cached()["products"] == [{"symbol": "CU"}]
    assert reads == ["original", "original", "replacement", "replacement"]


async def test_futures_wind_vane_reads_a_warm_universe_without_worker(monkeypatch):
    products = [{"symbol": "CU", "quote_preview": {"close": 100, "data_as_of": "2026-10-19"}}]
    monkeypatch.setattr(
        futures_workspace,
        "_universe_cache",
        (futures_workspace.universe, time.monotonic() + 10, {"products": products}),
    )

    def no_worker():
        raise AssertionError("warm universe should be read on the event loop")

    monkeypatch.setattr(mcp_provider, "get_manager", no_worker)
    [preview] = await mcp_provider.futures_wind_vane(1)
    assert (preview["symbol"], preview["price"], preview["data_as_of"]) == ("CU", 100, "2026-10-19")


@pytest.mark.parametrize("fundamentals_ready", [True, False])
async def test_futures_wind_vane_waits_only_while_initial_fundamentals_are_loading(
    monkeypatch, fundamentals_ready
):
    overview = {"products": [{"symbol": "CU", "quote_preview": {"close": 100, "data_as_of": "2026-10-19"}}]}
    clock = SimpleNamespace(elapsed_ms=0)
    monkeypatch.setattr(mcp_provider, "time", SimpleNamespace(monotonic=lambda: clock.elapsed_ms / 1000))
    monkeypatch.setattr(futures_workspace, "_overview_fundamentals", None)
    monkeypatch.setattr(futures_workspace, "_refreshing", True)

    def peek():
        return overview if futures_workspace._overview_fundamentals is not None else None

    async def sleep(delay):
        assert delay == 0.05
        clock.elapsed_ms += 50
        assert clock.elapsed_ms <= 5000
        if fundamentals_ready and clock.elapsed_ms == 100:
            monkeypatch.setattr(futures_workspace, "_overview_fundamentals", {})

    fallback_calls = []

    async def run_blocking(pool, read):
        assert pool == "market" and read is futures_workspace.cached_universe_with_basis
        fallback_calls.append(clock.elapsed_ms)
        return overview

    monkeypatch.setattr(futures_workspace, "peek_cached_universe", peek)
    monkeypatch.setattr(mcp_provider, "asyncio", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(mcp_provider, "get_manager", lambda: SimpleNamespace(run_blocking=run_blocking))

    [preview] = await mcp_provider.futures_wind_vane(1)
    assert preview["symbol"] == "CU"
    assert clock.elapsed_ms == (100 if fundamentals_ready else 5000)
    assert fallback_calls == ([] if fundamentals_ready else [5000])


async def test_futures_wind_vane_reads_a_cold_idle_universe_without_manager(monkeypatch):
    monkeypatch.setattr(futures_workspace, "_refreshing", False)
    monkeypatch.setattr(futures_workspace, "_overview_fundamentals", None)

    def read():
        return {"products": [{"symbol": "CU", "quote_preview": {"close": 100, "data_as_of": "2026-10-19"}}]}

    def unexpected_manager():
        pytest.fail("an idle refresh should not require the lifecycle manager")

    monkeypatch.setattr(futures_workspace, "cached_universe_with_basis", read)
    monkeypatch.setattr(mcp_provider, "get_manager", unexpected_manager)
    [preview] = await mcp_provider.futures_wind_vane(1)
    assert preview["symbol"] == "CU"


@pytest.mark.parametrize("disable, token", [(True, TOKEN), (False, "")])
async def test_sensor_warmer_requires_a_token_and_enabled_config(monkeypatch, disable, token):
    monkeypatch.setenv("PRISM_DISABLE_MCP_WARMER", "1" if disable else "0")
    monkeypatch.setattr(mcp_provider, "load_tokens", lambda: {"mcp_read": token})
    async with asyncio.timeout(0.1):
        await mcp_provider.run_mcp_sensor_warmer_loop(None)


async def test_sensor_warmer_prioritizes_health_probe_samples(monkeypatch):
    monkeypatch.setenv("PRISM_DISABLE_MCP_WARMER", "0")
    monkeypatch.setattr(mcp_provider, "load_tokens", lambda: {"mcp_read": TOKEN})
    etfs = [symbol for symbol, _, _ in market_thermometer.ETF_POOL][:12]
    equities = ["600001", etfs[0], "600000", "600000", *(f"{code:06}" for code in range(600002, 600060))]
    bridge = {"chains": [{"equities": [{"symbol": symbol} for symbol in equities]}]}
    stages = []
    budgets = []

    async def stage(manager, *readers, timeout=12):
        stages.append(readers)
        budgets.append(timeout)
        return [None, None, bridge] if len(stages) == 1 else []

    async def sleep(_):
        if stages:
            monkeypatch.setenv("PRISM_DISABLE_MCP_WARMER", "1")

    monkeypatch.setattr(mcp_provider, "_warm_sensor_stage", stage)
    monkeypatch.setattr(mcp_provider, "asyncio", SimpleNamespace(sleep=sleep))
    manager = SimpleNamespace(observe=lambda: {"state": "running"})
    await mcp_provider.run_mcp_sensor_warmer_loop(manager)

    _, equity_reads, futures_reads = stages
    assert budgets == [12, 12, mcp_provider._CALL_TIMEOUT]
    samples = equity_reads[0].keywords["symbols"]
    assert samples[0] == "600000"
    assert len(set(samples)) == len(samples) == 25
    for tool in (
        market_thermometer.fetch_symbol_observations,
        mcp_provider.ashare_fundamentals,
        mcp_provider.ashare_calendar_read,
        mcp_provider.equity_valuation_percentiles_read,
        mcp_provider.fetch_margin_and_capital_flows,
    ):
        assert any(read.func is tool and read.keywords["symbols"][0] == "600000" for read in equity_reads)
        assert [
            read.keywords["symbols"]
            for read in equity_reads
            if read.func is tool and "600000" not in read.keywords["symbols"]
        ] == [[f"{code:06}" for code in range(start, start + 20)] for start in (600013, 600033)]
    assert any(
        read.func is mcp_provider.fetch_margin_and_capital_flows and read.keywords == {"symbols": ["600000"]}
        for read in equity_reads
    )
    assert futures_reads[0].func is mcp_provider.futures_snapshot_read and futures_reads[0].args == ("CU",)
    assert tuple(
        read.args[0] for read in futures_reads if read.func is mcp_provider.futures_snapshot_read
    ) == ("CU", "AL", "AU", "AG", "RB", "JM", "TA", "SA", "FG", "SP", "M", "LC", "SC")
    assert any(
        read.func is mcp_provider.futures_spot_history_read and read.args == ("CU", None, None, 30)
        for read in futures_reads
    )
    assert any(
        read.func is mcp_provider.ashare_kline_batch
        and read.keywords
        == {"symbols": ["600000", "sh000300"], "period": "daily", "limit": 30, "adjustment": "qfq"}
        for read in futures_reads
    )


async def test_sensor_warmer_reads_linked_futures_from_the_bridge(monkeypatch):
    monkeypatch.setenv("PRISM_DISABLE_MCP_WARMER", "0")
    monkeypatch.setattr(mcp_provider, "load_tokens", lambda: {"mcp_read": TOKEN})
    bridge = {
        "chains": [
            {"equities": [{"symbol": "600001", "linked_future": "IF"}, {"symbol": "600002"}]},
            {
                "equities": [
                    {"symbol": "600003", "linked_future": "EC"},
                    {"symbol": "600004", "linked_future": "IF"},
                    {"symbol": "600005", "linked_future": "CU"},
                    {"symbol": "600006", "linked_future": "unknown"},
                    {"symbol": "600007", "linked_future": 42},
                    {"symbol": "600008", "linked_future": "NI"},
                ]
            },
        ]
    }
    stages = []

    async def stage(manager, *readers, timeout=12):
        stages.append(readers)
        return [None, None, bridge] if len(stages) == 1 else []

    async def sleep(_):
        if stages:
            monkeypatch.setenv("PRISM_DISABLE_MCP_WARMER", "1")

    monkeypatch.setattr(mcp_provider, "_warm_sensor_stage", stage)
    monkeypatch.setattr(mcp_provider, "asyncio", SimpleNamespace(sleep=sleep))
    await mcp_provider.run_mcp_sensor_warmer_loop(SimpleNamespace(observe=lambda: {"state": "running"}))

    core, _, reads = stages
    assert core[2] is futures_equity_bridge.fetch_supply_chain_bridge
    assert reads[0].func is mcp_provider.futures_snapshot_read and reads[0].args == ("CU",)
    expected = ("CU", "AL", "AU", "AG", "RB", "JM", "TA", "SA", "FG", "SP", "M", "LC", "SC", "IF", "EC", "NI")
    assert (
        tuple(read.args[0] for read in reads if read.func is mcp_provider.futures_snapshot_read) == expected
    )
    [term_structure] = [read for read in reads if read.func is futures_term_structure.snapshot]
    assert term_structure.args == (list(dict.fromkeys(("CU", "RB", "AU", *expected))),)


async def test_sensor_warmer_cancels_active_reads_and_starts_no_more_during_drain():
    manager = Manager()
    cancelled = asyncio.Event()
    later = []

    async def read():
        manager.begin_drain(manager.ticket())
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    async def another():
        later.append(True)

    async with asyncio.timeout(2):
        assert await mcp_provider._warm_sensor_stage(manager, read, another) == [None]
    assert cancelled.is_set() and not later
    assert await manager.wait_drained(timeout=0)
    manager.close_development()


@pytest.mark.parametrize(("failure", "retryable"), [("timeout", True), ("no_data", False)])
async def test_large_futures_term_structure_reports_health_probe_lifecycle(
    client, mcp_headers, monkeypatch, failure, retryable
):
    tool = "futures_term_structure"
    varieties = get_args(FuturesSymbol)
    symbols = list(varieties[:25])
    assert len(symbols) == len(set(symbols)) == 25
    clock = SimpleNamespace(ticks=10.0, wall=100)
    monkeypatch.setattr(
        mcp_provider, "time", SimpleNamespace(monotonic=lambda: clock.ticks, time=lambda: clock.wall)
    )
    loads = []

    async def read_symbol(client, symbol, today, candidates, deadline):
        loads.append(symbol)
        return {"symbol": symbol, "status": "available", "stale": False, "error_code": None}

    monkeypatch.setattr(futures_term_structure, "_symbol", read_symbol)
    reads = iter([(0.35, "success"), (0.01, "success"), (0.801, failure), (0.015, "success")])

    async def read(symbols):
        duration, outcome = next(reads)
        clock.ticks += duration
        if outcome == "timeout":
            raise TimeoutError
        if outcome == "no_data":
            return {"items": []}
        return await futures_term_structure.snapshot(symbols)

    monkeypatch.setitem(mcp_provider._TOOLS, tool, replace(mcp_provider._TOOLS[tool], read=read))

    async def health():
        probe = await call_tool(client, mcp_headers, "platform_health_probe")
        return next(row for row in probe["tools"] if row["name"] == tool)

    arguments = {"symbols": symbols}
    first = await call_tool(client, mcp_headers, tool, arguments)
    assert [row["symbol"] for row in first["items"]] == symbols
    assert first["symbol_count"] == 25 and first["cached"] is False
    initial = await health()
    assert (initial["status"], initial["calls"], initial["last_success_at"]) == ("healthy", 1, 100)

    clock.wall += 1
    second = await call_tool(client, mcp_headers, tool, arguments)
    assert second["items"] == first["items"] and second["cached"] is True
    assert sorted(loads) == sorted(symbols)
    cached = await health()
    assert cached["status"] == "cache_hit"
    assert (cached["cold_latency_ms"], cached["warm_latency_ms"]) == (350, 10)

    clock.wall += 1
    response = await client.post(
        f"{PREFIX}/call", headers=mcp_headers, json={"name": tool, "arguments": arguments}
    )
    assert response.json()["ok"] is (failure == "no_data")
    failed = await health()
    assert (failed["status"], failed["error_code"], failed["retryable"]) == (failure, failure, retryable)
    assert (failed["latency_ms"], failed["latency_warning"], failed["last_success_at"]) == (801, True, 101)

    clock.wall += 1
    await call_tool(client, mcp_headers, tool, {"symbols": list(varieties[25:50])})
    recovered = await health()
    assert (recovered["status"], recovered["error_code"], recovered["last_success_at"]) == (
        "recovered",
        None,
        103,
    )
    assert (recovered["cold_latency_ms"], recovered["warm_latency_ms"], recovered["calls"]) == (350, 10, 4)


@pytest.mark.parametrize(
    ("outcome", "state", "code", "retryable"),
    [
        (TimeoutError("upstream context https://example.com/dependency"), "timeout", "timeout", True),
        (RuntimeError("upstream context https://example.com/dependency"), "error", "unavailable", True),
        ({}, "no_data", "no_data", False),
        ({"items": []}, "no_data", "no_data", False),
        ([], "no_data", "no_data", False),
    ],
)
async def test_tool_latency_and_recovery(client, mcp_headers, monkeypatch, outcome, state, code, retryable):
    tool = "ashare_quotes"
    clock = SimpleNamespace(wall=100, ticks=10.0)
    monkeypatch.setattr(
        mcp_provider, "time", SimpleNamespace(monotonic=lambda: clock.ticks, time=lambda: clock.wall)
    )
    outcomes = iter([({"600519": {"price": 1}}, 0.8), (outcome, 0.801), ({"600519": {"price": 2}}, 0.015)])

    async def read(symbols):
        result, duration = next(outcomes)
        clock.ticks += duration
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setitem(mcp_provider._TOOLS, tool, replace(mcp_provider._TOOLS[tool], read=read))

    async def health():
        probe = await call_tool(client, mcp_headers, "platform_health_probe")
        assert "example.com/dependency" not in json.dumps(probe)
        return next(row for row in probe["tools"] if row["name"] == tool)

    arguments = {"symbols": ["600519"]}
    await call_tool(client, mcp_headers, tool, arguments)
    initial = await health()
    assert initial["status"] == "healthy" and initial["last_success_at"] == 100
    assert initial["latency_ms"] == initial["cold_latency_ms"] == 800
    assert initial["latency_warning"] is False

    clock.wall += 1
    response = await client.post(
        f"{PREFIX}/call", headers=mcp_headers, json={"name": tool, "arguments": arguments}
    )
    body = response.json()
    if isinstance(outcome, Exception):
        assert body["ok"] is False
        assert (body["error"]["code"], body["error"]["retryable"]) == (code, retryable)
        assert str(outcome) not in response.text
    else:
        assert body == {"ok": True, "tool": tool, "data": outcome}
    failed = await health()
    assert (failed["status"], failed["error_code"], failed["retryable"]) == (state, code, retryable)
    assert failed["latency_ms"] == failed["last_latency_ms"] == 801
    assert failed["latency_warning"] is True
    assert failed["cold_latency_ms"] == 800 and failed["warm_latency_ms"] is None
    assert failed["last_success_at"] == 100

    clock.wall += 1
    await call_tool(client, mcp_headers, tool, arguments)
    recovered = await health()
    assert (recovered["status"], recovered["error_code"], recovered["retryable"]) == ("recovered", None, None)
    assert recovered["cold_latency_ms"] == 800 and recovered["warm_latency_ms"] is None
    assert recovered["last_success_at"] == 102 and recovered["latency_warning"] is False


async def test_health_probe_distinguishes_cold_latency_and_cache_hit(client, mcp_headers, monkeypatch):
    tool = "ashare_quotes"
    clock = SimpleNamespace(ticks=20.0)
    monkeypatch.setattr(mcp_provider, "time", SimpleNamespace(monotonic=lambda: clock.ticks, time=time.time))
    outcomes = iter([(False, 0.35), (True, 0.01)])

    async def read(symbols):
        cache_hit, duration = next(outcomes)
        clock.ticks += duration
        return {"600519": {"price": 1}, "cache_hit": cache_hit}

    monkeypatch.setitem(mcp_provider._TOOLS, tool, replace(mcp_provider._TOOLS[tool], read=read))
    for _ in range(2):
        await call_tool(client, mcp_headers, tool, {"symbols": ["600519"]})

    probe = await call_tool(client, mcp_headers, "platform_health_probe")
    health = next(row for row in probe["tools"] if row["name"] == tool)
    assert health["status"] == "cache_hit"
    assert health["cold_latency_ms"] == 350 and health["warm_latency_ms"] == 10
    assert health["latency_ms"] == 10 and health["avg_latency_ms"] == 180
    assert health["retryable"] is None


@pytest.mark.parametrize("recovery_cache_hit", [False, True])
async def test_health_probe_is_exempt_from_quota_and_tracks_recovery(
    client, mcp_headers, monkeypatch, recovery_cache_hit
):
    tool = "ashare_quotes"
    arguments = {"symbols": ["600519"]}
    clock = SimpleNamespace(ticks=10.0, wall=100)
    monkeypatch.setattr(
        mcp_provider, "time", SimpleNamespace(monotonic=lambda: clock.ticks, time=lambda: clock.wall)
    )

    async def read(symbols):
        clock.ticks += 0.01
        return {symbols[0]: {"price": 1}, "cache_hit": recovery_cache_hit and clock.wall > 101}

    monkeypatch.setitem(mcp_provider._TOOLS, tool, replace(mcp_provider._TOOLS[tool], read=read))

    async def health():
        probe = await call_tool(client, mcp_headers, "platform_health_probe")
        return next(row for row in probe["tools"] if row["name"] == tool)

    await call_tool(client, mcp_headers, tool, arguments)
    for _ in range(mcp_provider._CALLS_PER_MINUTE - 1):
        assert mcp_provider._admit_call()
    assert (await health())["status"] == "healthy"

    clock.wall += 1
    response = await client.post(
        f"{PREFIX}/call", headers=mcp_headers, json={"name": tool, "arguments": arguments}
    )
    result = response.json()
    assert result["ok"] is False
    assert (result["error"]["code"], result["error"]["retryable"]) == ("rate_limited", True)
    limited = await health()
    assert (limited["status"], limited["error_code"], limited["retryable"]) == (
        "degraded",
        "rate_limited",
        True,
    )
    assert limited["calls"] == 2 and limited["last_success_at"] == 100
    assert limited["cold_latency_ms"] == 10 and limited["warm_latency_ms"] is None
    quota = mcp_provider.get_mcp_ops_summary()["rate_limit"]
    assert quota["recent_1m_calls"] == mcp_provider._CALLS_PER_MINUTE
    assert quota["rate_limited_since_boot"] == 1

    clock.ticks += 61
    clock.wall += 60
    await call_tool(client, mcp_headers, tool, arguments)
    recovered = await health()
    assert (recovered["status"], recovered["error_code"], recovered["retryable"]) == (
        "recovered",
        None,
        None,
    )
    assert recovered["last_success_at"] == clock.wall and recovered["warm_latency_ms"] == (
        10 if recovery_cache_hit else None
    )
    assert mcp_provider.get_mcp_ops_summary()["rate_limit"]["recent_1m_calls"] == 1


@pytest.mark.parametrize(
    ("outcome", "expected_status", "expected_error"),
    [
        ({"status": "unavailable"}, "no_data", "no_data"),
        ({"status": "available", "stale": True}, "degraded", "stale_data"),
    ],
)
async def test_cache_hit_after_rate_limit_preserves_unavailability(
    client, mcp_headers, monkeypatch, outcome, expected_status, expected_error
):
    tool = "margin_and_capital_flows"
    arguments = {"symbols": ["600519"]}

    async def read(**_):
        return {**outcome, "cache_hit": True}

    monkeypatch.setitem(mcp_provider._TOOLS, tool, replace(mcp_provider._TOOLS[tool], read=read))
    monkeypatch.setattr(mcp_provider, "_admit_call", lambda: False)
    rejected = await client.post(
        f"{PREFIX}/call", headers=mcp_headers, json={"name": tool, "arguments": arguments}
    )
    assert rejected.json()["error"]["code"] == "rate_limited"

    monkeypatch.setattr(mcp_provider, "_admit_call", lambda: True)
    await call_tool(client, mcp_headers, tool, arguments)
    probe = await call_tool(client, mcp_headers, "platform_health_probe")
    row = next(row for row in probe["tools"] if row["name"] == tool)
    assert (row["status"], row["error_code"]) == (expected_status, expected_error)
    assert row["last_cache_hit"] is True
    if expected_status == "no_data":
        assert row["last_success_at"] is None and row["warm_latency_ms"] is None


@pytest.mark.parametrize("cache_hit", [False, True])
async def test_health_probe_records_warm_latency_only_for_cached_stale_reads(
    client, mcp_headers, monkeypatch, cache_hit
):
    tool = "ashare_quotes"
    clock = SimpleNamespace(ticks=20.0)
    monkeypatch.setattr(mcp_provider, "time", SimpleNamespace(monotonic=lambda: clock.ticks, time=time.time))
    outcomes = iter([(False, 0.35), (True, 0.012)])

    async def read(symbols):
        stale, duration = next(outcomes)
        clock.ticks += duration
        return {symbols[0]: {"price": 1}, "stale": stale, "cache_hit": stale and cache_hit}

    monkeypatch.setitem(mcp_provider._TOOLS, tool, replace(mcp_provider._TOOLS[tool], read=read))
    for _ in range(2):
        await call_tool(client, mcp_headers, tool, {"symbols": ["600519"]})

    probe = await call_tool(client, mcp_headers, "platform_health_probe")
    health = next(row for row in probe["tools"] if row["name"] == tool)
    assert (health["status"], health["error_code"]) == ("degraded", "stale_data")
    assert health["cold_latency_ms"] == 350 and health["warm_latency_ms"] == (12 if cache_hit else None)


async def test_quiet_circle_remains_healthy_in_probe_and_ops_summary(client, mcp_headers):
    tool = "circle_public_intel"
    assert await call_tool(client, mcp_headers, tool) == []

    probe = await call_tool(client, mcp_headers, "platform_health_probe")
    health = next(row for row in probe["tools"] if row["name"] == tool)
    assert health["status"] == "healthy" and health["error_code"] is None
    assert isinstance(health["last_success_at"], int)
    summary = mcp_provider.get_mcp_ops_summary()
    assert summary["status"] == "ok" and summary["totals"]["failed_sensors"] == 0


@pytest.mark.parametrize(
    ("fields", "status", "error_code", "last_success_at"),
    [
        ({"latest": {"date": "2026-12-07", "close": 92400}}, "healthy", None, 100),
        ({"warehouse_receipt": {"status": "collected", "quantity": 0}}, "healthy", None, 100),
        ({"items": []}, "no_data", "partial_unavailable", None),
        ({"items": [], "latest": {"date": None, "close": None}}, "no_data", "partial_unavailable", None),
        ({"items": [], "cache_hit": True}, "cache_hit", None, 100),
    ],
)
async def test_health_probe_classifies_partial_futures_snapshots(
    client, mcp_headers, monkeypatch, fields, status, error_code, last_success_at
):
    monkeypatch.setattr(mcp_provider, "time", SimpleNamespace(monotonic=time.monotonic, time=lambda: 100))
    payload = {"symbol": "CU", "status": "partial", **fields}

    async def read(symbol):
        assert symbol == "CU"
        return payload

    monkeypatch.setattr(mcp_provider, "_read_futures_snapshot", read)
    assert await call_tool(client, mcp_headers, "futures_snapshot", {"symbol": "CU"}) == payload
    probe = await call_tool(client, mcp_headers, "platform_health_probe")
    health = next(row for row in probe["tools"] if row["name"] == "futures_snapshot")
    assert (health["status"], health["error_code"], health["last_success_at"]) == (
        status,
        error_code,
        last_success_at,
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"observations": [{"price": 10}]},
        {"quotes": {"600000": {"price": 10}}},
        {"market_margin": {"margin_balance_cny": 0}},
        {"futures_wind_vane": [{"symbol": "CU"}]},
        {"advance_count": 0},
        {"advancers": 0},
        {"sentiment_score": 0},
    ],
)
def test_probe_recognizes_partial_business_payloads(fields):
    assert mcp_provider._observe_result({"status": "partial", **fields}) == ("healthy", None)


def test_probe_keeps_quiet_calendar_and_health_payloads_healthy():
    assert mcp_provider._observe_result({"items": [], "checked_symbols": ["600519"]}, "ashare_calendar") == (
        "healthy",
        None,
    )
    assert mcp_provider._observe_result({}, "platform_health_probe") == ("healthy", None)


@pytest.mark.parametrize(
    ("status", "cached", "stale", "expected"),
    [
        ("ok", False, False, ("healthy", None)),
        ("ok", True, False, ("cache_hit", None)),
        ("partial", False, False, ("healthy", None)),
        ("partial", False, True, ("degraded", "stale_data")),
        ("unavailable", False, False, ("no_data", "no_data")),
    ],
)
def test_probe_classifies_sasac_screen_telemetry(status, cached, stale, expected):
    result = {
        "status": status,
        "checked_count": 2,
        "matched_count": 0,
        "items": [],
        "unavailable_symbols": [] if status == "ok" else ["600519"],
        "cached": cached,
        "stale": stale,
    }
    assert mcp_provider._observe_result(result, "ashare_sasac_dividend_screen") == expected


@pytest.mark.parametrize(
    ("share_day", "quote_day", "status", "flow_status", "cached", "expected"),
    [
        ("2026-12-07", "2026-12-08", "available", "update_lag", False, ("healthy", None)),
        ("2026-12-04", "2026-12-07", "available", "update_lag", False, ("healthy", None)),
        ("2026-12-04", "2026-12-08", "available", "update_lag", True, ("cache_hit", None)),
        ("2026-12-04", "2026-12-09", "available", "update_lag", False, ("degraded", "stale_data")),
        ("2026-12-04", "2026-12-07", "stale", "update_lag", False, ("degraded", "stale_data")),
        ("2026-12-04", "2026-12-07", "available", "unavailable", False, ("degraded", "stale_data")),
        ("2026-12-04", "2026-12-03", "available", "update_lag", False, ("degraded", "stale_data")),
        ("2026-12-04", "invalid", "available", "update_lag", False, ("degraded", "stale_data")),
    ],
)
def test_probe_classifies_etf_share_flow_lag(share_day, quote_day, status, flow_status, cached, expected):
    result = {
        "status": status,
        "stale": True,
        "cached": cached,
        "items": [
            {"date": "2026-12-03", "stale": False, "flow_status": "available"},
            {"date": share_day, "latest_quote_date": quote_day, "stale": True, "flow_status": flow_status},
        ],
    }
    assert mcp_provider._observe_result(result, "etf_share_flows") == expected
    assert mcp_provider._observe_result(result, "futures_term_structure") == ("degraded", "stale_data")


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("ashare_observations", {"symbols": []}),
        ("ashare_observations", {"symbols": ["600519"] * 31}),
        ("ashare_quotes", {"symbols": ["600519"] * 51}),
        ("ashare_kline", {"symbol": "600519", "period": "60m"}),
        ("ashare_kline", {"symbol": "600519", "limit": 501}),
        ("ashare_kline", {"symbol": "600519", "adjustment": "adjusted"}),
        ("ashare_kline_batch", {"symbols": []}),
        ("ashare_kline_batch", {"symbols": ["600519"] * 31}),
        ("ashare_kline_batch", {"symbols": ["600519"], "limit": 4}),
        ("ashare_kline_batch", {"symbols": ["600519"], "period": "1d"}),
        ("market_breadth_sentiment", {"include_sectors": "true"}),
        ("margin_and_capital_flows", {"symbols": []}),
        ("margin_and_capital_flows", {"symbols": ["600519"] * 31}),
        ("margin_and_capital_flows", {"days": 61}),
        ("futures_term_structure", {"symbols": []}),
        ("futures_term_structure", {"symbols": ["AU"] * 81}),
        ("ashare_fundamentals", {"symbols": []}),
        ("ashare_fundamentals", {"symbols": ["600519"] * 21}),
        ("ashare_sasac_dividend_screen", {"symbols": []}),
        ("ashare_sasac_dividend_screen", {"symbols": ["600519"] * 51}),
        ("ashare_sasac_dividend_screen", {"ownership_scope": "any"}),
        ("ashare_sasac_dividend_screen", {"min_dividend_yield_pct": 31}),
        ("ashare_sasac_dividend_screen", {"min_consecutive_years": 21}),
        ("ashare_sasac_dividend_screen", {"exclude_st": "true"}),
        ("ashare_sasac_dividend_screen", {"limit": 0}),
        ("futures_wind_vane", {"limit": "5"}),
        ("circle_public_intel", {"visibility": "private"}),
        ("radar_recent_events", {"limit": 51}),
        ("radar_recent_events", {"min_tier": "T3"}),
        ("futures_snapshot", {"symbol": "not-a-contract"}),
        ("supply_chain_bridge", {"chain_id": "a" * 33}),
        ("dragon_tiger_overview", {"limit": 41}),
        ("dragon_tiger_overview", {"date": "2026/10/19"}),
        ("global_macro_parity", {"symbol": "not-a-contract"}),
        ("futures_spot_history", {"symbol": "CU", "limit": 601}),
        ("futures_spot_history", {"symbol": "CU", "end_date": "20261019"}),
        ("futures_spot_history", {"symbol": "CU", "start_date": "2026-10-20", "end_date": "2026-10-19"}),
        ("platform_health_probe", {"url": "https://example.com"}),
        ("sql", {"query": "SELECT 1"}),
    ],
)
async def test_call_rejects_unlisted_tools_and_invalid_arguments(client, mcp_headers, name, arguments):
    response = await client.post(
        f"{PREFIX}/call", headers=mcp_headers, json={"name": name, "arguments": arguments}
    )
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error"]["code"] == ("invalid_arguments" if name in TOOL_NAMES else "unknown_tool")
    assert payload["error"]["retryable"] is False
    assert payload["error"]["message"]


async def test_closed_call_envelope_and_rpc_invalid_params(client, mcp_headers):
    response = await client.post(
        f"{PREFIX}/call", headers=mcp_headers, json={"name": "platform_health_probe", "conv_id": "1"}
    )
    assert response.status_code == 422 or response.json().get("ok") is False
    rpc = await rpc_request(
        client, mcp_headers, "tools/call", {"name": "platform_health_probe", "arguments": []}
    )
    assert rpc.json()["error"]["code"] == -32602


async def test_tool_timeout_returns_structured_failure(client, mcp_headers, monkeypatch):
    async def blocked_kline(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(mcp_provider, "_CALL_TIMEOUT", 0)
    monkeypatch.setattr(TencentProvider, "get_kline", blocked_kline)
    response = await client.post(
        f"{PREFIX}/call",
        headers=mcp_headers,
        json={"name": "ashare_kline", "arguments": {"symbol": "600519"}},
    )
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "timeout"
    assert response.json()["error"]["retryable"] is True


async def test_stdio_read_token_routes_to_actual_standalone_endpoints(client, mcp_headers, monkeypatch):
    init_private_agent_db()
    now = int(time.time())
    with get_db() as db:
        db.executemany(
            """INSERT INTO circle_intel_items (id, author, raw_text, headline, created_at, expires_at)
               VALUES (?, 'fixture-author', ?, '合成情报', ?, ?)""",
            [(f"fixture-{index}", "合" * 4000, now, now + 60) for index in range(25)],
        )
    loop = asyncio.get_running_loop()
    requests = []

    def open_request(request, timeout):
        target = urlsplit(request.full_url)
        assert target.netloc == "127.0.0.1:8088"
        assert request.get_header("Authorization") == mcp_headers["Authorization"]
        requests.append((request.get_method(), target.path))
        asgi_request = client.build_request(
            request.get_method(), target.path, headers=request.headers, content=request.data
        )
        response = asyncio.run_coroutine_threadsafe(client.send(asgi_request), loop).result(timeout=5)
        assert response.status_code == 200, response.text
        return io.BytesIO(response.content)

    messages = [
        rpc_message("initialize", {"protocolVersion": "2025-06-18"}),
        rpc_message("notifications/initialized", request_id=None),
        rpc_message("tools/list", request_id=2),
        rpc_message("tools/call", {"name": "platform_health_probe"}, request_id=3),
        rpc_message("tools/call", {"name": "circle_public_intel", "arguments": {"limit": 25}}, request_id=4),
    ]
    source = io.BytesIO("".join(json.dumps(message) + "\n" for message in messages).encode())
    destination = io.StringIO()
    monkeypatch.setenv("PRISM_CAPABILITY_URL", "http://127.0.0.1:8088")
    monkeypatch.setenv("PRISM_CAPABILITY_TOKEN", "")
    monkeypatch.setattr(capabilities_mcp, "build_opener", lambda *_: SimpleNamespace(open=open_request))
    monkeypatch.setattr(
        capabilities_mcp, "sys", SimpleNamespace(stdin=SimpleNamespace(buffer=source), stdout=destination)
    )

    assert await asyncio.to_thread(capabilities_mcp.main) == 0
    assert requests == [("GET", f"{PREFIX}/tools"), ("POST", f"{PREFIX}/call"), ("POST", f"{PREFIX}/call")]
    assert TOKEN not in destination.getvalue()
    initialized, listing, called, circle = map(json.loads, destination.getvalue().splitlines())
    assert initialized["result"]["protocolVersion"] == "2025-06-18"
    assert_read_only_tools(listing["result"]["tools"])
    assert called["result"]["isError"] is False
    assert called["result"]["structuredContent"]["data"]["status"] == "ready"
    assert circle["result"]["isError"] is False
    assert len(circle["result"]["structuredContent"]["data"]) == 25
    assert len(circle["result"]["content"][0]["text"].encode()) > capabilities_mcp.MAX_RESPONSE


def test_stdio_large_kline_batch_uses_bounded_standalone_budget(monkeypatch):
    bars = [
        {"timestamp": index, "provenance": {"source_url": "https://finance.sina.com.cn/" + "x" * 160}}
        for index in range(500)
    ]
    items = [{"symbol": str(600000 + index), "bars": bars} for index in range(30)]
    payload = json.dumps({"ok": True, "data": {"items": items}}).encode()
    assert (
        capabilities_mcp.MAX_MCP_READ_RESPONSE < len(payload) < capabilities_mcp.MAX_MCP_KLINE_BATCH_RESPONSE
    )

    def open_request(request, timeout):
        return io.BytesIO(payload)

    monkeypatch.setattr(capabilities_mcp, "build_opener", lambda *_: SimpleNamespace(open=open_request))
    bridge = capabilities_mcp.Bridge("http://127.0.0.1:8088", TOKEN, capabilities_mcp.MCP_READ_PREFIX)
    result = bridge.request("call", {"name": "ashare_kline_batch"})
    assert result["data"]["items"] == items
    with pytest.raises(capabilities_mcp.BridgeUnavailable):
        bridge.request("call", {"name": "ashare_kline"})


async def test_symbol_directory_is_read_only_filtered_and_uses_no_search_text(
    client, mcp_headers, monkeypatch
):
    from server.market import akshare_provider

    class Symbols:
        empty = False

        def __getitem__(self, keys):
            assert keys == ["code", "name"]
            return self

        def itertuples(self, *, index, name):
            return [
                ("600000", "浦发银行"),
                ("000001", "平安银行"),
                ("600000", "浦发银行"),
                ("510300", "ETF"),
                ("bad", "unknown"),
                ("600010", "<tag>"),
                ("920123", "北证样例"),
            ]

    monkeypatch.setattr(akshare_provider, "_stock_list_cache", Symbols)
    url = "/api/internal/mcp/symbols"
    assert (await client.get(url)).status_code == 401
    assert (await client.get(url, headers=mcp_headers, params={"q": "test"})).status_code == 400
    assert (
        await client.get(url, headers={**mcp_headers, "Origin": "https://example.invalid"})
    ).status_code == 403
    response = await client.get(url, headers=mcp_headers)
    assert response.status_code == 200
    assert response.json() == {
        "items": [
            {"symbol": "000001", "name": "平安银行"},
            {"symbol": "600000", "name": "浦发银行"},
            {"symbol": "920123", "name": "北证样例"},
        ]
    }
    monkeypatch.setattr(akshare_provider, "_stock_list_cache", lambda: None)
    assert (await client.get(url, headers=mcp_headers)).status_code == 503
    monkeypatch.setattr(mcp_provider, "_admit_call", lambda: False)
    assert (await client.get(url, headers=mcp_headers)).status_code == 429
