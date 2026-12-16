"""Tests for global overseas futures benchmarks, domestic parity linkage, 30d views & buy/sell-side research."""

from __future__ import annotations

import json
from datetime import datetime

import httpx
import pytest

from server import (
    event_radar,
    futures_fundamental_research,
    futures_global,
    futures_institutional_refresh,
    futures_institutional_sources,
    futures_institutional_views,
    futures_workspace,
)
from server.work_lifecycle import Manager

SAMPLE_HF_QUOTES = (
    'var hq_str_fx_susdcnh="22:00:18,7.2500,7.2505,7.2515,52,7.2400,7.2568,7.2316,7.2500,离岸人民币（香港）,-0.02,0.01,0.001,,7.30,7.10,,2026-11-30";\n'
    'var hq_str_hf_CL="83.90,,83.82,83.85,84.55,82.71,20:59:42,83.00,83.45,0,3,7,2026-11-30,纽约原油,0";\n'
    'var hq_str_hf_OIL="91.75,,91.66,91.68,92.42,90.20,20:59:45,90.80,90.62,0,3,7,2026-11-30,布伦特原油,117388";\n'
    'var hq_str_hf_GC="3672.50,,3673.00,3673.30,3731.30,3666.40,20:59:46,3650.00,3684.10,0,2,2,2026-11-30,纽约黄金,0";\n'
    'var hq_str_hf_SI="44.00,,43.97,43.98,45.23,43.80,20:59:46,43.70,44.07,0,4,3,2026-11-30,纽约白银,0";\n'
    'var hq_str_hf_CAD="12160.00,,12168.00,12170.00,12373.50,12154.50,20:59:34,12250.00,12346.50,0,1,1,2026-11-30,伦敦铜,0";\n'
)
SAMPLE_FX = 'v_whUSDCNH="200~离岸人民币~whUSDCNH~7.2500~7.2400~7.2350";\n'
SAMPLE_KLINE = (
    "/*<script>location.href='//sina.com';</script>*/\n"
    "=([\n"
    + ",\n".join(
        f'{{"date":"2026-10-{(i % 28) + 1:02d}","open":"{80 + i * 0.2:.2f}","high":"{81 + i * 0.2:.2f}",'
        f'"low":"{79 + i * 0.2:.2f}","close":"{80.5 + i * 0.2:.2f}","volume":"12000","position":"95000"}}'
        for i in range(25)
    )
    + "\n]);"
)


@pytest.fixture(autouse=True)
def _clean_global_caches():
    futures_global.reset_caches()
    futures_fundamental_research.reset_table_flag()
    yield
    futures_global.reset_caches()
    futures_fundamental_research.reset_table_flag()


def test_parse_sina_hf_quotes_and_domestic_parity_math():
    quotes = futures_global.parse_sina_hf_quotes(SAMPLE_HF_QUOTES)
    assert set(quotes) == {"CL", "OIL", "GC", "SI", "CAD"}
    assert quotes["CL"]["price"] == 83.9
    assert quotes["CL"]["change_pct"] == round((83.90 - 83.00) / 83.00 * 100.0, 2)
    fx = futures_global.parse_usdcnh(SAMPLE_FX)
    assert fx == 7.25

    oil_parity = futures_global._compute_parity_item(
        futures_global.GLOBAL_BENCHMARKS["CL"], quotes["CL"], "SC", 620.0, fx
    )
    assert oil_parity is not None
    assert oil_parity["rmb_equiv"] == round(83.9 * 7.25, 2)
    assert oil_parity["spread"] == round(620.0 - oil_parity["rmb_equiv"], 2)
    assert "升水" in oil_parity["note"]

    cu_parity = futures_global._compute_parity_item(
        futures_global.GLOBAL_BENCHMARKS["CAD"], quotes["CAD"], "CU", 98500.0, fx
    )
    assert cu_parity is not None
    assert cu_parity["shfe_lme_ratio"] == round(98500.0 / 12160.0, 2)
    assert "沪伦比" in cu_parity["note"]


@pytest.mark.asyncio
async def test_global_quotes_and_global_card_routes(client, auth_cookies, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 30, 20, 59, 50, tzinfo=futures_global.SHANGHAI).astimezone(tz)

    monkeypatch.setattr(futures_global, "datetime", Clock)

    def respond(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "hq.sinajs.cn" in url:
            aligned = SAMPLE_HF_QUOTES.replace("22:00:18", "20:59:47")
            return httpx.Response(200, content=aligned.encode("gbk"))
        if "qt.gtimg.cn" in url:
            return httpx.Response(200, content=SAMPLE_FX.encode("gbk"))
        if "GlobalFuturesService.getGlobalFuturesDailyKLine" in url:
            return httpx.Response(200, content=SAMPLE_KLINE.encode("utf-8"))
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(
        futures_global.public_network,
        "async_client",
        lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )

    q_res = await client.get("/api/futures/global/quotes", cookies=auth_cookies)
    assert q_res.status_code == 200
    q_body = q_res.json()
    assert q_body["usdcnh"] == 7.25
    cl_tile = next(b for b in q_body["benchmarks"] if b["code"] == "CL")
    assert cl_tile["quote_preview"]["close"] == 83.9

    c_res = await client.get("/api/futures/global/CL/card", cookies=auth_cookies)
    assert c_res.status_code == 200
    card = c_res.json()
    assert card["is_global"] is True
    assert card["code"] == "CL"
    assert card["exchange"] == "NYMEX"
    assert card["market"]["status"] == "collected"
    assert card["technicals"]["status"] == "collected"
    assert any("Brent" in sp["label"] for sp in card["cross_spreads"])
    assert any(dp["symbol"] == "SC" for dp in card["domestic_peers"])

    missing_res = await client.get("/api/futures/global/NOT_A_CODE/card", cookies=auth_cookies)
    assert missing_res.status_code == 404


@pytest.mark.asyncio
async def test_buy_sell_side_fundamental_research_baseline_and_ai_cache(client, auth_cookies, monkeypatch):
    fake_card = {
        "symbol": "JM",
        "name": "焦煤",
        "percentiles": {"close_pct_5y": 18.5, "open_interest_pct_rank": 82.0},
        "basis": {
            "status": "collected",
            "values": {"spot_price": 1420, "futures_price": 1350, "basis": 70, "basis_rate_pct": 4.93},
        },
        "inventory": {"status": "collected", "values": {"quantity": 1200, "change": -150, "unit": "手"}},
        "spread": {
            "status": "collected",
            "values": {"near_contract": "jm2701", "far_contract": "jm2705", "far_minus_near": -35},
        },
        "margins": [
            {
                "name": "螺矿煤盘面原料差",
                "unit": "元/吨",
                "status": "collected",
                "values": {
                    "current": 1265.8,
                    "pct_5y": 13.6,
                    "span_label": "近5年",
                    "hint": "成材相对炉料偏弱",
                },
            }
        ],
        "global_linkage": {"status": "not_applicable", "items": [], "cross_spreads": []},
        "research_brief": {
            "fundamentals": {
                "rows": [
                    {
                        "label": "进口焦煤库存",
                        "scope": "16个港口",
                        "current": 753.45,
                        "previous": 783.08,
                        "change": -29.63,
                        "unit": "万吨",
                    }
                ]
            },
            "institutions": {
                "window_days": 30,
                "items": [
                    {
                        "institution": "瑞达期货",
                        "stance": "neutral",
                        "published_on": "2026-11-30",
                        "summary": "供应恢复偏慢支撑近月",
                    }
                ],
                "history_items": [],
            },
        },
    }
    baseline = futures_fundamental_research.build_fundamental_research("JM", fake_card)
    assert baseline["symbol"] == "JM"
    assert baseline["sell_side_consensus"]
    assert (
        "升水" in baseline["buy_side_focus"]["bull_thesis"]
        or "去化" in baseline["buy_side_focus"]["bull_thesis"]
    )
    assert "Back" in baseline["buy_side_focus"]["pricing_check"]
    assert baseline["ai_deep"] is None

    async def fake_run_text(prompt, *, timeout=45, output_format="text", model_id=None, owner):
        assert owner and model_id
        return json.dumps(
            {
                "core_contradiction": "港口库存去化与下游低利润钢厂冬储节奏的现实-预期赛跑。",
                "sell_side_consensus": [
                    "16港焦煤库存降至753.45万吨（环比-29.63万吨）",
                    "螺矿煤原料差位于近5年13.6%低分位",
                ],
                "buy_side_bull": "现货升水近5%叠加近强远弱Back结构，空头临近交割面临基差修复压力。",
                "buy_side_bear": "钢厂微利约束高价追涨补库空间，上方受制于蒙煤通关恢复预期。",
                "expectation_gap": "价格位于近5年18.5%低位且持仓82%高拥挤，悲观预期计价较满。",
                "key_signposts": ["甘其毛都蒙煤日通关车数", "247家钢厂日均铁水产量", "独立焦企冬储补库斜率"],
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(futures_fundamental_research, "run_text_async", fake_run_text)
    monkeypatch.setattr(futures_workspace, "card", lambda code: _async_return(fake_card))
    monkeypatch.setattr(futures_workspace.futures_interpretation, "enrich", lambda c: c)

    res = await client.post("/api/futures/JM/fundamental-research", cookies=auth_cookies)
    assert res.status_code == 200
    ai_deep = res.json()["ai_deep"]
    assert "753.45" in " ".join(ai_deep["sell_side_consensus"])
    assert len(ai_deep["key_signposts"]) == 3

    reloaded = futures_fundamental_research.build_fundamental_research("JM", fake_card)
    assert reloaded["ai_deep"] is not None
    assert reloaded["ai_deep"]["core_contradiction"] == ai_deep["core_contradiction"]


async def _async_return(val):
    return val


@pytest.mark.asyncio
async def test_30d_institutional_history_and_precious_metals_dual_heading(monkeypatch):
    now = datetime.fromisoformat("2026-11-30T11:00:00+08:00")
    art = (
        '<meta charset="utf-8"><div class="work_article"><h1>瑞达期货晨会纪要观点20261130</h1>'
        "<p><span>时间：2026-11-30 10:10</span></p></div>"
        '<div class="work_article1">'
        "<p><strong>贵金属</strong></p><p>预计贵金属期价维持偏强上行态势，关注美联储利率决议。</p>"
        "<p><strong>豆油</strong></p><p>预计连豆油期价短期震荡运行，关注生物柴油政策。</p>"
        "<p><strong>淀粉</strong></p><p>预计淀粉期价短期承压走弱，关注下游开机变化。</p>"
        "</div>"
    ).encode()
    parsed = futures_institutional_sources._rd_sections(
        art,
        now.date(),
        "瑞达期货晨会纪要观点20261130",
        "https://www.rdqh.com/content/show/61/206552",
        now,
        headings=futures_institutional_sources.EXTENDED_HEADINGS,
    )
    by_sym = {r["symbol"]: r for r in parsed}
    assert {"AU", "AG", "Y", "CS"} <= set(by_sym)

    # Verify 30-day multi-edition history trail in futures_institutional_views
    ed1 = dict(
        symbol="CU",
        institution="瑞达期货",
        title="瑞达期货晨会纪要观点20261112",
        url="https://www.rdqh.com/content/show/61/206510",
        published_on="2026-11-12",
        available_at="2026-11-12T10:00:00+08:00",
        locator="晨会纪要 · 沪铜",
        excerpt="预计沪铜期价短期承压下跌，关注LME库存变化。",
    )
    ed2 = dict(
        symbol="CU",
        institution="瑞达期货",
        title="瑞达期货晨会纪要观点20261128",
        url="https://www.rdqh.com/content/show/61/206550",
        published_on="2026-11-28",
        available_at="2026-11-28T10:00:00+08:00",
        locator="晨会纪要 · 沪铜",
        excerpt="预计沪铜期价有望偏强回升，关注电网排产进度。",
    )

    async def collect(pub, _as_of):
        return [ed1, ed2] if pub == "ruida" else []

    monkeypatch.setattr(futures_institutional_sources, "collect", collect)
    monkeypatch.setattr(futures_institutional_refresh, "_now", lambda: now)
    await futures_institutional_refresh.refresh_due(Manager())

    cu_views = futures_institutional_views.views("CU", now)
    assert cu_views["window_days"] == 30
    assert len(cu_views["items"]) == 1
    assert cu_views["items"][0]["published_on"] == "2026-11-28"
    assert cu_views["items"][0]["stance"] == "bullish"
    assert len(cu_views["history_items"]) == 1
    assert cu_views["history_items"][0]["published_on"] == "2026-11-12"
    assert cu_views["history_items"][0]["stance"] == "bearish"


def test_event_radar_tape_includes_24h_global_benchmarks(monkeypatch):
    event_radar._tape_cache.clear()

    def sync_respond(req: httpx.Request) -> httpx.Response:
        if "qt.gtimg.cn" in str(req.url):
            return httpx.Response(200, content=SAMPLE_FX.encode("gbk"))
        return httpx.Response(200, content=SAMPLE_HF_QUOTES.encode("gbk"))

    monkeypatch.setattr(
        event_radar.public_network,
        "sync_client",
        lambda **_: httpx.Client(transport=httpx.MockTransport(sync_respond)),
    )
    tape = event_radar.build_contextual_tape([], watch_set=set(), username="testuser")
    cl_item = next((x for x in tape if x["symbol"] == "hf_CL"), None)
    assert cl_item is not None
    assert cl_item["name"] == "WTI油"
    assert cl_item["jump_kind"] == "global_futures"
    assert cl_item["jump_code"] == "CL"
