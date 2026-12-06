"""Tests for the platform guide, ephemeral vision, and bug screenshot attachments."""

from __future__ import annotations

import asyncio
import base64
import json
from types import SimpleNamespace

from server import config, feedback, platform_guide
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


def test_platform_guide_lookup_covers_market_and_all_topics():
    result = platform_guide.lookup_platform_guide(query="如何查看防雷日历")
    assert result["matched_topics"][0] == "market_kline"
    serialized = json.dumps(result, ensure_ascii=False)
    assert "防雷日历" in serialized and len(serialized.encode("utf-8")) < 8000

    res_all = platform_guide.lookup_platform_guide(topic="all")
    assert res_all["mode"] == "catalog_summary"
    assert [chapter["topic"] for chapter in res_all["chapters"]] == list(platform_guide.TOPIC_IDS)
    assert "copilot_actions" in [chapter["topic"] for chapter in res_all["chapters"]]


async def test_native_agent_platform_guide(test_user, monkeypatch):
    from server import capabilities as cap

    runtime.init_runtime_db()
    user = test_user["username"]
    conv_id = "conv-platform-guide"
    run_id = "run-platform-guide"
    with get_db() as db:
        db.execute("INSERT INTO conversations(id, username) VALUES(?, ?)", [conv_id, user])

    mgr = Manager()
    try:
        agent_lease = mgr.admit("agent", persist_required=False)
        ctx = {"username": user, "conv_id": conv_id, "run_id": run_id}
        monkeypatch.setattr(cap, "_run_parent", lambda c: agent_lease if c == ctx else None)
        tracker = EvidenceTracker(run_id)
        tools = T.NativeTools(ctx, agent_lease, tracker)

        guide_spec = next(item for item in tools.definitions() if item["name"] == "platform_guide")
        enum = guide_spec["input_schema"]["properties"]["topic"]["enum"]
        assert enum == ["all", *platform_guide.TOPIC_IDS]

        guide_out = await tools.execute("platform_guide", {"query": "指标实验室在哪里"}, "call-guide-1")
        assert guide_out["ok"] is True
        assert "screener_indicators" in guide_out["data"]["matched_topics"]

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
