"""Tests for DOU-53 & DOU-55 team_advisory entitlement and HMAC team engine bridge."""

from __future__ import annotations

import hashlib
import hmac
import json

import httpx
import pytest

from server import config, team_engine
from server.agent import store
from server.auth import create_session, hash_password
from server.billing_ops import get_user_quota_config, resolve_user_team_entitlement
from server.database import create_user

TEAM_SECRET = "local-federated-bridge-secret-0123456789abcdef"


def _parse_sse_frames(text: str) -> list[dict]:
    frames: list[dict] = []
    for block in text.strip().split("\n\n"):
        if not block.strip():
            continue
        for line in block.splitlines():
            if line.startswith("data:"):
                raw = line[5:].lstrip()
                if raw == "[DONE]":
                    continue
                frames.append(json.loads(raw))
    return frames


@pytest.mark.asyncio
async def test_team_advisory_entitlement_and_tier_admin_flows(client, ops_headers, monkeypatch):
    monkeypatch.setattr(config, "TEAM_ENGINE_URL", "http://127.0.0.1:8090")
    monkeypatch.setattr(config, "TEAM_ENGINE_SECRET", TEAM_SECRET)

    create_user("vip_client_1", hash_password("StrongPass!123"))
    vip_cookies = {"token": create_session("vip_client_1")}

    create_user("std_client_1", hash_password("StrongPass!123"))
    std_cookies = {"token": create_session("std_client_1")}

    # Default non-admin user has team_advisory disabled
    me_before = (await client.get("/api/me", cookies=vip_cookies)).json()
    assert me_before["features"]["team_advisory"] is False
    assert me_before["team_entitlement"]["enabled"] is False
    assert me_before["team_entitlement"]["tier"] == "standard"

    # Admin grants team_advisory + vip tier + budget caps
    res = await client.put(
        "/api/admin/users/vip_client_1/quota",
        headers=ops_headers,
        json={
            "unlimited_quota": False,
            "daily_calls_limit": 25,
            "monthly_budget_usd": 15.0,
            "preferred_model": "",
            "feature_flags": {"team_advisory": True},
            "team_tier": "vip",
        },
    )
    assert res.status_code == 200
    assert res.json()["quota"]["team_tier"] == "vip"

    me_after = (await client.get("/api/me", cookies=vip_cookies)).json()
    assert me_after["features"]["team_advisory"] is True
    assert me_after["team_entitlement"] == {
        "enabled": True,
        "authorized": True,
        "tier": "studio_vip",
        "configured_tier": "vip",
        "engine_configured": True,
    }

    # Non-admin user cannot escalate to studio_owner even if team_tier='owner' is saved
    await client.put(
        "/api/admin/users/vip_client_1/quota",
        headers=ops_headers,
        json={
            "unlimited_quota": False,
            "daily_calls_limit": 25,
            "monthly_budget_usd": 15.0,
            "feature_flags": {"team_advisory": True},
            "team_tier": "owner",
        },
    )
    assert resolve_user_team_entitlement("vip_client_1")["tier"] == "studio_vip"

    # Standard user stays isolated from VIP
    me_std = (await client.get("/api/me", cookies=std_cookies)).json()
    assert me_std["team_entitlement"]["enabled"] is False

    # Batch endpoint updates multiple users cleanly
    batch = await client.put(
        "/api/admin/users-batch/quota",
        headers=ops_headers,
        json={
            "usernames": ["vip_client_1", "std_client_1"],
            "quota_mode": "keep",
            "preferred_model_mode": "keep",
            "feature_modes": {"team_advisory": "enable"},
            "team_tier_mode": "set",
            "team_tier": "vip",
        },
    )
    assert batch.status_code == 200
    assert get_user_quota_config("std_client_1")["team_tier"] == "vip"
    assert get_user_quota_config("std_client_1")["features"]["team_advisory"] is True


@pytest.mark.asyncio
async def test_team_engine_routes_entitled_vip_with_hmac_and_keeps_standard_native(
    client, ops_headers, monkeypatch
):
    monkeypatch.setattr(config, "TEAM_ENGINE_URL", "http://127.0.0.1:8090")
    monkeypatch.setattr(config, "TEAM_ENGINE_SECRET", TEAM_SECRET)

    create_user("vip_stream_u", hash_password("StrongPass!123"))
    vip_cookies = {"token": create_session("vip_stream_u")}
    await client.put(
        "/api/admin/users/vip_stream_u/quota",
        headers=ops_headers,
        json={
            "unlimited_quota": False,
            "daily_calls_limit": 12,
            "monthly_budget_usd": 5.0,
            "feature_flags": {"team_advisory": True},
            "team_tier": "vip",
        },
    )

    create_user("std_stream_u", hash_password("StrongPass!123"))
    std_cookies = {"token": create_session("std_stream_u")}

    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/bridge/routing-digest":
            return httpx.Response(200, json={"ok": True, "seat_count": 15, "seats": []})
        body = request.content
        ts = request.headers["X-Team-Timestamp"]
        body_hash = request.headers["X-Team-Body-Sha256"]
        sig = request.headers["X-Team-Signature"]
        assert body_hash == hashlib.sha256(body).hexdigest()
        canonical = f"{ts}.POST.{request.url.path}.{body_hash}".encode()
        expected = hmac.new(TEAM_SECRET.encode(), canonical, hashlib.sha256).hexdigest()
        assert hmac.compare_digest(sig, expected)
        payload = json.loads(body.decode("utf-8"))
        captured.append(payload)

        sse = (
            "\n\n".join(
                [
                    'data: {"event":"status","triage_level":"L2_ROUNDTABLE","activity_cn":"投委会多席协同分析中…"}',
                    'data: {"event":"seat_message","triage_level":"L2_ROUNDTABLE","seat":{"seat_id":"commodities","speaker_name_cn":"大宗与跨市策略官·司南","animal_id":"bengal","content_cn":"沪铜 CU 近远月结构稳健，现货升水支撑。","citations":[]}}',
                    'data: {"event":"done","content":"【大宗与跨市策略官·司南】沪铜 CU 近远月结构稳健，现货升水支撑。","triage_level":"L2_ROUNDTABLE","team_seats":[{"seat_id":"commodities","speaker_name_cn":"大宗与跨市策略官·司南","animal_id":"bengal","content_cn":"沪铜 CU 近远月结构稳健，现货升水支撑。","citations":[]}],"team_summary":{"conclusion":"沪铜 CU 近远月结构稳健","seat_count":1,"triage_level":"L2_ROUNDTABLE","advisory_only":true},"workbench_actions":[{"action":"focus_futures","label":"查看 CU 期限结构","params":{"symbol":"CU"}}]}',
                ]
            )
            + "\n\n"
        )
        return httpx.Response(200, text=sse, headers={"Content-Type": "text/event-stream"})

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(team_engine, "_CUSTOM_TRANSPORT", transport)

    # 1. Fetch routing digest succeeds cleanly
    digest = await team_engine.fetch_team_routing_digest()
    assert digest is not None and digest["seat_count"] == 15

    # 2. Entitled VIP user streams via team-advisory without needing local LLM keys
    conv_res = await client.post(
        "/api/convs",
        cookies=vip_cookies,
        headers={"X-Requested-With": "XMLHttpRequest"},
        json={},
    )
    assert conv_res.status_code in {200, 201}
    conv = conv_res.json()
    stream_res = await client.post(
        "/api/agent/chat/stream",
        cookies=vip_cookies,
        headers={"X-Requested-With": "XMLHttpRequest"},
        json={
            "question": "@投委会 会诊一下沪铜 CU 的期限结构与基差",
            "conv_id": conv["id"],
            "page_context": {"page": "futures", "futures_symbol": "CU"},
        },
    )
    assert stream_res.status_code == 200
    frames = _parse_sse_frames(stream_res.text)
    assert len(captured) == 1
    assert captured[0]["client_id"] == "vip_stream_u"
    assert captured[0]["access_tier"] == "studio_vip"
    assert captured[0]["daily_calls_limit"] == 12
    assert any(
        f.get("agent", {}).get("engine") == "team-advisory"
        and len(f.get("team_seats") or []) == 1
        and len(f.get("workbench_actions") or []) == 1
        for f in frames
    )
    saved_conv = (await client.get(f"/api/convs/{conv['id']}", cookies=vip_cookies)).json()
    assert any(
        "沪铜 CU" in (m.get("content") or "") for m in saved_conv["messages"] if m["role"] == "assistant"
    )

    assert captured[0]["conv_id"] == conv["id"]
    assert captured[0]["request_id"] and not captured[0]["history"]
    follow = {"question": "那远月呢", "conv_id": conv["id"], "request_id": "follow-1", "team_mode": "auto"}
    endpoint = "/api/agent/chat/stream"
    assert (await client.post(endpoint, cookies=vip_cookies, json=follow)).status_code == 200
    assert captured[1]["request_id"] != captured[0]["request_id"]
    assert [x["sender_kind"] for x in captured[1]["history"]] == ["user", "assistant"]
    assert all("沪铜 CU" in x["content_cn"] for x in captured[1]["history"])
    assert (await client.post(endpoint, cookies=vip_cookies, json=follow)).status_code == 200
    assert len(captured) == 2
    changed = dict(follow, team_mode="roundtable")
    assert (await client.post(endpoint, cookies=vip_cookies, json=changed)).status_code == 409
    other = (await client.post("/api/convs", cookies=vip_cookies, json={})).json()
    await client.post(endpoint, cookies=vip_cookies, json=dict(follow, conv_id=other["id"]))
    assert not captured[2]["history"]
    for bad in (dict(follow, question="x" * 2001), dict(follow, team_mode="surprise")):
        assert (await client.post(endpoint, cookies=vip_cookies, json=bad)).status_code == 422
    assert len(captured) == 3

    vision_calls = []

    def read_image(data, question):
        vision_calls.append(question)
        return "公开图表摘要"

    monkeypatch.setattr("server.agent.vision.extract_ephemeral_image_digest", read_image)
    image_turn = dict(follow, request_id="same-image", image_data_url="data:image/png;base64,AAAA")
    for _ in range(2):
        assert (await client.post(endpoint, cookies=vip_cookies, json=image_turn)).status_code == 200
    rerouted = dict(image_turn, team_mode="roundtable")
    assert (await client.post(endpoint, cookies=vip_cookies, json=rerouted)).status_code == 409
    assert len(captured) == 4 and vision_calls == [follow["question"]]

    # 3. Standard user is NOT routed to team_engine even with TEAM_ENGINE_URL configured
    std_conv_res = await client.post(
        "/api/convs",
        cookies=std_cookies,
        headers={"X-Requested-With": "XMLHttpRequest"},
        json={},
    )
    assert std_conv_res.status_code in {200, 201}
    std_conv = std_conv_res.json()
    captured.clear()
    std_res = await client.post(
        "/api/agent/chat/stream",
        cookies=std_cookies,
        headers={"X-Requested-With": "XMLHttpRequest"},
        json={
            "question": "帮我看看行情",
            "conv_id": std_conv["id"],
        },
    )
    assert captured == []
    # Without a local model key configured, standard user hits native route resolution (503/422), never bridged
    assert std_res.status_code in {422, 503} or all(
        f.get("agent", {}).get("engine") == "prism-native" for f in _parse_sse_frames(std_res.text)
    )
    _ = store
