"""Native Agent delivery and explicit report archival on the isolated API."""

import asyncio
import hashlib
import json

import pytest
from httpx import ASGITransport, AsyncClient
from test_native_agent_evidence_review import response as review_response
from test_native_agent_runtime_review import done

from server.agent import runtime
from server.agent import tools as agent_tools
from server.auth import create_session
from server.database import get_db
from server.research import model_review

ARCHIVE = "/api/reports/archive-message"
LIBRARY = "/api/reports/library"
SOURCE_URL = "https://www.sse.com.cn/synthetic-archive"
SOURCE_EXCERPT = "合成资料披露了供应链的验证顺序与关键环节。"
LONG_ANSWER = (
    SOURCE_EXCERPT
    + "\n\n"
    + (
        "研究先核对公开披露的验证顺序，再对照供给条件与需求节奏。"
        "跟踪各环节的进展及潜在阻碍，分别记录来源、口径和后续核验条件。\n\n"
    )
    * 12
)


async def _chat(client, question, *, mode="deep"):
    conv = await client.post("/api/convs", json={})
    assert conv.status_code == 200, conv.text
    conv_id = conv.json()["id"]
    stream = await asyncio.wait_for(
        client.post(
            "/api/chat/stream",
            json={"conv_id": conv_id, "question": question, "page_context": {"response_mode": mode}},
        ),
        timeout=8,
    )
    assert stream.status_code == 200, stream.text
    frames = [
        json.loads(line[6:])
        for line in stream.text.splitlines()
        if line.startswith("data: ") and line != "data: [DONE]"
    ]
    assert frames[-1]["agent"]["event"] == "run_finished"
    finalized = next(frame for frame in frames if frame["agent"]["event"] == "research_finalized")
    return conv_id, finalized, frames[-1]["agent"]["status"]


async def _assistant(client, conv_id):
    conversation = await client.get(f"/api/convs/{conv_id}")
    assert conversation.status_code == 200, conversation.text
    return json.loads(next(m["content"] for m in conversation.json()["messages"] if m["role"] == "assistant"))


@pytest.mark.parametrize(
    "question,answer,mode,interrupted,run_status,report_status",
    [
        ("如何维护一份研究笔记？", "先记录出处，再补充自己的判断。", "deep", False, "completed", "partial"),
        ("请解释均线公式", "MA(CLOSE,20) 表示收盘价的移动平均。", "deep", False, "completed", "partial"),
        ("请核查公司收入", "甲公司营业收入为120亿元。", "deep", False, "completed", "blocked"),
        ("请整理验证顺序", LONG_ANSWER, "compact", False, "completed", "partial"),
        ("请整理验证顺序", "", "deep", True, "failed", "failed"),
        ("请整理验证顺序", "已获得一部分材料。", "deep", True, "partial", "partial"),
    ],
    ids=["qa", "formula", "blocked", "compact", "failed", "partial"],
)
async def test_ordinary_and_incomplete_turns_do_not_archive(
    client, auth_cookies, monkeypatch, question, answer, mode, interrupted, run_status, report_status
):
    client.cookies.update(auth_cookies)

    async def stream(*args, **kwargs):
        if answer:
            yield {"type": "text_delta", "text": answer}
        if interrupted:
            raise runtime.provider.ProviderError("provider_stream_truncated")
        yield done(content=[{"type": "text", "text": answer}])

    monkeypatch.setattr(runtime, "model_stream", stream)
    conv_id, finalized, status = await _chat(client, question, mode=mode)
    assert status == run_status
    assert finalized["report_status"] == report_status and finalized["report_worthy"] is False
    assistant = await _assistant(client, conv_id)
    assert assistant["report_worthy"] is False and "archived_report_id" not in assistant
    assert (await client.get(LIBRARY)).json()["reports"] == []
    if run_status != "completed" or report_status == "blocked":
        res = await client.post(ARCHIVE, json={"run_id": finalized["agent"]["run_id"]})
        assert res.status_code == 409
        assert (await client.get(LIBRARY)).json()["reports"] == []


async def test_completed_deep_research_recommends_explicit_owner_archive(
    client, auth_cookies, test_user, monkeypatch
):
    from server.main import app

    client.cookies.update(auth_cookies)
    phase = 0

    def fetch_source(url, **kwargs):
        assert url == SOURCE_URL
        return {
            "status": "ok",
            "url": url,
            "title": "合成来源",
            "text": SOURCE_EXCERPT,
            "body_sha256": hashlib.sha256(SOURCE_EXCERPT.encode()).hexdigest(),
            "published_at": "2025-01-10",
        }

    async def stream(messages, *, system, **kwargs):
        yield {"type": "usage", "input_tokens": 10, "output_tokens": 8}
        if system.startswith(model_review.SYSTEM):
            packet = json.loads(messages[0]["content"])
            body = json.dumps(
                review_response(packet, "supported", "公开节选支持验证顺序。"), ensure_ascii=False
            )
            yield {"type": "text_delta", "text": body}
            yield done()
            return
        nonlocal phase
        phase += 1
        if phase == 1:
            name, arguments = "source_read", {"url": SOURCE_URL}
        elif phase == 2:
            previous = json.loads(messages[-1]["content"][0]["content"])
            assert previous["ok"]
            passage_id = previous["refs"][0]["passage_ids"][0]
            name = "research_record_claims"
            arguments = {
                "claims": [
                    {
                        "kind": "fact",
                        "statement": SOURCE_EXCERPT,
                        "supports": [passage_id],
                        "quotes": {passage_id: SOURCE_EXCERPT},
                    }
                ]
            }
        else:
            yield {"type": "text_delta", "text": LONG_ANSWER}
            yield done(content=[{"type": "text", "text": LONG_ANSWER}])
            return
        call_id = f"archive-tool-{phase}"
        yield {"type": "tool_call", "id": call_id, "name": name, "arguments": arguments}
        yield done(
            "tool_use", content=[{"type": "tool_use", "id": call_id, "name": name, "input": arguments}]
        )

    monkeypatch.setattr(agent_tools, "_fetch_source", fetch_source)
    monkeypatch.setattr(runtime, "model_stream", stream)
    question = "请梳理合成资料披露的供应链验证顺序"
    conv_id, finalized, status = await _chat(client, question)
    assert status == "completed"
    assert finalized["report_status"] == "completed", finalized["research"]
    assert finalized["report_worthy"] is True
    run_id = finalized["agent"]["run_id"]
    request = {"run_id": run_id}
    assistant = await _assistant(client, conv_id)
    assert assistant["report_worthy"] is True and "archived_report_id" not in assistant
    assert (await client.get(LIBRARY)).json()["reports"] == []

    with get_db() as db:
        db.execute("INSERT INTO users(username,password_hash) VALUES('archive-other','synthetic-only')")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as guest:
        assert (await guest.post(ARCHIVE, json=request)).status_code == 403
        headers = {"X-Requested-With": "XMLHttpRequest"}
        assert (await guest.post(ARCHIVE, json=request, headers=headers)).status_code == 401
        guest.cookies.set("token", create_session("archive-other"))
        assert (await guest.post(ARCHIVE, json=request, headers=headers)).status_code == 404
    assert (await client.post(ARCHIVE, json={**request, "text": "伪造报告"})).status_code == 422
    assert (
        await client.post(ARCHIVE, json=request, headers={"X-Prism-Account": "archive-other"})
    ).status_code == 409

    first, second = await asyncio.gather(
        client.post(ARCHIVE, json=request), client.post(ARCHIVE, json=request)
    )
    assert first.status_code == second.status_code == 200, (first.text, second.text)
    assert first.json() == second.json()
    saved = first.json()["report"]
    report_id = saved["id"]
    assert saved["username"] == test_user["username"] and saved["source"] == "native-agent"
    assert saved["title"] == question and saved["source_id"] == run_id
    assert saved["report"]["final_decision"] == LONG_ANSWER.strip()
    assert saved["report"]["references"][0]["url"] == SOURCE_URL
    assert saved["report"]["research_revision_id"] == finalized["research"]["revision_id"]
    assert [report["id"] for report in (await client.get(LIBRARY)).json()["reports"]] == [report_id]
    assert (await client.get(f"{LIBRARY}/{report_id}")).json() == saved
    assert (await _assistant(client, conv_id))["archived_report_id"] == report_id

    assert (await client.delete(f"{LIBRARY}/{report_id}")).status_code == 200
    assert "archived_report_id" not in await _assistant(client, conv_id)


async def test_completed_compact_answer_can_be_archived_manually(client, auth_cookies, monkeypatch):
    client.cookies.update(auth_cookies)

    async def stream(*args, **kwargs):
        yield {"type": "text_delta", "text": "记录原文位置，方便后续复盘。"}
        yield done()

    monkeypatch.setattr(runtime, "model_stream", stream)
    _, finalized, status = await _chat(client, "怎么整理引用？", mode="compact")
    assert status == "completed" and finalized["report_worthy"] is False
    assert (await client.get(LIBRARY)).json()["reports"] == []
    saved = await client.post(ARCHIVE, json={"run_id": finalized["agent"]["run_id"]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["report"]["report"]["final_decision"] == "记录原文位置，方便后续复盘。"
