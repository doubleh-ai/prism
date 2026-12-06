"""Gemini multi-turn tool dispatch and continuation protocol regressions."""

import json

import httpx
import pytest

from server import capabilities
from server.agent.provider_gemini import GeminiGenerateContentProvider, _contents
from server.agent.tools import NativeTools
from server.database import get_db
from server.research import create_research_run
from server.research_context import EvidenceTracker, build_research_context
from server.work_lifecycle import Manager


async def test_gemini_tool_ids_stay_unique_across_native_tool_rounds(test_user):
    username, conv_id, run_id = test_user["username"], "gemini-owned", "gemini-multiturn"
    with get_db() as db:
        db.execute("INSERT INTO conversations(id,username) VALUES(?,?)", (conv_id, username))
    create_research_run(username, conv_id, "合成行情", build_research_context(run_id=run_id))
    calls = [
        ("platform_guide", {"topic": "copilot_actions"}),
        ("workbench_action", {"action_id": "market.focus_ticker", "params": {"ticker": "600519"}}),
        ("workbench_action", {"action_id": "market.focus_ticker", "params": {"ticker": "000001"}}),
    ]
    requests = []

    def handler(request):
        contents = json.loads(request.content)["contents"]
        name, arguments = calls[len(requests)]
        requests.append(contents)
        part = {"functionCall": {"name": name, "args": arguments}, "thoughtSignature": "synthetic-signature"}
        payload = {"candidates": [{"content": {"parts": [part]}, "finishReason": "STOP"}]}
        return httpx.Response(
            200, content=f"data: {json.dumps(payload)}\n\n", headers={"content-type": "text/event-stream"}
        )

    provider = GeminiGenerateContentProvider(transport=httpx.MockTransport(handler))
    model_cfg = {
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "api_key": "synthetic-key-not-from-environment",
        "model": "synthetic-model",
    }
    messages = [{"role": "user", "content": "按手册定位两只证券的 K 线"}]
    ids, intents = [], []
    manager = Manager(max_workers=2)
    lease = manager.admit("agent", persist_required=False)
    try:
        with capabilities.native_run_context(username, conv_id, run_id, parent_lease=lease) as context:
            native = NativeTools(context, lease, EvidenceTracker(run_id), emit_intent=intents.append)
            tools = native.definitions()
            for name, arguments in calls:
                events = [
                    event
                    async for event in provider.stream(
                        messages,
                        system="合成测试",
                        tools=tools,
                        model_cfg=model_cfg,
                        max_tokens=1024,
                        timeout_seconds=5,
                    )
                ]
                (call,) = [event for event in events if event["type"] == "tool_call"]
                call_id = call["id"]
                ids.append(call_id)
                assert (call["name"], call["arguments"]) == (name, arguments)
                outcome = await native.execute(name, arguments, call_id)
                assert outcome["ok"], outcome
                assert events[-1]["stop_reason"] == "tool_use"
                messages.extend(
                    [
                        {"role": "assistant", "content": events[-1]["content"].continuation()},
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": call_id,
                                    "content": json.dumps(outcome),
                                }
                            ],
                        },
                    ]
                )
            assert await native.execute(name, arguments, call_id) == outcome
    finally:
        lease.release()
        manager._pool.shutdown(wait=True, cancel_futures=False)

    assert ids == ["gemini_call_1", "gemini_call_2", "gemini_call_3"]
    assert [item["focus_id"] for item in intents] == ["600519", "000001"]
    assert [body[-1]["parts"][0]["functionResponse"]["name"] for body in requests[1:]] == [
        "platform_guide",
        "workbench_action",
    ]
    assert requests[1][-2]["parts"][0]["thoughtSignature"] == "synthetic-signature"


@pytest.mark.parametrize("assistant_content", ["合成部分答案", [{"type": "text", "text": "合成部分答案"}]])
def test_gemini_adds_user_turn_after_trailing_model(assistant_content):
    messages = [{"role": "user", "content": "继续研究"}, {"role": "assistant", "content": assistant_content}]

    assert _contents(messages) == [
        {"role": "user", "parts": [{"text": "继续研究"}]},
        {"role": "model", "parts": [{"text": "合成部分答案"}]},
        {
            "role": "user",
            "parts": [{"text": "请按当前系统指令继续完成本轮操作或续写，不要重复已输出的内容。"}],
        },
    ]


def test_gemini_orders_function_responses_before_text_in_merged_user_turn():
    result_one = {"type": "tool_result", "tool_use_id": "first", "content": "result one"}
    result_two = {"type": "tool_result", "tool_use_id": "second", "content": "result two"}
    messages = [
        {"role": "user", "content": "合成问题"},
        {
            "role": "assistant",
            "content": [
                {"type": "tool_use", "id": "first", "name": "platform_guide", "input": {}},
                {"type": "tool_use", "id": "second", "name": "workbench_action", "input": {}},
            ],
        },
        {"role": "user", "content": "合成补充"},
        {"role": "user", "content": [{"type": "text", "text": "汇总"}, result_one]},
        {"role": "user", "content": [result_two, {"type": "text", "text": "结束"}]},
    ]

    assert _contents(messages)[-1] == {
        "role": "user",
        "parts": [
            {"functionResponse": {"name": "platform_guide", "response": {"output": "result one"}}},
            {"functionResponse": {"name": "workbench_action", "response": {"output": "result two"}}},
            {"text": "合成补充"},
            {"text": "汇总"},
            {"text": "结束"},
        ],
    }
    assert _contents([messages[2], messages[3]])[0]["parts"][1] == {
        "functionResponse": {"name": "tool_output", "response": {"output": "result one"}}
    }
