"""Offline broad-market feed, metric and Panorama integration coverage."""

import asyncio
import json
from collections import Counter
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from server import market_breadth, market_thermometer
from server.market.clock import MARKET_TZ

NOW = datetime(2026, 1, 9, 15, 46, tzinfo=MARKET_TZ)
STAMP = NOW.replace(hour=15, minute=0)
SESSIONS = [
    NOW.date() - timedelta(days=offset)
    for offset in range(1, 42)
    if (NOW.date() - timedelta(days=offset)).weekday() < 5
]


def stock(code, price, pct, *, name="示例股份", high=None, low=None, listing=20190430, volume=100):
    return {
        "f12": code,
        "f14": name,
        "f2": price,
        "f3": pct,
        "f5": volume,
        "f15": max(10, price) if high is None else high,
        "f16": min(10, price) if low is None else low,
        "f18": 10,
        "f26": listing,
        "f124": int(STAMP.timestamp()),
    }


@pytest.fixture
def breadth_feed(monkeypatch):
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)

    state = SimpleNamespace(
        mono=0,
        stocks=[
            stock("600001", 11, 10),
            stock("688001", 11, 10, high=12),
            stock("301001", 8, -20),
            stock("920001", 13, 30),
            stock("000001", 10, 0),
            stock("600002", 11, 10, name="*ST 样本"),
            stock("000002", 11, 10, listing=20260107),
            stock("600003", 10, 0, volume=0),
        ],
        calls=Counter(),
        unavailable=False,
        primary_unavailable=False,
        list_stalls=False,
        invalid_page=False,
        sina_available=False,
        sina_sectors_available=False,
        sina_sector_encoding="gb18030",
        sina_session_days=(NOW.date(), NOW.date()),
        stale_sectors=False,
        exchange_history=False,
    )
    sector_rows = [
        {"f12": "BK0001", "f3": 4.5, "f14": "行业甲", "f124": int(STAMP.timestamp())},
        {"f12": "BK0002", "f3": -3.2, "f14": "行业乙", "f124": int(STAMP.timestamp())},
        {"f12": "BK0003", "f3": 0.7, "f14": "行业丙", "f124": int(STAMP.timestamp())},
    ]

    async def get_quotes(symbols):
        assert symbols == ["sh000001", "sz399001"]
        return {
            symbol: {
                "turnover_yi": amount,
                "status": "available",
                "data_as_of": STAMP.isoformat(),
                "source_url": f"https://qt.gtimg.cn/q={symbol}",
            }
            for symbol, amount in zip(symbols, [75, 50], strict=True)
        }

    async def respond(request):
        params = request.url.params
        if request.url.host == "yunhq.sse.com.cn":
            assert state.exchange_history and request.url.port == 32042
            assert request.url.path.endswith("/000001") and params["period"] == "day"
            assert request.headers["referer"] == "https://www.sse.com.cn/"
            state.calls["sse_history"] += 1
            rows = [[int(day.strftime("%Y%m%d")), 10, 11, 9, 10, 100, 6e9] for day in SESSIONS]
            return httpx.Response(200, json={"code": "000001", "kline": rows})
        if request.url.host == "www.szse.cn":
            assert state.exchange_history and params["code"] == "399001" and params["cycleType"] == "32"
            assert request.headers["referer"] == "https://www.szse.cn/market/trend/index.html"
            state.calls["szse_history"] += 1
            rows = [[str(day), "10", "10", "9", "11", "0", "0", 100, 4e9] for day in SESSIONS]
            return httpx.Response(200, json={"code": "0", "data": {"code": "399001", "picupdata": rows}})
        if request.url.host == "hq.sinajs.cn":
            if not state.sina_available:
                return httpx.Response(503)
            assert request.headers["referer"] == "https://finance.sina.com.cn/"
            state.calls["sina_session"] += 1
            lines = []
            for code, day in zip(("sh000001", "sz399001"), state.sina_session_days, strict=True):
                row = ["指数", *["0"] * 8, "6000000000", *["0"] * 20, str(day), "15:00:00"]
                payload = ",".join(row)
                lines.append(f'var hq_str_{code}="{payload}"')
            return httpx.Response(200, content="\n".join(lines).encode("gb18030"))
        if request.url.path == "/q/view/newSinaHy.php":
            assert request.url.host == "vip.stock.finance.sina.com.cn"
            assert request.headers["referer"] == "https://finance.sina.com.cn/"
            state.calls["sina_sectors"] += 1
            if not state.sina_sectors_available:
                return httpx.Response(503)
            rows = {
                "new_blhy": "new_blhy, 玻璃行业 ,19,12.58,-0.76,-5.7432",
                "new_glql": "new_glql,公路桥梁,20,6.73,0.15,2.5000",
                "new_dzxx": "new_dzxx,电子信息,10,13.94,0.1,0.7",
                "invalid": "invalid,无效,19,12.58,0.76,10",
                "new_nan": "new_nan,无效,19,12.58,0.76,NaN",
                "new_short": "new_short,无效,19",
            }
            script = "var S_Finance_bankuai_sinaindustry = " + json.dumps(rows, ensure_ascii=False) + ";"
            return httpx.Response(200, content=script.encode(state.sina_sector_encoding))
        if request.url.host == "vip.stock.finance.sina.com.cn":
            assert params["node"] == "hs_a"
            if request.url.path.endswith("getHQNodeStockCount"):
                return httpx.Response(200, json=str(len(state.stocks)))
            assert request.url.path.endswith("getHQNodeData")
            state.calls["sina_stocks"] += 1
            page = int(params["page"])
            return httpx.Response(
                200,
                json=[
                    {
                        "code": row["f12"],
                        "name": row["f14"],
                        "trade": row["f2"],
                        "changepercent": row["f3"],
                        "volume": row["f5"],
                        "high": row["f15"],
                        "low": row["f16"],
                        "settlement": row["f18"],
                        "ticktime": "15:00:00",
                    }
                    for row in state.stocks[(page - 1) * 4 : page * 4]
                ],
            )
        if request.url.host == "push2his.eastmoney.com":
            code = params["secid"]
            state.calls[code] += 1
            if state.exchange_history:
                return httpx.Response(503)
            amt = 6_000_000_000 if code == "1.000001" else 4_000_000_000
            return httpx.Response(
                200,
                json={
                    "data": {
                        "code": code[2:],
                        "klines": [
                            f"{day},10,10,11,9,100,{amt}" for day in [*reversed(SESSIONS), NOW.date()]
                        ],
                    }
                },
            )
        assert request.url.host in {"push2.eastmoney.com", "push2delay.eastmoney.com"}
        is_sector = params["fs"] == "m:90+t:2"
        state.calls[(request.url.host, "sectors" if is_sector else "stocks")] += 1
        if state.list_stalls:
            await asyncio.Future()
        if state.unavailable or (state.primary_unavailable and request.url.host == "push2.eastmoney.com"):
            return httpx.Response(503)
        page = int(params["pn"])
        assert params["fid"] == "f12"
        rows = sector_rows if is_sector else state.stocks
        if is_sector and state.stale_sectors:
            rows = [{**row, "f124": int((STAMP - timedelta(days=1)).timestamp())} for row in rows]
        # The upstream applies a 4-row page cap independently of the requested size.
        part = rows[(page - 1) * 4 : page * 4]
        if state.invalid_page and page == 2 and not is_sector:
            part = rows[:4]
        return httpx.Response(200, json={"data": {"total": len(rows), "diff": part}})

    monkeypatch.setattr(market_breadth, "datetime", FrozenDatetime)
    monkeypatch.setattr(market_breadth, "time", SimpleNamespace(monotonic=lambda: state.mono))
    monkeypatch.setattr(market_breadth, "_CACHE", {})
    monkeypatch.setattr(market_breadth, "_INFLIGHT", {})
    monkeypatch.setattr(market_breadth, "_LAST_SNAPSHOT", None)
    market_thermometer.reset_thermometer_caches_for_tests()
    monkeypatch.setattr(market_breadth, "fetch_autopilot_quotes", get_quotes)
    monkeypatch.setattr(
        market_breadth.public_network,
        "async_client",
        lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(respond), **kwargs),
    )
    return state


async def test_market_breadth_full_market_score_and_shared_cache(breadth_feed):
    summary, full = await asyncio.gather(
        market_breadth.fetch_breadth_summary(), market_breadth.fetch_market_breadth_sentiment()
    )
    assert summary == {
        "status": "available",
        "advancers": 5,
        "decliners": 1,
        "advance_decline_ratio": 5.0,
        "limit_up_count": 2,
        "limit_down_count": 1,
        "broken_limit_rate_pct": 33.3333,
        "intraday_vol_pace_ratio": 1.25,
        "volume_price_divergence": "volume_price_confirm_up",
        "sentiment_score": 75.4,
        "sentiment_regime": "情绪活跃",
        "data_as_of": STAMP.isoformat(),
    }
    assert full["unchanged"] == 1 and full["touched_limit_up_count"] == 3
    assert full["st_excluded"] is True
    assert full["limit_rules_pct"] == {"main": 10, "star": 20, "gem": 20, "bse": 30}
    assert full["unavailable_fields"] == []
    assert full["total_turnover_cny"] == 12_500_000_000
    assert full["total_turnover_yi"] == 125
    assert full["turnover_20d_avg_yi"] == 100
    assert full["turnover_vs_20d_ratio"] == 1.25
    assert full["leading_sectors"][0]["name"] == "行业甲"
    assert full["lagging_sectors"][0]["name"] == "行业乙"
    assert full["source_url"].startswith("https://quote.eastmoney.com/")
    assert full["score_methodology"]["weights_pct"] == {
        "advancing_share": 45,
        "limit_balance": 20,
        "limit_hold_rate": 20,
        "turnover": 15,
    }
    before = breadth_feed.calls.copy()
    without_sectors = await market_breadth.fetch_market_breadth_sentiment(include_sectors=False)
    assert "leading_sectors" not in without_sectors and "lagging_sectors" not in without_sectors
    assert breadth_feed.calls == before
    assert before["push2.eastmoney.com", "stocks"] == 2
    assert before["push2.eastmoney.com", "sectors"] == 1
    assert before["1.000001"] == before["0.399001"] == 1


async def test_market_breadth_zero_and_missing_metrics(breadth_feed):
    breadth_feed.stocks = [stock("920001", 7, -30), stock("688001", 9, -10), stock("301001", 10, 0)]
    row = await market_breadth.fetch_market_breadth_sentiment(include_sectors=False)
    assert row["advancers"] == row["advance_decline_ratio"] == row["limit_up_count"] == 0
    assert row["limit_down_count"] == 1
    assert row["touched_limit_up_count"] == 0 and row["broken_limit_rate_pct"] is None
    assert row["unavailable_fields"] == ["broken_limit_rate_pct"]
    breadth_feed.stocks[1]["f3"] = "-"
    breadth_feed.stocks[1]["f18"] = "-"
    metrics, _ = market_breadth._stock_metrics(breadth_feed.stocks, NOW, SESSIONS)
    assert metrics["advancers"] is None
    assert metrics["limit_up_count"] is None
    assert metrics["touched_limit_up_count"] is None


async def test_fallback_stale_and_incomplete_market_pages(breadth_feed):
    breadth_feed.primary_unavailable = True
    available = await market_breadth.fetch_market_breadth_sentiment()
    assert available["advancers"] == 5
    assert breadth_feed.calls["push2delay.eastmoney.com", "stocks"] == 2
    breadth_feed.mono = 121
    breadth_feed.invalid_page = True
    stale = await market_breadth.fetch_market_breadth_sentiment()
    assert stale["status"] == "stale" and stale["stale"]
    assert stale["data_as_of"] == available["data_as_of"] and stale["advancers"] == 5
    breadth_feed.mono += market_breadth._MAX_STALE_SECONDS + 1
    missing = await market_breadth.fetch_market_breadth_sentiment()
    assert missing["advancers"] is None and missing["limit_up_count"] is None
    assert "advancers" in missing["unavailable_fields"] and "sentiment_score" in missing["unavailable_fields"]
    assert missing["total_turnover_yi"] == 125


async def test_independent_sina_fallback_includes_beijing_quotes(breadth_feed):
    breadth_feed.unavailable = True
    breadth_feed.sina_available = True
    breadth_feed.stocks[6]["f14"] = "C新股"
    result = await market_breadth.fetch_market_breadth_sentiment()
    assert result["source"] == "新浪沪深京 A 股行情"
    assert result["data_as_of"] == STAMP.isoformat()
    assert result["advancers"] == 5 and result["limit_up_count"] == 2
    assert result["unavailable_fields"] == ["leading_sectors", "lagging_sectors"]
    assert breadth_feed.calls["sina_session"] == 1 and breadth_feed.calls["sina_stocks"] == 2


@pytest.mark.parametrize(("stale_sectors", "encoding"), [(False, "gb18030"), (True, "utf-8")])
async def test_sina_industry_sector_fallback(breadth_feed, stale_sectors, encoding):
    breadth_feed.unavailable = not stale_sectors
    breadth_feed.stale_sectors = stale_sectors
    breadth_feed.sina_available = breadth_feed.sina_sectors_available = True
    breadth_feed.sina_sector_encoding = encoding
    result = await market_breadth.fetch_market_breadth_sentiment()
    assert result["data_as_of"] == STAMP.isoformat()
    assert result["unavailable_fields"] == []
    assert [row["name"] for row in result["leading_sectors"]] == ["公路桥梁", "电子信息", "玻璃行业"]
    assert result["lagging_sectors"][0] == {
        "code": "new_blhy",
        "name": "玻璃行业",
        "change_pct": -5.7432,
        "data_as_of": STAMP.isoformat(),
        "source_url": "https://vip.stock.finance.sina.com.cn/mkt/#sinahy",
    }
    assert breadth_feed.calls["sina_session"] == breadth_feed.calls["sina_sectors"] == 1


@pytest.mark.parametrize("matching_indices", [False, True])
async def test_sina_sectors_require_the_snapshot_session(breadth_feed, matching_indices):
    yesterday = NOW.date() - timedelta(days=1)
    breadth_feed.stale_sectors = True
    breadth_feed.sina_available = breadth_feed.sina_sectors_available = True
    breadth_feed.sina_session_days = (yesterday, yesterday if matching_indices else NOW.date())
    result = await market_breadth.fetch_market_breadth_sentiment()
    assert result["data_as_of"] == STAMP.isoformat()
    assert result["leading_sectors"] is None and result["lagging_sectors"] is None
    assert result["unavailable_fields"] == ["leading_sectors", "lagging_sectors"]
    assert breadth_feed.calls["sina_session"] == breadth_feed.calls["sina_sectors"] == 1


async def test_sina_fallback_with_stalled_eastmoney_nodes(breadth_feed, monkeypatch):
    breadth_feed.list_stalls = True
    breadth_feed.sina_available = breadth_feed.sina_sectors_available = True
    monkeypatch.setattr(market_breadth, "_LIST_TIMEOUT", 0.05)
    monkeypatch.setattr(market_breadth, "_SECTOR_LIST_TIMEOUT", 0.03)
    monkeypatch.setattr(market_breadth, "_STOCK_FALLBACK_DELAY", 0.01)
    result = await asyncio.wait_for(market_breadth.fetch_market_breadth_sentiment(), timeout=0.5)
    assert result["unavailable_fields"] == []
    assert result["source"] == "新浪沪深京 A 股行情"
    assert result["leading_sectors"][0]["code"] == "new_glql"
    assert breadth_feed.calls["push2delay.eastmoney.com", "stocks"] == 1
    assert breadth_feed.calls["push2delay.eastmoney.com", "sectors"] == 1
    assert breadth_feed.calls["sina_session"] == 1


async def test_official_history_fallback_preserves_amounts_and_provenance(breadth_feed):
    breadth_feed.exchange_history = True
    result = await market_breadth.fetch_market_breadth_sentiment(include_sectors=False)
    assert result["turnover_20d_avg_yi"] == 100
    assert result["turnover_vs_20d_ratio"] == 1.25
    assert "yunhq.sse.com.cn:32042/v1/sh1/dayk/000001" in result["turnover_sources"]["history"]["sh000001"]
    assert "code=399001" in result["turnover_sources"]["history"]["sz399001"]
    assert breadth_feed.calls["sse_history"] == breadth_feed.calls["szse_history"] == 1


async def test_market_thermometer_and_authenticated_breadth_route(
    breadth_feed, monkeypatch, client, auth_cookies
):
    async def indexes(items):
        return [
            {
                "symbol": code,
                "name": name,
                "status": "available",
                "above_ma20": True,
                "vol_ratio_5d": 1.2,
                "turnover_yi": 50,
                "price": 3000,
            }
            for code, name in items
        ]

    monkeypatch.setattr(market_thermometer, "_observations", indexes)
    monkeypatch.setattr(market_thermometer, "extract_futures_wind_vane", lambda: [])
    unauthenticated = await client.get("/api/market/thermometer")
    assert unauthenticated.status_code == 401 and not breadth_feed.calls
    invalid = await client.get("/api/market/thermometer?unexpected=1", cookies=auth_cookies)
    assert invalid.status_code == 422 and not breadth_feed.calls
    rendered = await client.get("/api/market/thermometer?bg=1", cookies=auth_cookies)
    assert rendered.status_code == 200
    tool = await market_thermometer.fetch_market_thermometer()
    assert tool["breadth_summary"] == rendered.json()["breadth_summary"]
    assert tool["down_count"] == 1 and tool["up_count"] == 5
    assert breadth_feed.calls["push2.eastmoney.com", "stocks"] == 2
    assert breadth_feed.calls["push2.eastmoney.com", "sectors"] == 0


async def test_thermometer_returns_stale_breadth_while_background_refresh_finishes(monkeypatch):
    release = asyncio.Event()
    stale = {"status": "available", "advancers": 5, "decliners": 1}
    fresh = {"status": "available", "advancers": 6, "decliners": 2}

    async def refresh():
        await release.wait()
        return fresh

    async def indexes(items):
        return [
            {"symbol": code, "name": name, "status": "unavailable", "price": None} for code, name in items
        ]

    market_thermometer.reset_thermometer_caches_for_tests()
    monkeypatch.setattr(market_thermometer, "_BREADTH_WAIT_SECONDS", 0.01)
    monkeypatch.setattr(market_thermometer, "_observations", indexes)
    monkeypatch.setattr(market_thermometer, "extract_futures_wind_vane", lambda: [])
    monkeypatch.setattr(market_breadth, "_CACHE", {})
    monkeypatch.setattr(market_breadth, "_INFLIGHT", {})
    monkeypatch.setattr(market_breadth, "_LAST_SNAPSHOT", (market_breadth.time.monotonic(), stale))
    monkeypatch.setattr(market_breadth, "_collect_snapshot", refresh)

    try:
        async with asyncio.timeout(1.0):
            first = await market_thermometer.fetch_market_thermometer()
        assert first["up_count"] == 5 and first["breadth_summary"]["status"] == "stale"
        assert not market_breadth._INFLIGHT["snapshot"].done()
    finally:
        release.set()
        if task := market_breadth._INFLIGHT.get("snapshot"):
            await task

    second = await market_thermometer.fetch_market_thermometer()
    assert second["up_count"] == 6 and second["breadth_summary"]["status"] == "available"
