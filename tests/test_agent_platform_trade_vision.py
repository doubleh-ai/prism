"""Tests for platform_guide, Agent trade/shadow tools, ephemeral vision, and bug screenshot attachments."""

from __future__ import annotations

import asyncio
import base64
import json
from types import SimpleNamespace

from server import ashare_trade, billing_ops, config, feedback, platform_guide
from server.agent import api as agent_api
from server.agent import runtime, vision
from server.agent import tools as T
from server.database import create_session, get_db
from server.research_context import EvidenceTracker
from server.work_lifecycle import Manager

# Minimal valid 1x1 PNG (>16 bytes)
SYNTHETIC_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
SYNTHETIC_DATA_URL = f"data:image/png;base64,{SYNTHETIC_PNG_B64}"


def test_platform_guide_lookup_covers_t1_and_all_topics():
    res_t1 = platform_guide.lookup_platform_guide(query="怎么用这个t+1和同花顺条件单")
    assert "trade_suite" in res_t1["matched_topics"]
    serialized = json.dumps(res_t1, ensure_ascii=False)
    assert "T+1" in serialized and "同花顺" in serialized and len(serialized.encode("utf-8")) < 8000

    res_all = platform_guide.lookup_platform_guide(topic="all")
    assert res_all["mode"] == "catalog_summary"
    assert len(res_all["chapters"]) == len(platform_guide.TOPIC_IDS)


async def test_native_agent_platform_guide_and_trade_shadow_tools(test_user, monkeypatch):
    from server import capabilities as cap

    runtime.init_runtime_db()
    ashare_trade.init_ashare_trade_db()
    billing_ops.init_billing_ops_db()

    user = test_user["username"]
    conv_id = "conv-trade-agent"
    run_id = "run-trade-agent"
    with get_db() as db:
        db.execute("INSERT INTO conversations(id, username) VALUES(?, ?)", [conv_id, user])

    async def fake_live_quote(ticker: str):
        clean = ashare_trade._clean_code6(ticker)
        return {
            "ticker": clean,
            "name": "浪潮信息" if clean == "000977" else "海光信息",
            "price": 46.80 if clean == "000977" else 112.50,
            "prev_close": 45.90 if clean == "000977" else 110.00,
            "change_pct": 1.96,
        }

    monkeypatch.setattr(ashare_trade, "_resolve_live_quote", fake_live_quote)
    monkeypatch.setattr(
        "server.private_agent.fetch_fast_quotes",
        lambda codes: {c: {"name": "浪潮信息", "price": 47.50, "change_pct": 1.5} for c in codes},
    )

    mgr = Manager()
    try:
        agent_lease = mgr.admit("agent", persist_required=False)
        ctx = {"username": user, "conv_id": conv_id, "run_id": run_id}
        monkeypatch.setattr(cap, "_run_parent", lambda c: agent_lease if c == ctx else None)
        tracker = EvidenceTracker(run_id)
        tools = T.NativeTools(ctx, agent_lease, tracker)

        # 1. platform_guide works for every user
        guide_out = await tools.execute("platform_guide", {"query": "怎么用这个t+1"}, "call-guide-1")
        assert guide_out["ok"] is True
        assert "trade_suite" in guide_out["data"]["matched_topics"]

        # 2. Without sub-feature permission, trade tools return a clean permission hint
        monkeypatch.setattr(billing_ops, "has_user_feature", lambda u, k: False)
        denied_ticket = await tools.execute("trade_sizing_ticket", {"ticker": "000977"}, "call-denied-1")
        assert denied_ticket["ok"] is True and denied_ticket["data"]["permission_required"] is True

        # 3. With permissions granted, sizing ticket + shadow buy + shadow read work end-to-end
        monkeypatch.setattr(billing_ops, "has_user_feature", lambda u, k: True)
        ticket_out = await tools.execute(
            "trade_sizing_ticket",
            {"ticker": "688041", "entry_mode": "breakout", "broker": "ths"},
            "call-ticket-688",
        )
        assert ticket_out["ok"] is True
        assert ticket_out["data"]["board"]["board"] == "star"
        assert ticket_out["data"]["recommended_shares"] >= 200
        assert ticket_out["call"]["target"]["view"] == "trade"

        order_out = await tools.execute(
            "shadow_paper_order",
            {"ticker": "000977", "side": "buy", "quantity": 200, "strategy_tag": "严选启动"},
            "call-shadow-buy",
        )
        assert order_out["ok"] is True
        assert order_out["data"]["receipt"]["quantity"] == 200
        assert "T+1" in order_out["data"]["t1_notice"]

        read_out = await tools.execute("shadow_portfolio_read", {}, "call-shadow-read")
        assert read_out["ok"] is True
        positions = read_out["data"]["shadow_paper"]["positions"]
        assert len(positions) == 1
        assert positions[0]["ticker"] == "000977"
        assert positions[0]["t1_frozen_qty"] == 200 and positions[0]["avail_qty"] == 0

        agent_lease.release()
    finally:
        mgr._pool.shutdown(wait=True, cancel_futures=False)


async def test_ephemeral_agent_vision_discards_raw_image_bytes(test_user, monkeypatch):
    runtime.init_runtime_db()
    mgr = Manager()
    user = test_user["username"]
    with get_db() as db:
        db.execute("INSERT INTO conversations(id, username) VALUES('vision-conv', ?)", [user])

    monkeypatch.setattr(agent_api, "require_auth", lambda request: user)
    monkeypatch.setattr(agent_api, "require_account_context", lambda request, u: None)
    monkeypatch.setattr(
        config,
        "MODELS",
        {
            "mock": {
                "api_key": "synthetic-only",
                "model": "mock",
                "base_url": "https://api.deepseek.com/anthropic",
            }
        },
    )
    monkeypatch.setattr(config, "DEFAULT_MODEL", "mock")
    monkeypatch.setattr(
        vision,
        "extract_ephemeral_image_digest",
        lambda data_url, q="": "图片类型：K线走势图；标的：000977 浪潮信息，放量站上5日均量线。",
    )

    seen_prompts: list[str] = []

    async def fake_model_stream(*args, **kwargs):
        msgs = kwargs.get("messages") or (args[0] if args else [])
        seen_prompts.append(json.dumps(msgs, ensure_ascii=False))
        yield {"type": "text_delta", "text": "已结合附图摘要完成分析。"}
        yield {
            "type": "done",
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": "已结合附图摘要完成分析。"}],
        }

    monkeypatch.setattr(runtime, "model_stream", fake_model_stream)

    class FakeReq:
        def __init__(self, payload):
            self._payload = payload
            self.headers = {}
            self.scope = {"app": SimpleNamespace(state=SimpleNamespace(work_manager=mgr))}

        async def json(self):
            return dict(self._payload)

    try:
        resp = await agent_api.chat_stream(
            FakeReq(
                {
                    "question": "帮我看下这张K线形态",
                    "conv_id": "vision-conv",
                    "request_id": "vis-req-1",
                    "image_data_url": SYNTHETIC_DATA_URL,
                }
            )
        )
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk)
        assert any("已结合附图摘要完成分析" in c for c in chunks)
        assert seen_prompts and "放量站上5日均量线" in seen_prompts[0]
        assert SYNTHETIC_PNG_B64 not in seen_prompts[0]

        with get_db() as db:
            run_q = db.execute(
                "SELECT question FROM native_agent_runs WHERE conv_id='vision-conv'"
            ).fetchone()[0]
            msg_rows = db.execute("SELECT content FROM messages WHERE conv_id='vision-conv'").fetchall()
        assert "【本轮附图瞬时识别摘要" in run_q
        assert SYNTHETIC_PNG_B64 not in run_q
        for r in msg_rows:
            assert SYNTHETIC_PNG_B64 not in str(r[0])
    finally:
        for _ in range(100):
            if not sum(mgr.observe()["leases"].values()):
                break
            await asyncio.sleep(0.01)
        mgr._pool.shutdown(wait=True, cancel_futures=False)


async def test_dedicated_feedback_screenshot_attachment_isolation_and_ops_read(
    client, temp_data_dir, ops_headers, monkeypatch
):
    from server import auth

    feedback.init_feedback_db()
    monkeypatch.setattr(auth, "ADMIN_USERS", {"ops_admin"})
    with get_db() as db:
        for u in ("alice", "bob", "ops_admin"):
            db.execute("INSERT INTO users(username, password_hash) VALUES(?, ?)", [u, "synthetic"])
    alice_cookies = {"token": create_session("alice")}
    bob_cookies = {"token": create_session("bob")}
    admin_hdrs = {**ops_headers, "X-Prism-Ops-Principal": "ops_admin"}

    created = await client.post(
        "/api/feedback",
        cookies=alice_cookies,
        json={
            "category": "bug",
            "title": "运维顶栏看门狗高度不一致",
            "description": "顶栏胶囊高度与右侧刷新按钮不一致",
            "page": "/prism",
            "feature": "market",
        },
    )
    assert created.status_code == 200
    fid = created.json()["feedback"]["id"]

    # Cross-user attachment upload is rejected with 404
    cross = await client.post(
        f"/api/feedback/{fid}/attachment",
        cookies=bob_cookies,
        json={"image_data_url": SYNTHETIC_DATA_URL, "viewport": "1440x900"},
    )
    assert cross.status_code == 404

    # Owner attachment upload succeeds
    up = await client.post(
        f"/api/feedback/{fid}/attachment",
        cookies=alice_cookies,
        json={
            "image_data_url": SYNTHETIC_DATA_URL,
            "viewport": "1440×900",
            "diagnostics_summary": "js_error|window|test",
        },
    )
    assert up.status_code == 200 and up.json()["ok"] is True

    # Ops admin can list attachment index and inspect full screenshot
    idx = await client.get("/api/admin/feedback-attachments", headers=admin_hdrs)
    assert idx.status_code == 200
    assert any(it["feedback_id"] == fid for it in idx.json()["items"])

    det = await client.get(f"/api/admin/feedback/{fid}/attachment", headers=admin_hdrs)
    assert det.status_code == 200
    body = det.json()
    assert body["has_attachment"] is True
    assert body["image_data_url"] == SYNTHETIC_DATA_URL
    assert body["viewport"] == "1440×900"
    assert base64.b64decode(SYNTHETIC_PNG_B64)
