"""Offline coverage of the supply-chain, fundamentals and warehouse sensors."""

import asyncio
from collections import OrderedDict
from datetime import date, datetime
from threading import Barrier, Event
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from server import (
    dce_alt,
    futures,
    futures_inventory,
    futures_workspace,
    internal_tokens,
    market_thermometer,
    mcp_provider,
    warehouse_receipts,
)
from server.market import tencent_provider
from server.market.cache import MarketCache
from server.market.chain import ProviderChain

PREFIX = "/api/internal/mcp"
DAY = date(2026, 12, 4)
GFEX_LABELS = {
    "LC": "碳酸锂小计",
    "SI": "工业硅小计",
    "PS": "多晶硅小计",
    "PT": "铂小计",
    "PD": "钯小计",
}


@pytest.fixture
def headers(monkeypatch):
    token = "synthetic-mcp-test-" + "x" * 32
    monkeypatch.delenv(internal_tokens.DIRECTORY_ENV, raising=False)
    monkeypatch.setenv("PRISM_MCP_READ_TOKEN", token)
    mcp_provider.reset_tool_telemetry_for_tests()
    yield {"Authorization": f"Bearer {token}"}
    mcp_provider.reset_tool_telemetry_for_tests()


async def _call(client, headers, name, **arguments):
    response = await client.post(
        f"{PREFIX}/call", headers=headers, json={"name": name, "arguments": arguments}
    )
    body = response.json()
    assert response.status_code == 200 and body["ok"], body
    return body["data"]


async def test_supply_chain_accepts_equity_and_futures_symbols(client, headers, monkeypatch):
    async def quotes(symbols):
        return {}

    monkeypatch.setattr(market_thermometer, "fetch_autopilot_quotes", quotes)
    monkeypatch.setattr(futures_workspace, "universe", lambda **_: {"products": []})
    monkeypatch.setattr(futures, "series_history", lambda _: None)
    monkeypatch.setattr(mcp_provider, "get_chain", lambda: ProviderChain([], MarketCache()))
    midea = await _call(client, headers, "supply_chain_bridge", symbol="000333")
    assert [chain["chain_id"] for chain in midea["chains"]] == ["nonferrous"]
    anchors = {row["symbol"]: row["stage"] for row in midea["chains"][0]["equities"]}
    assert anchors["000333"] == anchors["000651"] == "downstream"
    assert mcp_provider.SupplyChainArgs(symbol="sh600519").symbol == "600519"
    liquor = await _call(client, headers, "supply_chain_bridge", symbol="sh600519")
    assert liquor["status"] == "available"
    assert [chain["chain_id"] for chain in liquor["chains"]] == ["soft_agri"]
    maotai = next(row for row in liquor["chains"][0]["equities"] if row["symbol"] == "600519")
    assert maotai["stage"] == "downstream"
    copper = await _call(client, headers, "supply_chain_bridge", symbol="CU")
    assert copper["chains"][0]["chain_id"] == "nonferrous"
    for chain in copper["chains"]:
        assert "CU" in chain["upstream_futures"] + chain["downstream_futures"]


@pytest.mark.parametrize("symbol", ["60051", "510300", "sh000300", "sz399006", "cu", "XX", 600519])
async def test_supply_chain_rejects_invalid_symbols(client, headers, symbol):
    call = {"name": "supply_chain_bridge", "arguments": {"symbol": symbol}}
    response = await client.post(f"{PREFIX}/call", headers=headers, json=call)
    assert response.json()["error"]["code"] == "invalid_arguments"
    rpc = await client.post(
        f"{PREFIX}/rpc",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call},
    )
    assert rpc.json()["error"]["code"] == -32602


def _tencent_line(symbol):
    fields = [""] * 83
    fields[1], fields[2], fields[3] = "测试股票", symbol[2:], "100"
    fields[30], fields[39], fields[45], fields[46] = "20261204150000", "20", "40", "2.5"
    return f'v_{symbol}="{"~".join(fields)}";'


def _sina_line(symbol):
    fields = [""] * 40
    fields[16], fields[30] = "9.5", "EQA"
    roe = "12.5" if symbol == "sh600519" else ""
    fields[39] = f"20260930|-500000|600000|8000000|0|90000000|{roe}|0"
    return f'var hq_str_{symbol}_i="{",".join(fields)}";'


@pytest.mark.parametrize("sina_available", [True, False])
async def test_tencent_and_mcp_batch_fundamentals(client, headers, monkeypatch, sina_available):
    codes = ["600519", *(str(600100 + i) for i in range(19))]
    source_url = (
        "https://vip.stock.finance.sina.com.cn/corp/go.php/vFD_FinancialGuideLine/stockid/600519/"
        "displaytype/4.phtml"
    )
    calls = []
    eastmoney_timeouts = []

    def fetch(request, timeout):
        if request.host == "qt.gtimg.cn":
            symbols = request.full_url.split("/q=")[1].split(",")
            calls.append(("tencent", symbols))
            assert timeout == 3.0
            return "\n".join(map(_tencent_line, symbols)).encode("gbk")
        if request.host == "datacenter-web.eastmoney.com":
            calls.append(("eastmoney", parse_qs(urlsplit(request.full_url).query)["filter"]))
            eastmoney_timeouts.append(timeout)
            raise TimeoutError
        assert request.host == "hq.sinajs.cn"
        symbols = [part.removesuffix("_i") for part in request.full_url.split("list=")[1].split(",")]
        calls.append(("sina", symbols))
        assert request.get_header("Referer") == "https://finance.sina.com.cn"
        assert request.get_header("User-agent") == "Mozilla/5.0" and timeout == 2.5
        if not sina_available:
            raise OSError("offline test")
        return "\n".join(map(_sina_line, symbols)).encode("gb18030")

    monkeypatch.setattr(tencent_provider, "_fetch_public", fetch)
    monkeypatch.setattr(tencent_provider, "_FINANCIALS_CACHE", OrderedDict())
    provider = tencent_provider.TencentProvider()
    funds = await provider.get_fundamentals_batch(codes)
    assert list(funds) == codes
    assert funds["600519"].pe_ttm == 20 and funds["600519"].pb == 2.5
    assert funds["600519"].roe == (12.5 if sina_available else None)
    assert funds[codes[1]].roe == (9.5 if sina_available else None)
    assert funds["600519"].original_source_url == (source_url if sina_available else None)

    chain = ProviderChain([provider], MarketCache())
    monkeypatch.setattr(mcp_provider, "get_chain", lambda: chain)
    result = await _call(client, headers, "ashare_fundamentals", symbols=codes)
    assert result["unavailable_symbols"] == []
    assert [row["symbol"] for row in result["items"]] == codes
    first = result["items"][0]
    assert (first["pe_ttm"], first["pb"], first["monetary_unit"]) == (20, 2.5, "元")
    assert (first["roe"], first["revenue"], first["net_profit"], first["reporting_period"]) == (
        (12.5, 8_000_000, -500_000, "2026-09-30") if sina_available else (None, None, None, None)
    )
    assert first["source_url"] == (source_url if sina_available else None)
    assert await _call(client, headers, "ashare_fundamentals", symbols=codes) == result
    batch = ["sh" + code for code in codes]
    em_chunks = [
        ("eastmoney", [f"(SECURITY_CODE in ({','.join(f'"{c}"' for c in codes[i : i + 5])}))"])
        for i in range(0, len(codes), 5)
    ]
    assert sorted(calls) == sorted(
        em_chunks * 2 + [("sina", batch)] * (1 if sina_available else 2) + [("tencent", batch)] * 2
    )
    assert eastmoney_timeouts == [2.2] * (len(em_chunks) * 2)


async def test_short_sina_report_and_quarterly_backfill_fetch_concurrently(monkeypatch):
    ticker = "600030"
    short_report = [""] * 40
    short_report[16], short_report[30], short_report[39] = "9.5", "EQA", "20260930|"
    calls = []
    ready = Barrier(3, timeout=3)

    def fetch(request, timeout):
        host = request.host
        calls.append(host)
        if calls.count(host) == 1:
            ready.wait()
        if host == "qt.gtimg.cn":
            return _tencent_line(f"sh{ticker}").encode("gbk")
        if host == "hq.sinajs.cn":
            return f'var hq_str_sh{ticker}_i="{",".join(short_report)}";'.encode("gb18030")
        params = parse_qs(urlsplit(request.full_url).query)
        assert params["reportName"] == ["RPT_F10_FINANCE_MAINFINADATA"]
        assert params["pageSize"] == ["30"]
        assert params["filter"] == [f'(SECURITY_CODE in ("{ticker}"))']
        return httpx.Response(
            200,
            json={
                "success": True,
                "result": {
                    "data": [
                        {
                            "SECURITY_CODE": ticker,
                            "REPORT_DATE": "2026-09-30 00:00:00",
                            "ROEJQ": 8,
                            "PARENTNETPROFIT": 240,
                        }
                    ]
                },
            },
        ).content

    monkeypatch.setattr(tencent_provider, "_fetch_public", fetch)
    monkeypatch.setattr(tencent_provider, "_FINANCIALS_CACHE", OrderedDict())
    provider = tencent_provider.TencentProvider()
    fund = await provider.get_fundamentals(ticker)
    assert (fund.reporting_period, fund.roe, fund.revenue) == ("2026-09-30", 9.5, None)
    assert (fund.latest_quarter, fund.report_period, fund.net_profit) == ("2026Q3", "2026-09-30", 240)
    assert (await provider.get_fundamentals(ticker)).net_profit == 240
    assert sorted(calls) == ["datacenter-web.eastmoney.com", "hq.sinajs.cn", "qt.gtimg.cn", "qt.gtimg.cn"]


async def test_fundamentals_quote_survives_optional_wall_clock_timeout(monkeypatch):
    release = Event()
    started = []

    def slow_feed(tickers, timeout):
        started.append(timeout)
        release.wait(2)
        return {tickers[0]: {"reporting_period": "2026-09-30"}}

    monkeypatch.setattr(tencent_provider, "_FINANCIALS_TIMEOUT", 0.2)
    monkeypatch.setattr(tencent_provider, "_fetch_sina_financial_indicators", slow_feed)
    monkeypatch.setattr(tencent_provider, "_fetch_eastmoney_quarterly_financials", slow_feed)
    monkeypatch.setattr(
        tencent_provider, "_fetch_tencent_quotes", lambda codes, timeout: {codes[0]: [""] * 39 + ["20"]}
    )
    try:
        provider = tencent_provider.TencentProvider()
        fund = await asyncio.wait_for(provider.get_fundamentals("600030"), timeout=1.0)
        assert fund.pe_ttm == 20 and fund.reporting_period is None
        assert started == [0.2, 0.2]
    finally:
        release.set()


def _gfex_rows():
    return [
        {"varietyOrder": symbol.lower(), "variety": label, "whAbbr": "", "wbillQty": index, "diff": -index}
        for index, (symbol, label) in enumerate(GFEX_LABELS.items())
    ]


def _gfex_document(rows):
    return {"code": "0", "param": {"gen_date": [DAY.strftime("%Y%m%d")]}, "data": rows}


def _gfex_client(document):
    def respond(request):
        assert request.method == "POST" and str(request.url) == warehouse_receipts.GFEX_URL
        assert request.headers["referer"] == warehouse_receipts.GFEX_SOURCE_URL
        assert request.headers["user-agent"] == "Mozilla/5.0"
        assert request.headers["accept-encoding"] == "identity"
        assert parse_qs(request.content.decode()) == document["param"]
        return httpx.Response(200, json=document)

    return httpx.AsyncClient(transport=httpx.MockTransport(respond))


@pytest.mark.parametrize("symbol", GFEX_LABELS)
async def test_gfex_official_warrants_are_available_to_term_structure(symbol):
    rows = _gfex_rows()
    rows.append({**rows[0], "whAbbr": "测试仓库", "wbillQty": 999})
    async with _gfex_client(_gfex_document(rows)) as client:
        observation = await warehouse_receipts.read_report(client, symbol, DAY, float("inf"))
    index = list(GFEX_LABELS).index(symbol)
    assert observation["status"] == "collected"
    assert (observation["quantity"], observation["change"], observation["unit"]) == (index, -index, "手")
    assert observation["data_as_of"] == DAY.isoformat()
    assert observation["source_url"] == warehouse_receipts.GFEX_SOURCE_URL


@pytest.mark.parametrize(
    ("rows", "error_code"),
    [([], "report_not_found"), ([{**_gfex_rows()[0], "wbillQty": -1}], "invalid_source_data")],
)
async def test_gfex_empty_and_malformed_reports_preserve_error_codes(rows, error_code):
    async with _gfex_client(_gfex_document(rows)) as client:
        observation = await warehouse_receipts.read_report(client, "LC", DAY, float("inf"))
    assert observation["status"] == "unavailable" and observation["error_code"] == error_code
    assert "quantity" not in observation


def test_dce_coking_coal_has_a_warrant_source():
    assert dce_alt.PRODUCTS["JM"] == ("75", "焦煤")
    assert futures_inventory.COVERED["JM"] == "99QH"
    assert "JM" not in futures_inventory.UNCOVERED_REASONS


async def test_gfex_receipt_flows_from_overview_refresh_to_wind_vane(client, headers, monkeypatch):
    workspace = futures_workspace

    async def empty(*args):
        return {}

    async def continuous(*args, **kwargs):
        return {}, None

    monkeypatch.setattr(workspace, "_now", lambda: datetime.fromisoformat("2026-12-04T18:00:00+08:00"))
    monkeypatch.setattr(workspace, "UNIVERSE", {"LC": "GFEX"})
    monkeypatch.setattr(workspace, "_cards", {})
    monkeypatch.setattr(workspace, "_overview", {})
    monkeypatch.setattr(workspace, "_overview_fundamentals", None)
    for name in ("_benchmarks", "_overview_fund_signals", "_overview_basis_dates", "_overview_warehouses"):
        monkeypatch.setattr(workspace, name, {})
    monkeypatch.setattr(workspace, "_overview_inventory_symbols", set())
    monkeypatch.setattr(workspace, "_freight_benchmark", lambda now: {})
    monkeypatch.setattr(futures, "_continuous", continuous)
    monkeypatch.setattr(futures, "series_history", lambda _: None)
    monkeypatch.setattr(workspace.futures_basis, "latest_table", empty)
    monkeypatch.setattr(workspace.futures_workspace_fundamentals, "read", empty)
    monkeypatch.setattr(
        workspace.public_network, "async_client", lambda **_: _gfex_client(_gfex_document(_gfex_rows()))
    )
    await workspace._refresh_overview()

    expected = {
        "status": "collected",
        "quantity": 0,
        "change": 0,
        "unit": "手",
        "data_as_of": DAY.isoformat(),
        "source_url": warehouse_receipts.GFEX_SOURCE_URL,
    }
    product = workspace.universe()["products"][0]
    assert product["symbol"] == "LC" and product["warehouse_receipt"] == expected
    extract = market_thermometer.extract_futures_wind_vane({"LC": product})
    assert extract[0]["warehouse_receipt"] == expected and extract[0]["price"] is None
    wind_vane = await _call(client, headers, "futures_wind_vane")
    assert wind_vane[0]["symbol"] == "LC" and wind_vane[0]["warehouse_receipt"] == expected
