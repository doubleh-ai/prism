"""Tests for 4-layer deep industrial chain intelligence (F10 profile, 60d lead-lag, 2nd-order mining)."""

from __future__ import annotations

import json
import time

import pytest


def test_f10_profile_parsing_and_60d_lead_lag_correlation(monkeypatch):
    from server import industry_deep, public_network
    from server.database import get_db

    industry_deep.init_industry_deep_db()
    with get_db() as db:
        db.execute(
            "INSERT INTO stock_f10_profile_cache VALUES (?, ?, ?)",
            ["000977", json.dumps({"fetched_v": 3, "report_date": "2025-12-31"}), time.time()],
        )

    fake_biz = {
        "zygcfx": [
            {
                "REPORT_DATE": "2026-06-30 00:00:00",
                "MAINOP_TYPE": "2",
                "ITEM_NAME": "服务器及部件",
                "MBI_RATIO": 0.925,
                "GROSS_RPOFIT_RATIO": 0.0873,
            },
            {
                "REPORT_DATE": "2025-12-31 00:00:00",
                "MAINOP_TYPE": "2",
                "ITEM_NAME": "服务器及部件",
                "MBI_RATIO": 0.939,
                "GROSS_RPOFIT_RATIO": 0.0452,
            },
            {
                "REPORT_DATE": "2026-06-30 00:00:00",
                "MAINOP_TYPE": "3",
                "ITEM_NAME": "海外地区",
                "MBI_RATIO": 0.284,
            },
        ],
        "jyps": [{"BUSINESS_REVIEW": "报告期内AI服务器需求持续高增，液冷整机批量交付北美及国内互联网客户。"}],
    }
    fake_surv = {"jbzl": [{"EM2016": " 信息技术 - 计算机硬件 - - 计算机硬件 - PC、服务器及硬件 "}]}
    fake_conc = {
        "ssbk": [
            {"BOARD_NAME": "深股通"},
            {"BOARD_NAME": "液冷概念"},
            {"BOARD_NAME": "算力概念"},
        ],
        "hxtc": [{"KEY_CLASSIF": "核心竞争力", "MAINPOINT_CONTENT": "全球前三服务器整机JDM龙头"}],
    }

    class _FakeResp:
        def __init__(self, payload):
            self.status_code = 200
            self._payload = payload

        def json(self):
            return self._payload

    class _FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url: str):
            if "BusinessAnalysis" in url:
                return _FakeResp(fake_biz)
            if "CompanySurvey" in url:
                return _FakeResp(fake_surv)
            if "CoreConception" in url:
                return _FakeResp(fake_conc)
            return _FakeResp({})

    monkeypatch.setattr(public_network, "sync_client", lambda **kw: _FakeClient())
    prof = industry_deep.fetch_f10_business_profile("000977")
    assert prof["fetched"] is True
    assert prof["fetched_v"] == 4
    assert prof["report_date"] == "2026-06-30"
    assert prof["em_industry"] == "信息技术-计算机硬件-PC、服务器及硬件"
    assert prof["products"][0]["name"] == "服务器及部件"
    assert prof["products"][0]["revenue_pct"] == 92.5
    assert prof["products"][0]["gross_margin_pct"] == 8.7
    assert prof["products"][0]["margin_delta_pct"] == 4.2
    assert prof["overseas_pct"] == 28.4
    assert "液冷概念" in prof["chain_themes"]
    assert "深股通" not in prof["chain_themes"]
    assert "整机集成" in prof["smile_verdict"]

    # Deterministic 60d lead-lag test: 002463 leads 000977 by T-1; 601138 moves synchronously
    days = [f"2026-09-{i:02d}" for i in range(1, 31)]
    lead_series = {days[i]: (2.0 if i % 3 == 0 else -1.1) for i in range(len(days))}
    self_series = {days[0]: 0.2}
    for i in range(1, len(days)):
        self_series[days[i]] = lead_series[days[i - 1]] * 0.95
    sync_series = {d: v * 0.9 for d, v in self_series.items()}

    series_lookup = {"000977": self_series, "002463": lead_series, "601138": sync_series}
    monkeypatch.setattr(
        industry_deep, "_fetch_equity_daily_returns_60d", lambda tk: series_lookup.get(tk, {})
    )
    corr = industry_deep.compute_60d_chain_correlations("000977", ["002463", "601138"])
    assert corr["by_ticker"]["002463"]["leads_self"] is True
    assert corr["by_ticker"]["601138"]["corr_60d"] >= 0.95


def test_f10_cached_industry_deduplicates_only_adjacent_levels():
    from server import industry_deep
    from server.database import get_db

    cached = {"fetched_v": 4, "em_industry": " 电子设备 - 消费电子设备 -- 消费电子设备 - 电子设备 "}
    industry_deep.init_industry_deep_db()
    with get_db() as db:
        db.execute(
            "INSERT INTO stock_f10_profile_cache VALUES (?, ?, ?)",
            ["000977", json.dumps(cached, ensure_ascii=False), time.time()],
        )
    profile = industry_deep.fetch_f10_business_profile("000977")
    assert profile["em_industry"] == "电子设备-消费电子设备-电子设备"


@pytest.mark.asyncio
async def test_stock_radar_and_deep_mine_endpoints(client, auth_cookies, monkeypatch):
    from server import industry_deep, private_agent

    monkeypatch.setattr(
        private_agent,
        "fetch_fast_quotes",
        lambda codes: {
            c: {
                "name": {"000977": "浪潮信息", "600183": "生益科技", "002837": "英维克"}.get(c, c),
                "price": 46.8,
                "change_pct": 3.25,
            }
            for c in codes
        },
    )
    monkeypatch.setattr(
        industry_deep,
        "fetch_f10_business_profile",
        lambda code: {
            "fetched": True,
            "report_date": "2026-06-30",
            "em_industry": "信息技术-计算机硬件-PC、服务器及硬件",
            "products": [
                {
                    "name": "服务器及部件",
                    "revenue_pct": 92.5,
                    "gross_margin_pct": 8.7,
                    "margin_delta_pct": 4.2,
                }
            ],
            "avg_gross_margin_pct": 8.7,
            "overseas_pct": 28.4,
            "smile_verdict": "整机集成/高周转端（综合毛利 8.7% · 较上期 +4.2pct）",
            "smile_tone": "favorable",
            "chain_themes": ["液冷概念", "算力概念"],
            "mda_excerpt": "液冷AI服务器放量",
            "competitiveness_excerpt": "JDM模式绑定头部云厂商",
        },
    )
    monkeypatch.setattr(
        industry_deep,
        "compute_60d_chain_correlations",
        lambda code, peers: {
            "by_ticker": {
                tk: {"corr_60d": 0.68, "lead_r": 0.31, "leads_self": idx == 0} for idx, tk in enumerate(peers)
            },
            "best_sync_ticker": peers[0] if peers else "",
            "best_sync_r": 0.68,
            "best_lead_ticker": peers[0] if peers else "",
            "best_lead_r": 0.31,
        },
    )
    monkeypatch.setattr(
        industry_deep,
        "_call_native_llm_sync",
        lambda prompt, *, owner: (
            json.dumps(
                {
                    "bottleneck_verdict": "上游GPU/HBM与高速覆铜板拿走链上最高毛利，本股靠JDM规模周转与液冷整机升级获取利润弹性。",
                    "hidden_links": [
                        {
                            "direction": "二阶上游",
                            "node_name": "高速高频覆铜板·生益科技",
                            "ticker": "600183",
                            "futures_symbol": "CU",
                            "logic": "AI服务器UBB主板升级M7/M8级覆铜板，铜箔与特种树脂决定板材成本",
                        },
                        {
                            "direction": "关键耗材",
                            "node_name": "冷板液冷快接头·英维克",
                            "ticker": "002837",
                            "futures_symbol": "",
                            "logic": "单机柜功耗破百千瓦倒逼冷板与CDU液冷标配化",
                        },
                    ],
                    "key_counterparties": [
                        {
                            "role": "下游客户",
                            "entity": "国内头部互联网云大厂",
                            "source_tag": "产业公开线索",
                            "note": "前五大客户集中度高，直接受益大厂AI资本开支上修",
                        }
                    ],
                    "leading_indicators": [
                        "台湾信骅BMC管理芯片月度营收同比增速",
                        "国内互联网巨头季度资本开支(CapEx)指引",
                    ],
                },
                ensure_ascii=False,
            ),
            "deepseek-v4-flash",
        ),
    )

    r1 = await client.get("/api/industry/stock-radar/000977", cookies=auth_cookies)
    assert r1.status_code == 200
    body = r1.json()
    assert body["category"] == "AI算力与服务器"
    assert body["f10_profile"]["products"][0]["revenue_pct"] == 92.5
    assert body["stages"]["upstream"][0]["corr_60d"] == 0.68

    csrf = auth_cookies.get("csrf_token", "")
    r2 = await client.post(
        "/api/industry/stock-radar/000977/deep-mine",
        cookies=auth_cookies,
        headers={"X-CSRF-Token": csrf},
    )
    assert r2.status_code == 200
    deep = r2.json()["deep_chain"]
    assert "JDM" in deep["bottleneck_verdict"]
    assert deep["hidden_links"][0]["ticker"] == "600183"
    assert deep["hidden_links"][0]["ticker_name"] == "生益科技"
    assert deep["hidden_links"][0]["change_pct"] == 3.25
    assert len(deep["leading_indicators"]) == 2

    # Also verify tuple unpacking from call_gemini_grounded when Gemini Search Grounding is active
    from server import config, event_radar

    monkeypatch.setattr(config, "GEMINI_API_KEY", "AIzaSyFakeTestKeyForDeepChain1234567890")
    monkeypatch.setattr(event_radar, "_reserve_daily_gemini_call", lambda owner, lim: True)
    monkeypatch.setattr(
        event_radar,
        "call_gemini_grounded",
        lambda **kw: (
            True,
            "<think>reasoning {brace}</think>\n```json\n"
            + json.dumps(
                {
                    "bottleneck_verdict": "Grounded: 台积电CoWoS与HBM4产能决定AI服务器交付上限。",
                    "hidden_links": [
                        {
                            "direction": "二阶上游",
                            "node_name": "特种电子树脂·圣泉集团",
                            "ticker": "605589",
                            "futures_symbol": "",
                            "logic": "M8覆铜板PPO树脂紧缺",
                        }
                    ],
                    "key_counterparties": [],
                    "leading_indicators": ["北美四大云厂季度CapEx"],
                },
                ensure_ascii=False,
            )
            + "\n```",
            [{"title": "证券时报", "url": "https://stcn.com/article/1"}],
        ),
    )
    r3 = await client.post(
        "/api/industry/stock-radar/000977/deep-mine?force=true",
        cookies=auth_cookies,
        headers={"X-CSRF-Token": csrf},
    )
    assert r3.status_code == 200
    gdeep = r3.json()["deep_chain"]
    assert gdeep["grounded"] is True
    assert "CoWoS" in gdeep["bottleneck_verdict"]
    assert gdeep["sources"][0]["title"] == "证券时报"
