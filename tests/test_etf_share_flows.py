"""Offline parsing, date alignment, signal, and cache tests for public ETF flows."""

import asyncio
from collections import OrderedDict
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from server import etf_flows, market_thermometer, public_network
from server.market.clock import MARKET_TZ

DAYS = ("2026-02-03", "2026-02-04", "2026-02-05", "2026-02-06", "2026-02-09", "2026-02-10", "2026-02-11")


@pytest.fixture(autouse=True)
def reset_cache(monkeypatch):
    monkeypatch.setattr(etf_flows, "_CACHE", OrderedDict())


@pytest.fixture
def provider(monkeypatch, request):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 2, 12, 15, tzinfo=tz)

    monkeypatch.setattr(etf_flows, "datetime", Clock)
    newest_quote = {"date": DAYS[-1]}
    start, end = date.fromisoformat(getattr(request, "param", DAYS[0])), date.fromisoformat(DAYS[-1])
    calendar = (start + timedelta(days=offset) for offset in range((end - start).days + 1))
    days = tuple(day.isoformat() for day in calendar if day.weekday() < 5)
    share_values = dict.fromkeys(days, "100")
    share_values.update(zip(DAYS, ["100", "100", "100", "100", "110", "121", "130"], strict=True))
    nav_values = dict.fromkeys(days, "2.34567")
    volumes = dict.fromkeys(days, 100)
    calls = []

    async def quotes(symbols):
        return {code: {"data_as_of": newest_quote["date"] + "T15:00:00+08:00"} for code in symbols}

    def respond(req):
        calls.append(req)
        params = req.url.params
        host = req.url.host
        if host == "api.fund.eastmoney.com":
            assert params["pageSize"] == "20"
            rows = [
                {"FSRQ": day, "DWJZ": nav_values[day]}
                for day in reversed(days)
                if day in nav_values and params["startDate"] <= day <= params["endDate"]
            ]
            first = 20 * (int(params["pageIndex"]) - 1)
            return httpx.Response(
                200, json={"Data": {"LSJZList": rows[first : first + 20]}, "TotalCount": len(rows)}
            )
        if host == "push2his.eastmoney.com":
            klines = [
                f"{day},10,{10 - index * 1.5 / (len(days) - 1)},10,8,{volumes[day]}"
                for index, day in enumerate(days)
                if params["beg"] <= day.replace("-", "") <= params["end"]
            ]
            return httpx.Response(
                200,
                json={
                    "data": {
                        "code": params["secid"].split(".")[1],
                        "klines": klines[-int(params["lmt"]) :],
                    }
                },
            )
        if host == "query.sse.com.cn":
            day = params["STAT_DATE"]
            rows = (
                [
                    {"STAT_DATE": day, "SEC_CODE": code, "SEC_NAME": name, "TOT_VOL": share_values[day]}
                    for code, name in (("510300", "沪深300ETF"), ("510500", "中证500ETF"))
                ]
                if day in share_values
                else []
            )
            rows.append({"STAT_DATE": "2026-01-01", "SEC_CODE": "510300", "TOT_VOL": "100000"})
            return httpx.Response(200, json={"result": rows})
        if host == "fund.szse.cn":
            assert params["CATALOGID"] == "fund_jjgm"
            rows = [
                {"size_date": day, "current_size": value}
                for day, value in share_values.items()
                if params["txtStart"] <= day <= params["txtEnd"]
            ]
            rows.append({"fund_code": "159001", "size_date": DAYS[-1], "current_size": "1"})
            return httpx.Response(200, json=[{"data": rows, "metadata": {"pagecount": "1"}}])
        if host == "fund.eastmoney.com":
            return httpx.Response(status_code=503)
        raise AssertionError(f"Unexpected upstream {host}")

    def client(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False, **kwargs)

    monkeypatch.setattr(public_network, "async_client", client)
    monkeypatch.setattr(market_thermometer, "fetch_autopilot_quotes", quotes)
    return share_values, nav_values, volumes, newest_quote, calls


async def test_exact_flow_bullish_signal_and_global_limit(provider):
    _, _, _, _, calls = provider
    result = await etf_flows.fetch_etf_share_flows(["510300", "159985", "510300"], limit=2)
    assert result["status"] == "available" and result["unavailable_symbols"] == []
    assert [row["symbol"] for row in result["items"]] == ["159985", "510300"]
    for row in result["items"]:
        assert row["date"] == DAYS[-1]
        assert row["shares_outstanding"] == 1_300_000.0
        assert row["net_creation_shares"] == 90_000.0
        assert row["net_creation_cny"] == 211_110.30
        assert row["nav_per_share"] == 2.34567
        assert row["divergence_code"] == "bullish_share_divergence"
        assert row["divergence_tag"] == "缩量期价格回落但份额连续净申购（底背离）"
        assert row["latest_quote_date"] == DAYS[-1]
        assert row["flow_status"] == "available" and row["stale"] is False
        assert row["source_url"].startswith("https://")
    assert len(result["summary_signals"]) == 2
    assert len([request for request in calls if request.url.host == "query.sse.com.cn"]) == len(DAYS)

    existing_calls = len(calls)
    record = await etf_flows.fetch_etf_share_flows(["510300", "159985", "510300"], limit=2)
    assert record["cached"] is True and len(calls) == existing_calls


async def test_share_reads_start_while_nav_prices_and_quotes_are_pending(provider, monkeypatch):
    _, _, _, _, calls = provider
    started = set()
    both_exchanges_started = asyncio.Event()

    def wait_for_exchange(read_history):
        async def read(*args, **kwargs):
            await both_exchanges_started.wait()
            return await read_history(*args, **kwargs)

        return read

    def track_exchange(name, read_shares):
        async def read(*args, **kwargs):
            started.add(name)
            if len(started) == 2:
                both_exchanges_started.set()
            return await read_shares(*args, **kwargs)

        return read

    for name in ("_nav_history", "_price_history"):
        monkeypatch.setattr(etf_flows, name, wait_for_exchange(getattr(etf_flows, name)))
    for name in ("_sse_shares", "_szse_shares"):
        monkeypatch.setattr(etf_flows, name, track_exchange(name, getattr(etf_flows, name)))
    monkeypatch.setattr(
        market_thermometer,
        "fetch_autopilot_quotes",
        wait_for_exchange(market_thermometer.fetch_autopilot_quotes),
    )

    async with asyncio.timeout(1.0):
        result = await etf_flows.fetch_etf_share_flows(["510300", "159985"], limit=2)

    assert result["status"] == "available"
    assert {item["symbol"] for item in result["items"]} == {"510300", "159985"}
    assert [req.url.params["STAT_DATE"] for req in calls if req.url.host == "query.sse.com.cn"] == [
        "2026-02-12",
        *DAYS[::-1],
    ]


async def test_panorama_reserves_exchange_connections_during_history_stalls(provider, monkeypatch):
    both_exchanges_started = asyncio.Event()
    exchanges = set()

    async def respond(request):
        host = request.url.host
        if host in {"api.fund.eastmoney.com", "push2his.eastmoney.com"}:
            await both_exchanges_started.wait()
        elif host in {"query.sse.com.cn", "fund.szse.cn"}:
            exchanges.add(host)
            if len(exchanges) == 2:
                both_exchanges_started.set()
        return httpx.Response(503)

    monkeypatch.setattr(
        public_network,
        "async_client",
        lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False, **kwargs),
    )
    async with asyncio.timeout(1.0):
        result = await etf_flows.fetch_etf_share_flows(limit=8)

    assert both_exchanges_started.is_set()
    assert result["status"] == "unavailable"


@pytest.mark.parametrize("provider", ["2025-10-20"], indirect=True)
async def test_panorama_bounds_share_requests_and_keeps_price_lookback(provider):
    share_values, _, _, _, calls = provider
    result = await etf_flows.fetch_etf_share_flows(limit=8)

    sse_days = [req.url.params["STAT_DATE"] for req in calls if req.url.host == "query.sse.com.cn"]
    assert sorted(sse_days) == sorted(share_values)[-8:]
    price_requests = [req for req in calls if req.url.host == "push2his.eastmoney.com"]
    nav_requests = [req for req in calls if req.url.host == "api.fund.eastmoney.com"]
    etf_count = sum(code not in etf_flows._MONEY_FUNDS for code, _, _ in market_thermometer.ETF_POOL)
    assert len(price_requests) == len(nav_requests) == etf_count
    assert {req.url.params["lmt"] for req in price_requests} == {"25"}
    assert {req.url.params["pageIndex"] for req in nav_requests} == {"1"}
    assert len(result["items"]) == 8
    latest = result["items"][-1]
    assert latest["date"] == DAYS[-1] and latest["vol_ratio_5d"] == 1.0


@pytest.mark.parametrize("provider", ["2025-10-20"], indirect=True)
async def test_explicit_date_range_fetches_history_with_small_result_limit(provider):
    share_values, _, _, _, calls = provider
    start = min(share_values)
    result = await etf_flows.fetch_etf_share_flows(["510300"], start, DAYS[-1], limit=1)

    sse_days = [req.url.params["STAT_DATE"] for req in calls if req.url.host == "query.sse.com.cn"]
    assert sorted(sse_days) == sorted(share_values)
    price_request = next(req for req in calls if req.url.host == "push2his.eastmoney.com")
    expected_depth = (date.fromisoformat(DAYS[-1]) - date.fromisoformat(start)).days + 10
    assert int(price_request.url.params["lmt"]) == expected_depth
    assert len(result["items"]) == 1 and result["items"][0]["date"] == DAYS[-1]


async def test_flow_lag_zero_and_unavailable_are_distinct(provider):
    share_values, _, _, newest_quote, _ = provider
    share_values[DAYS[-1]] = share_values[DAYS[-2]]
    flat = await etf_flows.fetch_etf_share_flows(["510300", "600519", "511990"], limit=1)
    assert flat["status"] == "partial"
    assert flat["unavailable_reasons"] == {
        "600519": "not_etf_instrument",
        "511990": "unit_nav_unavailable_for_money_etf",
    }
    row = flat["items"][0]
    assert row["flow_status"] == "zero_change" and row["net_creation_cny"] == 0.0
    assert row["net_creation_shares"] == 0.0
    newest_quote["date"] = "2026-02-12"
    lagged = await etf_flows.fetch_etf_share_flows(["510300"], limit=1)
    assert lagged["stale"] is True and lagged["items"][0]["flow_status"] == "update_lag"
    assert lagged["items"][0]["latest_quote_date"] == "2026-02-12"
    assert lagged["items"][0]["date"] == DAYS[-1]

    share_values.clear()
    unavailable = await etf_flows.fetch_etf_share_flows(["159985"], limit=1)
    assert unavailable["items"] == [] and unavailable["status"] == "unavailable"
    assert unavailable["unavailable_reasons"] == {"159985": "insufficient_share_history"}


async def test_missing_nav_session_resets_streak_and_does_not_bridge(provider):
    share_values, nav_values, _, _, _ = provider
    share_values[DAYS[-4]] = "90"
    nav_values.pop(DAYS[-2])
    result = await etf_flows.fetch_etf_share_flows(["510300"], limit=7)
    assert result["status"] == "partial"
    assert result["unavailable_reasons"] == {"510300": "missing_consecutive_observations"}
    assert all(row["date"] < DAYS[-2] for row in result["items"])
    assert result["summary_signals"] == []

    nav_values.pop(DAYS[-1])
    result = await etf_flows.fetch_etf_share_flows(["510300"], limit=8)
    assert result["unavailable_reasons"] == {"510300": "missing_same_day_nav"}


async def test_excess_volume_blocks_bullish_tag(provider):
    _, _, volumes, _, _ = provider
    volumes[DAYS[-1]] = 125
    result = await etf_flows.fetch_etf_share_flows(["510300"], limit=1)
    assert result["items"][0]["vol_ratio_5d"] == 1.25
    assert result["items"][0]["divergence_code"] is None
    assert result["summary_signals"] == []


async def test_latest_redemption_blocks_bullish_signal_after_three_creations(provider):
    share_values, _, volumes, _, _ = provider
    share_values.update(zip(DAYS[-5:], ["100000", "150000", "200000", "250000", "230000"], strict=True))
    volumes[DAYS[-1]] = 80
    result = await etf_flows.fetch_etf_share_flows(["510300"], limit=4)

    assert [row["net_creation_shares"] for row in result["items"]] == [500_000_000] * 3 + [-200_000_000]
    latest = result["items"][-1]
    assert latest["date"] == DAYS[-1] and latest["price_change_5d_pct"] < 0 and latest["vol_ratio_5d"] == 0.8
    assert latest["divergence_code"] is None and latest["divergence_tag"] is None
    assert result["summary_signals"] == []


def test_divergence_two_redemptions_and_three_recent_creations():
    rows = [{"net_creation_shares": delta, "net_creation_cny": delta * 2} for delta in (5, 5, -1, 5)]
    code, tag = etf_flows._divergence(rows, None, -1, None, None)
    assert (code, tag) == ("bullish_share_divergence", etf_flows.BULLISH_TAG)
    rows = [{"net_creation_shares": -1, "net_creation_cny": -2}] * 2
    assert etf_flows._divergence(rows, 1, 2, 1.2, None) == (
        "bearish_redemption_divergence",
        etf_flows.BEARISH_TAG,
    )


async def test_historical_nav_fallback_parses_json_without_evaluating(monkeypatch):
    day = datetime.fromisoformat(DAYS[-1]).replace(tzinfo=MARKET_TZ)
    timestamp = int(day.timestamp() * 1000)
    script = f'var Data_netWorthTrend = [{{"x": {timestamp}, "y": 1.2345}}]; throw new Error();'

    def request(req):
        if req.url.host == "api.fund.eastmoney.com":
            return httpx.Response(503)
        return httpx.Response(200, text=script)

    async with httpx.AsyncClient(transport=httpx.MockTransport(request)) as client:
        result = await etf_flows._nav_history(client, asyncio.Semaphore(1), "510300", DAYS[0], DAYS[-1], 30)
    assert result == {DAYS[-1]: Decimal("1.2345")}


async def test_thermometer_only_reads_live_etf_previews_from_cache(monkeypatch, provider):
    def unavailable(*args, **kwargs):
        raise AssertionError("thermometer must not call the share flow feed")

    async def thermometer():
        return {"status": "available"}

    async def curated():
        return [{"symbol": "510300", "status": "available", "zero_stamp_duty": True}]

    await etf_flows.fetch_etf_share_flows(["510300"], limit=1)
    monkeypatch.setattr(etf_flows, "fetch_etf_share_flows", unavailable)
    monkeypatch.setattr(market_thermometer, "_load_market_thermometer", thermometer)
    monkeypatch.setattr(market_thermometer, "_load_curated_etf_pool", curated)
    summary = await market_thermometer.fetch_market_thermometer()
    pool = await market_thermometer.fetch_curated_etf_pool()
    assert summary["smart_money_divergences"][0]["symbol"] == "510300"
    assert pool[0]["share_flow"]["nav_per_share"] == 2.34567
    assert pool[0]["zero_stamp_duty"] is True
    etf_flows._CACHE.clear()
    assert (await market_thermometer.fetch_market_thermometer())["smart_money_divergences"] == []
    assert "share_flow" not in (await market_thermometer.fetch_curated_etf_pool())[0]


@pytest.mark.parametrize(
    "arguments",
    [{"symbols": ["bad"]}, {"limit": 251}, {"symbols": []}, {"start_date": "9999-12-30"}],
)
async def test_invalid_flow_inputs(arguments):
    with pytest.raises(ValueError):
        await etf_flows.fetch_etf_share_flows(**arguments)
