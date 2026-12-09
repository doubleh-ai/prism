"""Tool failure observability: sanitised field paths, never argument values.

Tool arguments can carry research content (claim statements, source text). A
rejected call therefore exposes only the failing field path and pydantic error
type to the event log and to the model's self-correction turn.
"""

import json

import httpx
import pytest
from pydantic import ValidationError
from test_native_agent_runtime_review import done, events, execute
from test_native_agent_runtime_review import engine as engine
from test_native_agent_tools import native as native

from server.agent import runtime, tools
from server.capabilities import ClaimsArgs
from server.diagnostics import build_iteration_digest


def test_pydantic_details_keep_field_paths_without_argument_values():
    invalid = {
        "claims": [
            {
                "kind": "fact",
                "statement": "合成结论-秘密值-123",
                "source_locator": "page-7",
                "confidence": 0.9,
            }
        ]
    }
    with pytest.raises(ValidationError) as captured:
        ClaimsArgs.model_validate(invalid)
    details = tools._pydantic_details(captured.value)
    assert details and len(details) <= tools._MAX_ERROR_DETAILS
    assert all(set(item) == {"loc", "type"} for item in details)
    assert {"loc": "claims.0.confidence", "type": "extra_forbidden"} in details
    assert any(item["loc"] == "claims.0.source_locator" for item in details)
    dumped = json.dumps(details, ensure_ascii=False)
    assert "秘密值" not in dumped and "page-7" not in dumped


def test_native_tool_error_keeps_only_known_kinds_and_safe_details():
    error = tools.NativeToolError(
        "invalid_arguments",
        details=[
            {"loc": "claims.0.value", "type": "string_type"},
            {"loc": 7, "type": "string_type"},
            "raw-value",
            {"loc": "claims.1", "type": "value_error"},
            {"loc": "claims.2", "type": "extra_forbidden"},
        ],
        kind="bogus",
    )
    assert error.code == "invalid_arguments" and error.kind == "other"
    assert error.details == (
        {"loc": "claims.0.value", "type": "string_type"},
        {"loc": "claims.1", "type": "value_error"},
        {"loc": "claims.2", "type": "extra_forbidden"},
    )


async def test_unparseable_tool_arguments_report_their_shape(native):
    result = await native.tools.execute("research_record_claims", None, "missing-json-1")
    assert result["ok"] is False and result["error"]["code"] == "invalid_arguments"
    assert result["error"]["kind"] == "other"
    assert result["error"]["details"] == [{"loc": "arguments", "type": "invalid_json"}]


def test_failure_kind_classifies_timeout_provider_and_other():
    assert tools._failure_kind(TimeoutError()) == "timeout"
    assert tools._failure_kind(httpx.TimeoutException("synthetic timeout")) == "timeout"
    assert tools._failure_kind(httpx.HTTPError("synthetic provider error")) == "provider"
    assert tools._failure_kind(RuntimeError("synthetic")) == "other"


async def test_failed_claim_arguments_emit_sanitised_tool_failed_event(engine, monkeypatch):
    calls = []

    async def script(messages, **kwargs):
        calls.append(messages)
        if len(calls) == 1:
            offered = {spec.get("name") for spec in kwargs["tools"]}
            assert "research_record_claims" in offered
            call_id = "claim-invalid-1"
            arguments = {"claims": [{"kind": "fact", "statement": "合成结论-秘密值-123", "confidence": 0.9}]}
            yield {
                "type": "tool_call",
                "id": call_id,
                "name": "research_record_claims",
                "arguments": arguments,
            }
            yield done(
                "tool_use",
                content=[
                    {"type": "tool_use", "id": call_id, "name": "research_record_claims", "input": arguments}
                ],
            )
            return
        yield {"type": "text_delta", "text": "合成答案：本轮登记参数被拒绝，保留研究缺口。"}
        yield done()

    monkeypatch.setattr(runtime, "model_stream", script)
    outcome = await execute(engine)
    assert outcome.status in {"completed", "partial"}

    failures = [event for event in events(engine) if event["type"] == "tool_failed"]
    assert len(failures) == 1
    failure = failures[0]
    assert failure["tool"] == "research_record_claims"
    assert failure["ui"]["error_code"] == "invalid_arguments"
    assert failure["ui"]["error_kind"] == "pydantic"
    paths = failure["ui"]["error_paths"]
    assert any(path.startswith("claims.0.confidence:") for path in paths)
    assert "秘密值" not in json.dumps(failures, ensure_ascii=False)

    # The follow-up turn carries the same sanitised detail so the model can fix
    # the shape instead of silently dropping the registration.
    results = [
        block
        for message in calls[1]
        if isinstance(message.get("content"), list)
        for block in message["content"]
        if block.get("type") == "tool_result"
    ]
    assert results and results[-1]["is_error"] is True
    content = results[-1]["content"]
    assert '"invalid_arguments"' in content and "extra_forbidden" in content
    assert "秘密值" not in content


@pytest.mark.parametrize("calls_per_turn", [(2,), (1, 1)], ids=["siblings", "repeated_turns"])
async def test_source_find_validation_failures_are_counted_by_assistant_turn(
    engine, monkeypatch, calls_per_turn
):
    marker = "合成参数标记值"
    turns = iter(calls_per_turn)
    call_number = 0
    tool_results = {}

    async def script(messages, **kwargs):
        nonlocal call_number
        prior_content = messages[-1]["content"]
        if isinstance(prior_content, list):
            for block in prior_content:
                if block.get("type") == "tool_result":
                    tool_results[block["tool_use_id"]] = json.loads(block["content"])
        count = next(turns, 0)
        if not count:
            yield {"type": "text_delta", "text": "合成答案：检索参数无效，暂未取得资料。"}
            yield done()
            return
        assert "source_find" in {spec["name"] for spec in kwargs["tools"]}
        calls = []
        for _ in range(count):
            call_number += 1
            call_id = f"discovery-invalid-{call_number}"
            arguments = {"stock_code": marker}
            yield {"type": "tool_call", "id": call_id, "name": "source_find", "arguments": arguments}
            calls.append({"type": "tool_use", "id": call_id, "name": "source_find", "input": arguments})
        yield done("tool_use", content=calls)

    monkeypatch.setattr(runtime, "model_stream", script)
    outcome = await execute(engine)
    assert outcome.status in {"completed", "partial"}
    failures = [event for event in events(engine) if event["type"] == "tool_failed"]
    assert [event["tool"] for event in failures] == ["source_find", "source_find"]
    for event in failures:
        assert event["ui"]["error_code"] == "invalid_arguments"
        assert event["ui"]["error_kind"] == "pydantic"
        assert event["ui"]["error_paths"] == ["stock_code:string_pattern"]
    assert len(tool_results) == 2
    for result in tool_results.values():
        assert result["error"]["details"] == [{"loc": "stock_code", "type": "string_pattern"}]
    assert marker not in json.dumps([failures, tool_results], ensure_ascii=False)

    clusters = [
        item
        for item in build_iteration_digest()["clusters"]
        if item["cluster_id"] == "agent.tool_data_insufficient"
    ]
    assert [item["occurrences"] for item in clusters] == ([1] if len(calls_per_turn) == 2 else [])


@pytest.mark.parametrize(
    ("name", "arguments", "loc", "error_type"),
    [
        ("source_find", ["合成字段值"], "arguments", "dict_type"),
        ("source_find", {"合成字段名": "合成字段值"}, "arguments", "extra_forbidden"),
        ("source_original", {"query": "合成字段值", "start_date": "2026-02-30"}, "end_date", "missing"),
        ("source_original", {"query": "合成字段值", "contains": []}, "contains", "value_error"),
        ("source_read", {"url": "合成字段值"}, "url", "url_format"),
        ("source_read", {"url": "https://www.sse.com.cn/", "first_page": True}, "first_page", "int_range"),
        ("workbench_action", {"action_id": "合成字段值", "params": []}, "params", "dict_type"),
        ("workbench_action", {"action_id": " "}, "action_id", "string_type"),
    ],
)
async def test_custom_tool_validation_returns_only_safe_fields(native, name, arguments, loc, error_type):
    result = await native.tools.execute(name, arguments, "invalid-custom")
    assert not result["ok"]
    assert result["error"]["code"] == "invalid_arguments"
    assert result["error"]["kind"] == "pydantic"
    assert result["error"]["details"] == [{"loc": loc, "type": error_type}]
    assert "合成字段" not in json.dumps(result, ensure_ascii=False)


async def test_successful_tools_do_not_emit_tool_failed(engine, monkeypatch):
    calls = []

    async def script(messages, **kwargs):
        calls.append(messages)
        if len(calls) == 1:
            call_id = "indicator-ok-1"
            arguments = {}
            yield {"type": "tool_call", "id": call_id, "name": "indicator_list", "arguments": arguments}
            yield done(
                "tool_use",
                content=[{"type": "tool_use", "id": call_id, "name": "indicator_list", "input": arguments}],
            )
            return
        yield {"type": "text_delta", "text": "合成答案：指标清单已读取。"}
        yield done()

    monkeypatch.setattr(runtime, "model_stream", script)
    outcome = await execute(engine)
    assert outcome.status in {"completed", "partial"}
    assert [event for event in events(engine) if event["type"] == "tool_failed"] == []


async def test_single_tool_identifier_conflict_records_p0_friction(engine, monkeypatch):
    requested = iter([("indicator_list", {}), ("platform_guide", {"topic": "copilot_actions"})])

    async def script(messages, **kwargs):
        call = next(requested, None)
        if call is None:
            yield {"type": "text_delta", "text": "合成答案：指标清单已读取。"}
            yield done()
            return
        name, arguments = call
        call_id = "duplicate-call-id"
        yield {"type": "tool_call", "id": call_id, "name": name, "arguments": arguments}
        yield done(
            "tool_use", content=[{"type": "tool_use", "id": call_id, "name": name, "input": arguments}]
        )

    monkeypatch.setattr(runtime, "model_stream", script)
    outcome = await execute(engine)

    assert outcome.status == "completed"
    failures = [event for event in events(engine) if event["type"] == "tool_failed"]
    assert [(event["tool"], event["ui"]["error_code"]) for event in failures] == [
        ("platform_guide", "conflict")
    ]
    digest = build_iteration_digest()
    assert [(item["cluster_id"], item["priority"], item["occurrences"]) for item in digest["clusters"]] == [
        ("agent.tool_call_conflict", "P0", 1)
    ]
