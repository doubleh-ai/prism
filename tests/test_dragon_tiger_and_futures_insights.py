"""Tests for Post-Close Dragon-Tiger List, 80-variety domestic futures universe, CZCE holdings, and deep card insights."""

from __future__ import annotations

from datetime import date

import pytest

from server import (
    capabilities,
    czce_futures,
    dragon_tiger,
    futures,
    futures_card_insights,
    futures_equity_bridge,
    futures_ontology,
    futures_signals,
    futures_workspace,
    platform_guide,
)
from server.agent import runtime
from server.agent.tools import NativeTools, native_catalog
from server.database import get_db
from server.research_context import EvidenceTracker
from server.work_lifecycle import Manager

CZCE_HOLDING_SAMPLE = """\
郑州商品交易所期货持仓排名表(2026-11-30)

品种：棉花CF                日期：2026-11-30
名次|会员简称      |成交量(手)|增减量    |会员简称      |持买仓量  |增减量    |会员简称      |持卖仓量  |增减量
1   |东证期货（代客）|42,100    |5,200     |中信期货（代客）|58,200    |2,450     |中粮期货（代客）|72,600    |3,100
2   |中信期货（代客）|36,800    |-1,100    |国泰君安（代客）|41,500    |1,120     |永安期货（代客）|49,800    |-850
3   |华泰期货（代客）|25,400    |800       |银河期货（代客）|33,100    |-620      |银河期货（代客）|38,400    |920
合计|              |104,300   |4,900     |              |132,800   |2,950     |              |160,800   |3,170
""".encode()


def test_complete_80_variety_domestic_universe_consistency():
    assert len(futures.PRODUCTS) == 80
    assert len(futures_workspace.UNIVERSE) == 80
    assert set(futures.PRODUCTS) == set(futures_workspace.UNIVERSE)
    assert set(futures_ontology.ONTOLOGY) == set(futures.PRODUCTS)
    assert {m.chain_id for m in futures_ontology.ONTOLOGY.values()} <= set(
        futures_equity_bridge.SUPPLY_CHAINS
    )
    exchanges = {row[1] for row in futures.PRODUCTS.values()}
    assert exchanges == {"SHFE", "INE", "DCE", "CZCE", "GFEX", "CFFEX"}
    # Spot check newly added varieties across all 6 exchanges
    for sym in (
        "PB",
        "WR",
        "FU",
        "BR",
        "AD",
        "BC",
        "JM",
        "J",
        "A",
        "B",
        "LG",
        "BZ",
        "CY",
        "PX",
        "SF",
        "SM",
        "RS",
        "PT",
        "PD",
        "IH",
        "IM",
        "TL",
    ):
        assert capabilities.FuturesArgs(symbol=sym).symbol == sym


def test_czce_parse_holdings_extracts_variety_members_and_sums():
    parsed = czce_futures.parse_holdings(CZCE_HOLDING_SAMPLE, "CF", date(2026, 11, 30))
    assert parsed["status"] == "collected"
    assert "CF" in parsed["contract"]
    assert parsed["data_as_of"] == "2026-11-30"
    long_side = parsed["sides"]["long"]
    short_side = parsed["sides"]["short"]
    assert long_side["quantity_sum"] == 132800
    assert long_side["change_sum"] == 2950
    assert short_side["quantity_sum"] == 160800
    assert short_side["change_sum"] == 3170
    assert long_side["members"][0]["member"] == "中信期货（代客）"
    assert short_side["members"][0]["member"] == "中粮期货（代客）"


def test_five_indicator_technicals_and_cotton_card_insights():
    bars = []
    for idx in range(75):
        close = 14800.0 + idx * 12.5 + ((idx % 5) - 2) * 18.0
        bars.append(
            {
                "date": f"2026-09-{(idx % 28) + 1:02d}",
                "open": close - 15.0,
                "high": close + 35.0,
                "low": close - 30.0,
                "close": close,
                "volume": 220000 + idx * 800,
                "open_interest": 540000 + idx * 400,
            }
        )
    tech = futures_signals.technicals(bars)
    for key in (
        "ma5",
        "ma10",
        "ma20",
        "ma60",
        "macd_dif",
        "macd_dea",
        "macd_hist",
        "kdj_k",
        "kdj_d",
        "kdj_j",
        "boll_mid",
        "boll_upper",
        "boll_lower",
        "boll_pct_b",
        "rsi14",
        "atr14",
    ):
        assert tech[key] is not None, key

    ranking = czce_futures.parse_holdings(CZCE_HOLDING_SAMPLE, "CF", date(2026, 11, 30))
    card = {
        "symbol": "CF",
        "name": "棉花",
        "exchange": "CZCE",
        "market": {"status": "collected", "values": {"close": bars[-1]["close"]}},
        "basis": {
            "status": "collected",
            "values": {
                "spot_price": 16817.0,
                "futures_price": 15610.0,
                "futures_contract": "2701",
                "basis": 1207.0,
                "basis_pct": 7.1773,
            },
        },
        "inventory": {
            "status": "collected",
            "values": {"quantity": 71, "change": 0, "unit": "张", "segment": "棉花 · 总计"},
        },
        "technicals": {"status": "collected", "values": tech},
        "positioning": {
            "status": "collected",
            "values": {
                "volume": 283605,
                "open_interest": 571431,
                "change": -10300,
                "volume_to_interest": 0.4963,
            },
        },
        "rankings": {"status": "collected", "values": ranking},
    }
    futures_card_insights.attach_card_insights(card)
    ins = card["card_insights"]
    assert ins["basis"]["tone"] == "bull"
    assert "深度现货升水" in ins["basis"]["badge"]
    assert len(ins["basis"]["why_exists"]) > 20
    assert len(ins["basis"]["market_impact"]) > 20
    assert "2,840 吨" in ins["inventory"]["converted_note"]
    assert len(ins["technicals"]) == 5
    assert [row["id"] for row in ins["technicals"]] == ["ma", "macd", "kdj", "boll", "rsi_atr"]
    assert ins["rankings"]["top_long"][0]["member"] == "中信期货（代客）"
    assert ins["rankings"]["top_short"][0]["member"] == "中粮期货（代客）"


@pytest.mark.asyncio
async def test_dragon_tiger_synthesis_routes_and_native_agent_tool(
    client, auth_cookies, test_user, monkeypatch
):
    assert dragon_tiger.classify_seat_tag("机构专用")["tone"] == "inst"
    assert dragon_tiger.classify_seat_tag("深股通专用")["tone"] == "north"
    assert (
        dragon_tiger.classify_seat_tag("东方财富证券股份有限公司拉萨团结路第二证券营业部")["tone"] == "retail"
    )
    assert dragon_tiger.classify_seat_tag("国盛证券有限责任公司宁波桑田路证券营业部")["tone"] == "hot"

    raw_rows = [
        {
            "SECURITY_CODE": "000977",
            "SECURITY_NAME_ABBR": "浪潮信息",
            "TRADE_DATE": "2026-12-01 00:00:00",
            "CLOSE_PRICE": 48.5,
            "CHANGE_RATE": 10.02,
            "TURNOVERRATE": 12.6,
            "BILLBOARD_NET_AMT": 325000000.0,
            "BILLBOARD_BUY_AMT": 680000000.0,
            "BILLBOARD_SELL_AMT": 355000000.0,
            "BILLBOARD_DEAL_AMT": 1035000000.0,
            "ACCUM_AMOUNT": 6200000000.0,
            "DEAL_NET_RATIO": 5.24,
            "EXPLANATION": "日涨幅偏离值达到7%的前5只证券",
            "EXPLAIN": "机构与游资主买封板",
        }
    ]
    org_rows = [
        {
            "SECURITY_CODE": "000977",
            "BUY_TIMES": 2,
            "SELL_TIMES": 0,
            "BUY_AMT": 180000000.0,
            "SELL_AMT": 0.0,
            "NET_BUY_AMT": 180000000.0,
        }
    ]
    board = dragon_tiger.synthesize_ashare_lhb("2026-12-01", raw_rows, org_rows, ["2026-12-01"])
    assert board["summary"]["total_stocks"] == 1
    assert board["summary"]["inst_buy_stocks"] == 1
    assert board["items"][0]["inst_net_amt"] == 180000000.0

    async def fake_ashare(trade_date=""):
        return board

    async def fake_seats(ticker, trade_date):
        return {
            "ok": True,
            "ticker": ticker,
            "trade_date": trade_date,
            "buy_seats": [
                {
                    "seat_name": "机构专用",
                    "tag": "机构专用",
                    "tone": "inst",
                    "buy": 95000000,
                    "sell": 0,
                    "net": 95000000,
                }
            ],
            "sell_seats": [
                {
                    "seat_name": "中信证券北京总部",
                    "tag": "营业部席位",
                    "tone": "broker",
                    "buy": 0,
                    "sell": 42000000,
                    "net": -42000000,
                }
            ],
            "verdict": "买方前五出现机构专用净买入主导。",
            "verdict_tone": "bull",
            "source": {"name": "测试龙虎榜", "url": "https://data.eastmoney.com/stock/tradedetail.html"},
        }

    async def fake_fut_lhb():
        return {
            "ok": True,
            "trade_date": "2026-11-30",
            "summary": {"headline": "期货主力持仓汇总", "bullets": ["棉花净空微增"]},
            "items": [
                {
                    "symbol": "CF",
                    "name": "棉花",
                    "exchange": "CZCE",
                    "contract": "品种汇总（CF）",
                    "long_sum": 132800,
                    "short_sum": 160800,
                    "long_chg": 2950,
                    "short_chg": 3170,
                    "net_chg": -220,
                    "ls_ratio": 0.83,
                }
            ],
        }

    monkeypatch.setattr(dragon_tiger, "fetch_ashare_lhb", fake_ashare)
    monkeypatch.setattr(dragon_tiger, "fetch_ashare_stock_seats", fake_seats)
    monkeypatch.setattr(dragon_tiger, "fetch_futures_lhb", fake_fut_lhb)

    r1 = await client.get("/api/lhb/ashare", cookies=auth_cookies)
    assert r1.status_code == 200 and r1.json()["items"][0]["ticker"] == "000977"
    r2 = await client.get("/api/lhb/ashare/000977/seats?date=2026-12-01", cookies=auth_cookies)
    assert r2.status_code == 200 and r2.json()["buy_seats"][0]["tone"] == "inst"
    r3 = await client.get("/api/lhb/futures", cookies=auth_cookies)
    assert r3.status_code == 200 and r3.json()["items"][0]["symbol"] == "CF"

    # Platform guide & Native Agent tool execution
    guide = platform_guide.lookup_platform_guide(topic="lhb_board")
    assert guide["matched_topics"] == ["lhb_board"]
    catalog_ids = {t["id"] for t in native_catalog()}
    assert "dragon_tiger_summary" in catalog_ids

    runtime.init_runtime_db()
    user = test_user["username"]
    with get_db() as db:
        db.execute("INSERT INTO conversations(id, username) VALUES(?, ?)", ["conv-lhb-1", user])

    mgr = Manager()
    try:
        agent_lease = mgr.admit("agent", persist_required=False)
        ctx = {"username": user, "conv_id": "conv-lhb-1", "run_id": "run-lhb-1"}
        monkeypatch.setattr(capabilities, "_run_parent", lambda c: agent_lease if c == ctx else None)
        tracker = EvidenceTracker("run-lhb-1")
        ex = NativeTools(ctx, agent_lease, tracker)
        res_a = await ex.execute("dragon_tiger_summary", {"scope": "ashare"}, "c1")
        assert res_a["ok"] is True
        assert res_a["data"]["summary"]["total_stocks"] == 1
        assert res_a["call"]["target"]["view"] == "lhb"
        res_s = await ex.execute("dragon_tiger_summary", {"scope": "stock_seats", "ticker": "000977"}, "c2")
        assert res_s["ok"] is True
        assert res_s["data"]["buy_seats"][0]["tag"] == "机构专用"
        res_f = await ex.execute("dragon_tiger_summary", {"scope": "futures"}, "c3")
        assert res_f["ok"] is True
        assert res_f["data"]["items"][0]["symbol"] == "CF"
    finally:
        agent_lease.release()
