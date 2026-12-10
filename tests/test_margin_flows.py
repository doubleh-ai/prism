"""Offline financing disclosure, turnover alignment and eligibility tests."""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from server import internal_tokens, mcp_provider
from server.market import margin_flows as flows
from server.market import swr_cache
from server.market.clock import MARKET_TZ


@pytest.fixture
def disclosures(monkeypatch):
    calls = []
    today = datetime.now(MARKET_TZ).date()
    days = [(today - timedelta(days=i)) for i in range(40) if (today - timedelta(days=i)).weekday() < 5]
    latest = days[0].isoformat()
    after_close = datetime.fromisoformat(latest + "T15:05:00").replace(tzinfo=MARKET_TZ)
    turnover_urls = []

    def response(request):
        calls.append(request)
        params = request.url.params
        host = request.url.host
        if host == "datacenter-web.eastmoney.com":
            report = params["reportName"]
            n = int(params["pageSize"])
            if report == "RPTA_RZRQ_LSHJ":
                rows = [
                    {"DIM_DATE": str(day), "RZYE": 3e9 - i * 1e7, "RZRQYE": 3.2e9 - i * 1e7}
                    for i, day in enumerate(days[:n])
                ]
            elif report == "RPTA_WEB_RZRQ_LSSH":
                assert params["filter"] == '(SCDM="002")'
                rows = [
                    {"DIM_DATE": str(day), "SCDM": "002", "RZYE": 2e8, "RZRQYE": 2.1e8} for day in days[:n]
                ]
            else:
                assert report == "RPTA_WEB_RZRQ_GGMX"
                symbol = params["filter"].split('"')[1]
                if symbol == "600002":
                    raise httpx.ReadTimeout("timeout")
                available = {"600519": (50, 20), "000001": (2, 20), "510300": (20, 20)}
                amounts = available.get(symbol)
                rows = (
                    [
                        {
                            "DATE": str(day),
                            "SCODE": symbol,
                            "SECNAME": "测试证券",
                            "RZYE": 1000,
                            "RZMRE": amounts[0],
                            "RZCHE": amounts[1],
                        }
                        for day in days[:n]
                    ]
                    if amounts
                    else []
                )
            return httpx.Response(200, json={"success": True, "result": {"data": rows}})
        if host == "www.sse.com.cn":
            assert request.url.path.endswith(("data_961.js", "data_962.js"))
            effective = days[0].strftime("%Y%m%d")
            return httpx.Response(
                200,
                text=f"var showdate = '{effective}'\n"
                f'tableData["eligibility"] = {{staticDate:"{latest} 07:30:00", '
                "list:[['1','600519 ','测试一 '],['2','600002 ','测试二 ']]};",
            )
        if host == "www.szse.cn":
            rows = [] if params.get("txtZqdm") else [{"zqdm": "000001", "rzbz": "Y", "rjbz": "Y"}]
            return httpx.Response(
                200,
                json=[
                    {
                        "metadata": {"catalogid": "1834_xxpl", "tabkey": "tab1", "recordcount": len(rows)},
                        "data": rows,
                    }
                ],
            )
        if host == "yunhq.sse.com.cn":
            turnover_urls.append(request.url)
            return httpx.Response(
                200,
                json={
                    "code": "510300",
                    "kline": [
                        [int(days[1].strftime("%Y%m%d")), 0, 0, 0, 0, 0, 100],
                        [int(days[0].strftime("%Y%m%d")), 0, 0, 0, 0, 0, 200],
                    ],
                },
            )
        if params.get("secid") == "1.600519":
            return httpx.Response(
                200,
                json={
                    "rc": 0,
                    "data": {"code": "600519", "klines": [f"{latest},-12"]},
                },
            )
        if request.url.path.endswith("kline/get") and "/fflow/" not in request.url.path:
            turnover_urls.append(request.url)
            return httpx.Response(
                200,
                json={
                    "rc": 0,
                    "data": {"code": "510300", "klines": [f"{days[1]},200", f"{latest},200"]},
                },
            )
        return httpx.Response(200, json={"rc": 0, "data": None})

    async def quotes(symbols):
        rows = {
            "600519": {
                "turnover_yi": 0.000002,
                "data_timestamp": int(after_close.timestamp()),
                "source_url": "https://qt.gtimg.cn/q=sh600519",
            },
            "000001": {"turnover_yi": 0.000002, "data_timestamp": int(after_close.timestamp())},
            "510300": {
                "turnover_yi": 0.000001,
                "data_timestamp": int((after_close - timedelta(days=1)).timestamp()),
            },
        }
        return {symbol: rows[symbol] for symbol in symbols if symbol in rows}

    def client(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(response), **kwargs)

    monkeypatch.setattr(flows, "_CACHE", flows.OrderedDict())
    monkeypatch.setattr(flows.public_network, "async_client", client)
    monkeypatch.setattr(flows.market_thermometer, "fetch_autopilot_quotes", quotes)
    return calls, latest, turnover_urls


async def test_financing_ratios_flow_and_eligibility_are_separate(disclosures):
    _, latest, turnover_urls = disclosures
    symbols = ["600519", "000001", "600070", "600002", "000003", "510300"]
    data = await flows.fetch_margin_and_capital_flows(symbols)
    market = data["market_margin"]
    assert market["data_as_of"] == latest
    assert market["margin_balance_cny"] == 2.8e9
    assert market["margin_balance_yi"] == 28
    assert market["margin_and_short_balance_cny"] == 2.99e9
    assert market["net_change_5d_yi"] == 0.5
    assert market["net_change_20d_yi"] == 2
    assert market["net_change_5d_pct"] == pytest.approx(1.8182)
    assert [row["symbol"] for row in data["items"]] == symbols
    crowded, unwinding, sh_noneligible, missing, sz_noneligible, neutral = data["items"]
    assert crowded["status"] == "available" and crowded["crowding_tag"] == "杠杆拥挤预警"
    assert crowded["net_margin_buy_5d_cny"] == 150
    assert crowded["net_margin_buy_20d_cny"] == 600
    assert crowded["margin_buy_turnover_pct"] == 25
    assert crowded["main_net_inflow_cny"] == -12
    assert unwinding["crowding_tag"] == "杠杆出清回落"
    assert unwinding["main_net_inflow_cny"] is None
    assert "main_net_inflow_cny" in unwinding["unavailable_fields"]
    for row in (sh_noneligible, sz_noneligible):
        assert row["status"] == "not_margin_eligible" and row["crowding_tag"] == "非两融标的"
        assert row["data_as_of"] == latest
    assert missing["status"] == "unavailable" and missing["crowding_tag"] == "数据暂缺"
    assert neutral["margin_buy_turnover_pct"] == 10
    assert neutral["crowding_tag"] == "常态区间"
    assert turnover_urls[0].path.endswith("/510300")
    assert data["unavailable_symbols"] == ["600002"]


async def test_market_only_bounded_cache_and_short_history(disclosures):
    calls, _, _ = disclosures
    first = await flows.fetch_margin_and_capital_flows(days=5)
    second = await flows.fetch_margin_and_capital_flows(days=5)
    assert first.pop("cache_hit") is False
    assert second.pop("cache_hit") is True
    assert first == second
    assert first["items"] == []
    assert first["market_margin"]["net_change_5d_yi"] == 0.5
    assert first["market_margin"]["net_change_20d_yi"] is None
    assert "net_change_20d_yi" in first["market_margin"]["unavailable_fields"]
    assert len(calls) == 2


async def test_overlapping_margin_batches_reuse_available_and_noneligible_symbols(disclosures, monkeypatch):
    calls, _, _ = disclosures
    quote_batches = []
    read_quotes = flows.market_thermometer.fetch_autopilot_quotes

    async def record_quotes(symbols):
        quote_batches.append(list(symbols))
        return await read_quotes(symbols)

    monkeypatch.setattr(flows.market_thermometer, "fetch_autopilot_quotes", record_quotes)
    first = await flows.fetch_margin_and_capital_flows(["600519", "600070"])
    assert [item["status"] for item in first["items"]] == ["available", "not_margin_eligible"]

    overlap = await flows.fetch_margin_and_capital_flows(["000001", "600519", "830799"])
    assert overlap["unavailable_symbols"] == ["830799"]
    assert overlap["items"][1] == first["items"][0]

    subset = await flows.fetch_margin_and_capital_flows(["600070", "600519"])
    assert subset["items"] == first["items"][::-1]

    symbols = ["830799", "000001", "510300", "600519", "600070"]
    superset = await flows.fetch_margin_and_capital_flows(symbols)
    assert [item["symbol"] for item in superset["items"]] == symbols
    assert superset["unavailable_symbols"] == ["830799"]
    assert quote_batches == [["600519", "600070"], ["000001", "830799"], ["510300"]]

    disclosure_calls = [call.url.params for call in calls if call.url.host == "datacenter-web.eastmoney.com"]
    assert [params["reportName"] for params in disclosure_calls[:2]] == [
        "RPTA_RZRQ_LSHJ",
        "RPTA_WEB_RZRQ_LSSH",
    ]
    assert [params["filter"].split('"')[1] for params in disclosure_calls[2:]] == [
        "600519",
        "600070",
        "000001",
        "830799",
        "510300",
    ]


def test_excluding_bse_preserves_gaps_and_true_zero():
    day = datetime.now(MARKET_TZ).date()
    rows = [(day, {"RZYE": 20, "RZRQYE": 30})]
    assert flows._exclude_bse(rows, []) == [(day, {"RZYE": None, "RZRQYE": None})]
    bse = [(day, {"RZYE": 20, "RZRQYE": 20})]
    assert flows._exclude_bse(rows, bse) == [(day, {"RZYE": 0, "RZRQYE": 10})]


async def test_market_feed_timeout_keeps_other_data_and_retries_only_missing_feed(disclosures, monkeypatch):
    calls, _, _ = disclosures
    original = flows._read_payload
    wait_for_symbol = asyncio.Event()
    bse_started = asyncio.Event()
    upstream_bse_calls = 0
    tick = 100.0
    monkeypatch.setattr(swr_cache, "time", SimpleNamespace(monotonic=lambda: tick))

    async def read(client, budget, url, referer, params):
        nonlocal upstream_bse_calls
        if params.get("reportName") == "RPTA_WEB_RZRQ_LSSH":
            upstream_bse_calls += 1
            bse_started.set()
            await wait_for_symbol.wait()
            if upstream_bse_calls == 1:
                return None
        if params.get("filter") == '(SCODE="600519")':
            await bse_started.wait()
            wait_for_symbol.set()
        return await original(client, budget, url, referer, params)

    monkeypatch.setattr(flows, "_read_payload", read)
    tool = flows.fetch_margin_and_capital_flows
    first, concurrent = await asyncio.wait_for(
        asyncio.gather(tool(["600519", "600002"]), tool(["600519", "600002"])), timeout=5
    )
    assert first == concurrent
    assert first["status"] == "partial" and first["cache_hit"] is False
    assert first["market_margin"]["margin_balance_cny"] is None
    assert first["items"][0]["margin_balance_cny"] == 1000
    assert first["unavailable_symbols"] == ["600002"]
    assert upstream_bse_calls == 1

    requests = len(calls)
    assert (await tool(["600519", "600002"]))["cache_hit"] is True
    assert len(calls) == requests and upstream_bse_calls == 1

    tick += flows._MISSING_TTL + 1
    recovered = await tool(["600519"])
    assert recovered["market_margin"]["margin_balance_cny"] == 2.8e9
    assert recovered["cache_hit"] is False
    assert len(calls) == requests + 1 and upstream_bse_calls == 2


async def test_margin_mcp_health_reports_three_observed_warm_reads(client, disclosures, monkeypatch):
    token = "synthetic-acceptance-token-not-a-real-secret"
    monkeypatch.delenv(internal_tokens.DIRECTORY_ENV, raising=False)
    monkeypatch.setenv("PRISM_MCP_READ_TOKEN", token)
    mcp_provider.reset_tool_telemetry_for_tests()
    headers = {"Authorization": f"Bearer {token}"}
    tool = "margin_and_capital_flows"
    calls, _, _ = disclosures

    async def call(name, **arguments):
        response = await client.post(
            "/api/internal/mcp/call", headers=headers, json={"name": name, "arguments": arguments}
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["ok"] is True
        return payload["data"]

    async def read_health():
        health = await call("platform_health_probe")
        return next(row for row in health["tools"] if row["name"] == tool)

    market_only = await call(tool)
    assert market_only["market_margin"]["status"] == "available"
    assert (await read_health())["status"] == "healthy"

    cold = await call(tool, symbols=["600519"])
    assert cold["cache_hit"] is False
    assert (await read_health())["warm_latency_ms"] is None
    requests = len(calls)
    for _ in range(3):
        result = await call(tool, symbols=["600519"])
        row = await read_health()
        assert row["status"] == "cache_hit" and row["last_cache_hit"] is True
        assert row["warm_latency_ms"] <= 800
        assert result["cache_hit"] is True and len(calls) == requests
