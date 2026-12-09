"""Native runtime: max_tokens is a truncated turn, not a failed run."""

import asyncio
import copy
import json
from types import SimpleNamespace

import pytest

from server import diagnostics
from server.agent import provider, runtime, store
from server.database import get_db
from server.work_lifecycle import Manager


@pytest.fixture
def engine(monkeypatch):
    user, conv = "runtime-continuation-owner", "runtime-continuation-conv"
    with get_db() as db:
        db.execute("INSERT INTO users(username,password_hash) VALUES(?,?)", [user, "synthetic-only"])
        db.execute("INSERT INTO conversations(id,username) VALUES(?,?)", [conv, user])
    runtime.init_runtime_db()
    run = store.create_run(user, conv, "合成续写研究问题", "synthetic-model", "research")
    runtime.ensure_dialogue(user, run)
    manager = Manager()
    value = SimpleNamespace(
        user=user,
        conv=conv,
        run=run,
        manager=manager,
        service=runtime.NativeAgent(manager),
        model={
            "api_key": "synthetic-isolated-test",
            "base_url": "https://api.deepseek.com/anthropic",
            "model": "synthetic",
        },
    )

    async def forbidden(*args, **kwargs):
        raise AssertionError("A test must explicitly supply a finite model script")
        yield  # pragma: no cover -- this is an asynchronous iterator, never a real provider.

    monkeypatch.setattr(runtime, "model_stream", forbidden)
    yield value
    manager._pool.shutdown(wait=True, cancel_futures=False)


async def execute(engine):
    parent = engine.manager.admit("request")
    with parent:
        engine.service.start(engine.user, engine.run, engine.model, parent=parent)
    handle = engine.service.active[engine.run["run_id"]].handle
    outcome = await asyncio.wait_for(handle.wait(), 3)
    assert engine.manager.observe()["blocked"] == 0
    return outcome


def done(reason="end_turn", *, content=None):
    return {
        "type": "done",
        "stop_reason": reason,
        "usage_complete": True,
        "content": content if content is not None else [{"type": "text", "text": "合成答案"}],
    }


def events(engine):
    return store.list_events(engine.user, engine.run["run_id"], limit=200)


def friction_events():
    with get_db() as db:
        return [
            json.loads(row["context_json"])
            for row in db.execute(
                "SELECT context_json FROM diagnostic_events WHERE kind='agent_quality_friction'"
            )
        ]


async def test_max_tokens_continues_same_run_then_completes(engine, monkeypatch):
    calls = []

    async def script(messages, **kwargs):
        calls.append(copy.deepcopy(messages))
        if len(calls) == 1:
            yield {"type": "text_delta", "text": "被截断的前半段"}
            yield done("max_tokens", content=[{"type": "text", "text": "被截断的前半段"}])
        else:
            yield {"type": "text_delta", "text": "，续写完成。"}
            yield done()

    monkeypatch.setattr(runtime, "model_stream", script)
    outcome = await execute(engine)

    assert outcome.status == "completed" and outcome.error_code is None
    assert len(calls) == 2
    # The partial assistant turn is replayed to the model exactly once, not
    # duplicated and not dropped.
    assert calls[1][-1]["role"] == "assistant"
    assert calls[1][-1]["content"] == [{"type": "text", "text": "被截断的前半段"}]
    continuations = [e for e in events(engine) if e["type"] == "model_continuation"]
    assert len(continuations) == 1 and continuations[0]["ui"]["attempt"] == 1
    assert continuations[0]["status"] == "running"


async def test_repeated_max_tokens_is_bounded_and_then_output_incomplete(engine, monkeypatch):
    calls = []

    async def script(messages, **kwargs):
        calls.append(1)
        yield {"type": "text_delta", "text": "截断" + str(len(calls))}
        yield done("max_tokens", content=[{"type": "text", "text": "截断" + str(len(calls))}])

    monkeypatch.setattr(runtime, "model_stream", script)
    outcome = await execute(engine)

    # The default budget allows 8 calls, but every call is again truncated at
    # max_tokens: the original call plus exactly 4 permitted continuations are
    # used, then the run stops as output_incomplete. Raising model_calls does
    # not lift the per-run continuation cap, so the run cannot loop forever.
    assert len(calls) == 5
    assert outcome.error_code == "output_incomplete"
    assert outcome.status != "completed"
    continuation_events = [e for e in events(engine) if e["type"] == "model_continuation"]
    assert [e["ui"]["attempt"] for e in continuation_events] == [1, 2, 3, 4]
    assert len([e for e in events(engine) if e["type"] == "model_started"]) == 5


def test_default_limits_fit_one_complete_report():
    # Production evidence on 2ab32d4: a real report used 6 calls x 2048 output
    # tokens and was still truncated on the 6th call (output_incomplete). The
    # defaults must fit a full report plus the bounded review/continuation work.
    # Production evidence on the next candidate: the run stopped at 5 model
    # calls, 13 tool calls and 3 searches with 111,243 input tokens because the
    # 100,000-character context ceiling was reached first, so the context and
    # tool budgets must also fit the evidence a complete report needs. The same
    # run spent 156s on 5 calls (~31s per call), so 8 research calls plus the
    # review round would leave only ~50s under a 300s wall; 480s keeps the clock
    # from becoming the next failure while a build-and-switch cycle costs 15
    # minutes. Production run ec2eff60 then showed why 8 is not enough: the last
    # two calls must stay free for the bounded claim pass and the report itself.
    limits = runtime.Limits()
    assert limits.model_calls == 10
    assert limits.output_tokens_per_call == 4096
    assert limits.token_continuations == 4
    assert limits.wall_seconds == 480
    assert limits.tool_calls == 20
    assert limits.context_characters == 200000


async def test_context_budget_names_the_exhausted_limit_in_events(engine, monkeypatch):
    # An over-context stop must be diagnosable from the persisted events alone:
    # the production run reported only budget_exceeded, so ops had to infer the
    # cause from input_tokens. The run_error and terminal run_finished events
    # now carry the exhausted budget name.
    engine.service.limits = runtime.Limits(context_characters=1)
    outcome = await execute(engine)

    assert outcome.status == "failed" and outcome.error_code == "budget_exceeded"
    assert outcome.limit_reason == "context_characters"
    error = next(e for e in events(engine) if e["type"] == "run_error")
    assert error["budget"] == "context_characters"
    assert error["limit_reason"] == "context_characters"
    assert "上下文容量上限" in error["ui"]["error"]
    finished = next(e for e in events(engine) if e["type"] == "run_finished")
    assert finished["error_code"] == "budget_exceeded"
    assert finished["budget"] == "context_characters"
    # The context ceiling is checked before a call, so no truncated model call
    # was made and no partial provider usage is reported as a completed call.
    assert not any(e["type"] == "model_started" for e in events(engine))


async def test_continuation_never_extends_the_model_call_budget(engine, monkeypatch):
    engine.service.limits = runtime.Limits(model_calls=2)
    calls = []

    async def script(messages, **kwargs):
        calls.append(1)
        yield {"type": "text_delta", "text": "截断" + str(len(calls))}
        yield done("max_tokens", content=[{"type": "text", "text": "截断" + str(len(calls))}])

    monkeypatch.setattr(runtime, "model_stream", script)
    outcome = await execute(engine)

    assert len(calls) == 2
    assert outcome.error_code == "budget_exceeded" and outcome.limit_reason == "model_calls"
    # Both permitted calls were truncated turns; neither one bought an extra call.
    assert [e["ui"]["attempt"] for e in events(engine) if e["type"] == "model_continuation"] == [1, 2]


def _oversized_tool_patch(monkeypatch, text):
    """Make every Native tool return one oversized synthetic document."""

    async def fake_execute(self, name, args, call_id):
        return {"ok": True, "data": {"text": text}, "refs": []}

    monkeypatch.setattr("server.agent.tools.NativeTools.execute", fake_execute)


def _tool_use_turn(call_id, name="research_read"):
    return {
        "type": "tool_call",
        "id": call_id,
        "name": name,
        "arguments": {},
    }


def _tool_use_batch(requested):
    return done(
        "tool_use",
        content=[
            {"type": "tool_use", "id": call["id"], "name": call["name"], "input": call["arguments"]}
            for call in requested
        ],
    )


@pytest.mark.parametrize("batch_sizes", [(20,), (25,), (14, 8)])
async def test_tool_budget_caps_parallel_batch_and_wraps_up(engine, monkeypatch, batch_sizes):
    calls = []
    executed = []
    report = "根据已获得的量价资料，部分候选强于板块，未核实的标的保留为缺口。"

    async def fake_execute(self, name, args, call_id):
        executed.append(call_id)
        return {"ok": True, "data": {"text": "合成资料" * 500}, "refs": []}

    async def script(messages, **kwargs):
        calls.append({"messages": copy.deepcopy(messages), **kwargs})
        index = len(calls) - 1
        if index < len(batch_sizes):
            start = sum(batch_sizes[:index])
            requested = [_tool_use_turn(f"read-{i}") for i in range(start, start + batch_sizes[index])]
            for call in requested:
                yield call
            yield _tool_use_batch(requested)
        else:
            yield {"type": "text_delta", "text": report}
            yield done()

    monkeypatch.setattr(runtime, "model_stream", script)
    monkeypatch.setattr("server.agent.tools.NativeTools.execute", fake_execute)
    outcome = await execute(engine)

    assert outcome.status == "completed" and outcome.error_code is None
    assert outcome.text == report
    assert executed == [f"read-{i}" for i in range(20)]
    assert len(calls) == len(batch_sizes) + 1
    final_call = calls[-1]
    assert final_call["tools"] == [] and final_call["max_tokens"] == runtime._WRAP_UP_OUTPUT_TOKENS
    assert provider._valid_messages(final_call["messages"])
    assert "工具调用次数已达上限" in final_call["messages"][-1]["content"][-1]["text"]
    for call in calls[1:]:
        requested = call["messages"][-2]["content"]
        results = [item for item in call["messages"][-1]["content"] if item["type"] == "tool_result"]
        assert [item["tool_use_id"] for item in results] == [item["id"] for item in requested]
        assert sum(len(item["content"]) for item in results) <= runtime.TOOL_RESULT_TURN_CHARACTERS
    capped = [item for item in results if item["is_error"]]
    assert [item["tool_use_id"] for item in capped] == [f"read-{i}" for i in range(20, sum(batch_sizes))]
    for item in capped:
        error = json.loads(item["content"])
        assert error["ok"] is False and error["error"]["code"] == "rate_limited"
        assert "实证数据" in error["error"]["message"]
    research = json.loads(outcome.message_payload)["research"]
    assert research["gaps"].count("tool_budget_capped_for_wrap_up") == int(bool(capped))
    completed = [event for event in events(engine) if event["type"] == "model_completed"]
    assert completed[-1]["usage"]["tool_calls"] == 20
    (friction,) = friction_events()
    assert friction["gap_code"] == "tool_budget_capped" and friction["tool_count"] == 20


@pytest.mark.parametrize("salvage", [False, True])
async def test_early_tool_free_turn_handles_stray_tool_use(engine, monkeypatch, salvage):
    engine.service.limits = runtime.Limits(model_calls=3, wall_seconds=60)
    calls = []
    preface = "正在继续核对资料。"
    report = "根据已取得的资料，板块内只有部分候选具备较强量价趋势。"
    streamed = report * 5 if salvage else preface

    async def script(messages, **kwargs):
        calls.append({"messages": copy.deepcopy(messages), **kwargs})
        if len(calls) == 1:
            yield done("pause_turn")
        elif len(calls) == 2:
            yield {"type": "text_delta", "text": streamed}
            stray = _tool_use_turn("stray-read")
            yield stray
            response = _tool_use_batch([stray])
            response["content"].insert(0, {"type": "text", "text": streamed})
            yield response
        else:
            yield {"type": "text_delta", "text": report}
            yield done()

    monkeypatch.setattr(runtime, "model_stream", script)
    outcome = await execute(engine)

    assert outcome.status == "completed" and outcome.error_code is None
    assert calls[1]["tools"] == []
    assert not any(event["type"] == "tool_started" for event in events(engine))
    research = json.loads(outcome.message_payload)["research"]
    if salvage:
        assert len(calls) == 2 and outcome.text == streamed
        assert "report_tool_use_salvaged" in research["gaps"]
        assert friction_events() == []
    else:
        assert len(calls) == 3 and outcome.text == report
        assert "concluding_tool_use_redirected" in research["gaps"]
        assert any(event["type"] == "turn_folded" for event in events(engine))
        assert calls[2]["tools"] == [] and provider._valid_messages(calls[2]["messages"])
        result = calls[2]["messages"][-1]["content"][0]
        assert result["tool_use_id"] == "stray-read" and result["is_error"] is True
        assert "简体中文结论" in json.loads(result["content"])["error"]["message"]
        assert [event["gap_code"] for event in friction_events()] == ["concluding_tool_redirected"]


async def test_claim_pass_skips_a_mixed_tool_batch_and_writes_the_report(engine, monkeypatch):
    engine.service.limits = runtime.Limits(model_calls=3)
    calls = []
    requested = [_tool_use_turn("stray-read"), _tool_use_turn("mixed-claims", "research_record_claims")]
    report = "已有证据支持阶段性结论，缺失的资料仍待核实。"

    async def script(messages, **kwargs):
        calls.append({"messages": copy.deepcopy(messages), **kwargs})
        if len(calls) == 1:
            yield done("pause_turn")
        elif len(calls) == 2:
            for call in requested:
                yield call
            yield _tool_use_batch(requested)
        else:
            yield {"type": "text_delta", "text": report}
            yield done()

    monkeypatch.setattr(runtime, "model_stream", script)
    outcome = await execute(engine)

    assert outcome.status == "completed" and outcome.error_code is None
    assert outcome.text == report
    assert len(calls) == 3
    assert [tool["name"] for tool in calls[1]["tools"]] == ["research_record_claims"]
    assert calls[2]["tools"] == [] and provider._valid_messages(calls[2]["messages"])
    assert not any(event["type"] == "tool_started" for event in events(engine))
    results = calls[2]["messages"][-1]["content"]
    assert [item["tool_use_id"] for item in results] == [item["id"] for item in requested]
    assert all(item["is_error"] is True for item in results)
    research = json.loads(outcome.message_payload)["research"]
    assert "claim_pass_non_claim_tool_skipped" in research["gaps"]
    assert [event["gap_code"] for event in friction_events()] == ["concluding_tool_redirected"]


@pytest.mark.parametrize("sink_available", [True, False])
async def test_tool_data_and_repeated_failures_record_once_without_affecting_report(
    engine, monkeypatch, sink_available
):
    requested = [_tool_use_turn(f"evaluate-{i}", "indicator_eval") for i in range(7)]
    errors = ["data_insufficient", "unavailable", "unavailable", "not_found", "PRIVATE_ERROR"]
    codes = iter([*errors, "PRIVATE_OTHER", "PRIVATE_OTHER"])
    turns = iter((requested[:2], requested[2:]))

    async def fake_execute(self, name, args, call_id):
        return {"ok": False, "error": {"code": next(codes), "message": "PRIVATE_TOOL_RESULT"}}

    async def script(messages, **kwargs):
        calls = next(turns, None)
        if calls:
            for call in calls:
                yield call
            yield _tool_use_batch(calls)
        else:
            yield {"type": "text_delta", "text": "PRIVATE_REPORT"}
            yield done()

    if not sink_available:

        def fail(**kwargs):
            raise RuntimeError("PRIVATE_SINK_ERROR")

        monkeypatch.setattr(diagnostics, "record_agent_friction", fail)
    monkeypatch.setattr(runtime, "model_stream", script)
    monkeypatch.setattr("server.agent.tools.NativeTools.execute", fake_execute)
    outcome = await execute(engine)

    assert outcome.status == "completed" and outcome.text == "PRIVATE_REPORT"
    assert store.get_run(engine.user, engine.run["run_id"])["summary"] == "PRIVATE_REPORT"
    observed = friction_events()
    if sink_available:
        assert {event["error_code"] for event in observed} == {"data_insufficient", "unavailable"}
        assert len(observed) == 2
        for event in observed:
            assert event["gap_code"] == "tool_data_insufficient"
            assert event["tool_name"] == "indicator_eval"
            assert event["tool_count"] == len(requested)
    else:
        assert observed == []
    with get_db() as db:
        diagnostics_rows = [dict(row) for row in db.execute("SELECT * FROM diagnostic_events")]
    assert "PRIVATE_" not in json.dumps(diagnostics_rows)


async def test_context_wrap_up_offers_only_the_claim_tool(engine, monkeypatch):
    # Production evidence: a real run spent its whole 200k-character context on
    # reading and was cut off before writing the report. Near the ceiling the
    # runtime must switch to a wrap-up; the one tool kept is the claim pass, so
    # the report numbers can still be registered before the tool-free report.
    engine.service.limits = runtime.Limits(context_characters=9000)
    _oversized_tool_patch(monkeypatch, "资料" * 3500)
    calls = []

    async def script(messages, **kwargs):
        calls.append(
            {"messages": copy.deepcopy(messages), "tools": kwargs["tools"], "system": kwargs["system"]}
        )
        if len(calls) == 1:
            yield _tool_use_turn("wrap-up-1")
            yield done("tool_use", content=[{"type": "tool_use", "id": "wrap-up-1"}])
        else:
            # The model skips the offered claim tool and writes the report in the
            # same call: that must still complete, never loop for the tool.
            yield {"type": "text_delta", "text": "合成收尾报告：基于已取得证据的完整结论。"}
            yield done()

    monkeypatch.setattr(runtime, "model_stream", script)
    outcome = await execute(engine)

    assert len(calls) == 2
    # The wrap-up call offers exactly the claim tool, and the prompt names it as
    # the only available tool instead of demanding more reading.
    assert [spec["name"] for spec in calls[1]["tools"]] == ["research_record_claims"]
    assert "上下文即将用尽" in calls[1]["system"]
    assert "本轮唯一可用工具是 research_record_claims" in calls[1]["system"]
    # The same wrap-up call also demands a claim four-tuple for every key number.
    assert "published_at" in calls[1]["system"]
    assert "verified_source" in calls[1]["system"]
    assert "上下文即将用尽" in json.dumps(calls[1]["messages"], ensure_ascii=False)
    assert outcome.status == "completed" and outcome.error_code is None
    assert outcome.text.strip()
    started = [e for e in events(engine) if e["type"] == "model_started"]
    assert "wrap_up" not in started[0] and started[1]["wrap_up"] is True


async def test_oversized_tool_result_is_bounded_before_it_enters_the_prompt(engine, monkeypatch):
    body = "H" * 15000 + "T" * 15000
    _oversized_tool_patch(monkeypatch, body)
    calls = []

    async def script(messages, **kwargs):
        calls.append(copy.deepcopy(messages))
        if len(calls) == 1:
            yield _tool_use_turn("truncate-1")
            yield done("tool_use", content=[{"type": "tool_use", "id": "truncate-1"}])
        else:
            yield {"type": "text_delta", "text": "合成答案"}
            yield done()

    monkeypatch.setattr(runtime, "model_stream", script)
    outcome = await execute(engine)

    assert outcome.status == "completed"
    stored = calls[1][-1]["content"][0]["content"]
    original = json.dumps({"ok": True, "data": {"text": body}, "refs": []}, ensure_ascii=False)
    assert len(stored) <= runtime.TOOL_RESULT_CHARACTERS
    assert "工具输出过长" in stored
    assert f"已截断 {len(original) - runtime.TOOL_RESULT_CHARACTERS} 字符" in stored
    # Both ends survive: the head carries the beginning of the document and the
    # tail carries its conclusion/references.
    assert stored.count("H") >= 14000
    assert stored.count("T") >= 4000
    # The same record stays attached to the assistant turn that requested it.
    assert calls[1][-1]["content"][0]["tool_use_id"] == "truncate-1"


async def test_context_wrap_up_survives_a_max_tokens_continuation(engine, monkeypatch):
    engine.service.limits = runtime.Limits(context_characters=9000)
    _oversized_tool_patch(monkeypatch, "资料" * 3500)
    calls = []

    async def script(messages, **kwargs):
        calls.append({"tools": kwargs["tools"], "system": kwargs["system"]})
        if len(calls) == 1:
            yield _tool_use_turn("wrap-cont-1")
            yield done("tool_use", content=[{"type": "tool_use", "id": "wrap-cont-1"}])
        elif len(calls) == 2:
            yield {"type": "text_delta", "text": "收尾报告前半段"}
            yield done("max_tokens", content=[{"type": "text", "text": "收尾报告前半段"}])
        else:
            yield {"type": "text_delta", "text": "，续写完成。"}
            yield done()

    monkeypatch.setattr(runtime, "model_stream", script)
    outcome = await execute(engine)

    assert len(calls) == 3
    # The first wrap-up call offers only the claim pass; every continuation after
    # it is tool-free and keeps the wrap-up instruction. The note itself is not
    # duplicated into the messages, and the claim pass is offered only once.
    assert [spec["name"] for spec in calls[1]["tools"]] == ["research_record_claims"]
    assert calls[2]["tools"] == []
    assert "上下文即将用尽" in calls[2]["system"]
    assert "本轮已经不能再登记 claim" in calls[2]["system"]
    assert outcome.status == "completed" and outcome.error_code is None
    continuations = [e for e in events(engine) if e["type"] == "model_continuation"]
    assert len(continuations) == 1
    assert outcome.text.strip() == "收尾报告前半段，续写完成。"


async def test_wrap_up_note_after_a_max_tokens_turn_is_a_legal_user_message(engine, monkeypatch):
    # Production run e09527c7 first announced wrap-up on the call right after an
    # assistant max_tokens turn and appended the note as a bare dict. The vendor
    # rejected that request with HTTP 422, so the claim pass and the report never
    # happened. The note must become a user message with text-block content.
    engine.service.limits = runtime.Limits(model_calls=3)
    calls = []

    async def script(messages, **kwargs):
        calls.append({"messages": copy.deepcopy(messages), "system": kwargs["system"]})
        if len(calls) == 1:
            yield {"type": "text_delta", "text": "合成报告前半段"}
            yield done("max_tokens", content=[{"type": "text", "text": "合成报告前半段"}])
        else:
            yield {"type": "text_delta", "text": "，续写完成。"}
            yield done()

    monkeypatch.setattr(runtime, "model_stream", script)
    outcome = await execute(engine)

    assert len(calls) == 2
    # The first wrap-up call starts right after an assistant max_tokens turn: the
    # note becomes a fresh user message rather than a dict smuggled into content.
    assert calls[1]["messages"][-2]["role"] == "assistant"
    note = {"type": "text", "text": runtime._CONTEXT_WRAP_UP}
    assert calls[1]["messages"][-1] == {"role": "user", "content": [note]}
    assert "上下文即将用尽" in calls[1]["system"]
    # The exact shapes that go on the wire pass the provider's request check.
    assert provider._valid_messages(calls[0]["messages"])
    assert provider._valid_messages(calls[1]["messages"])
    assert outcome.status == "completed" and outcome.error_code is None


async def test_one_turn_of_tool_results_is_bounded_in_total(engine, monkeypatch):
    # One parallel batch of reads must not be able to append 60,000 characters
    # at once and leap over the hard context ceiling: results are admitted first
    # come first served into a per-turn total, and the leftovers stay paired.
    bodies = {"turn-1": "A" * 20000, "turn-2": "B" * 20000, "turn-3": "C" * 20000}

    async def fake_execute(self, name, args, call_id):
        return {"ok": True, "data": {"text": bodies[call_id]}, "refs": []}

    monkeypatch.setattr("server.agent.tools.NativeTools.execute", fake_execute)
    calls = []

    async def script(messages, **kwargs):
        calls.append(copy.deepcopy(messages))
        if len(calls) == 1:
            for call_id in bodies:
                yield _tool_use_turn(call_id)
            yield done(
                "tool_use",
                content=[{"type": "tool_use", "id": call_id} for call_id in bodies],
            )
        else:
            yield {"type": "text_delta", "text": "合成答案"}
            yield done()

    monkeypatch.setattr(runtime, "model_stream", script)
    outcome = await execute(engine)

    assert outcome.status == "completed"
    results = calls[1][-1]["content"]
    assert [item["tool_use_id"] for item in results] == ["turn-1", "turn-2", "turn-3"]
    assert sum(len(item["content"]) for item in results) <= runtime.TOOL_RESULT_TURN_CHARACTERS
    assert sum(len(item["content"]) for item in results) >= 29000

    first = results[0]["content"]
    # The first result keeps the whole single-result allowance; it is only cut
    # by the 20,000-character limit, never by the turn total.
    assert len(first) == runtime.TOOL_RESULT_CHARACTERS
    assert "本轮工具输出总量超限" not in first
    assert first.count("A") >= 19000

    second = results[1]["content"]
    assert "本轮工具输出总量超限" in second
    assert 0 < len(second) < runtime.TOOL_RESULT_CHARACTERS
    assert second.count("B") >= 5000

    third = results[2]["content"]
    assert "本轮工具输出总量超限" in third
    assert 0 < len(third) < 1000
