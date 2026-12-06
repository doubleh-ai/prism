"""Only MockTransport and synthetic SSE; no app/config import, DB or model calls."""

import asyncio
import json

import httpx
import pytest

from server.agent import provider as P


@pytest.fixture(autouse=True)
def temp_data_dir(tmp_path):
    # Override conftest's app/database initializer for this transport-only module.
    return tmp_path


class Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks, wait_after=None):
        self.chunks = chunks
        self.wait_after = wait_after
        self.closed = False
        self.reads = 0
        self.waiting = asyncio.Event()

    async def __aiter__(self):
        for chunk in self.chunks:
            self.reads += 1
            yield chunk
        if self.wait_after is not None:
            self.waiting.set()
            await self.wait_after.wait()

    async def aclose(self):
        self.closed = True


def frame(kind, **fields):
    return (
        f"event: {kind}\ndata: " + json.dumps({"type": kind, **fields}, ensure_ascii=False) + "\n\n"
    ).encode()


def start():
    return frame(
        "message_start",
        message={"role": "assistant", "content": [], "usage": {"input_tokens": 3, "output_tokens": 0}},
    )


def stop(reason="end_turn"):
    return frame("message_delta", delta={"stop_reason": reason}, usage={"output_tokens": 7}) + frame(
        "message_stop"
    )


def text_stream(text="hello"):
    return (
        start()
        + frame("content_block_start", index=0, content_block={"type": "text", "text": ""})
        + frame("content_block_delta", index=0, delta={"type": "text_delta", "text": text})
        + frame("content_block_stop", index=0)
        + stop()
    )


def config(base="https://api.deepseek.com/anthropic"):
    return {"base_url": base, "model": "synthetic-model", "api_key": "synthetic-key-not-from-environment"}


def source(chunks, *, status=200, limits=None, headers=None):
    wire = chunks if isinstance(chunks, Chunks) else Chunks(chunks)
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(status, headers=headers or {"content-type": "text/event-stream"}, stream=wire)

    return P.AnthropicMessagesProvider(transport=httpx.MockTransport(handler), limits=limits), wire, requests


async def collect(provider, **kw):
    messages = kw.pop("messages", [{"role": "user", "content": "synthetic"}])
    args = {
        "system": "synthetic system",
        "tools": [],
        "model_cfg": config(),
        "max_tokens": 100,
        "timeout_seconds": 5,
    }
    args.update(kw)
    return [event async for event in provider.stream(messages, **args)]


@pytest.mark.parametrize(
    "base",
    [
        "https://api.minimax.cn/anthropic/v1/",
        "https://api.minimaxi.com/anthropic/v1/",
        "https://api.minimax.io/anthropic/v1/",
    ],
)
async def test_minimax_uses_bearer_authentication_without_changing_request(base):
    # MiniMax's Messages contract requires Authorization: Bearer <API_KEY>.
    # This is a protocol fixture, not a reproduction of a live billing error.
    requests = []
    cfg = {**config(base), "model": "MiniMax-M3"}
    assert P.configuration_status(cfg)["endpoint_host"] == (
        "minimax" if "api.minimax.io" in base else "minimax-cn"
    )
    assert not P.supports_search(cfg)

    def handler(request):
        requests.append(request)
        if request.headers.get("authorization") != "Bearer " + cfg["api_key"]:
            return httpx.Response(401, json={"base_resp": {"status_code": 1004}})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=text_stream())

    provider = P.AnthropicMessagesProvider(transport=httpx.MockTransport(handler))
    events = await collect(provider, model_cfg=cfg)
    assert events[-1]["content"] == [{"type": "text", "text": "hello"}]
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == base.rstrip("/") + "/messages"
    assert "x-api-key" not in request.headers
    assert cfg["api_key"].encode() not in request.content
    assert json.loads(request.content) == {
        "model": cfg["model"],
        "stream": True,
        "max_tokens": 100,
        "messages": [{"role": "user", "content": "synthetic"}],
        "system": "synthetic system",
        "tools": [],
    }


@pytest.mark.parametrize(
    "base,expected,auth_header,auth_prefix",
    [
        (
            "https://api.deepseek.com/anthropic",
            "https://api.deepseek.com/anthropic/v1/messages",
            "x-api-key",
            "",
        ),
        (
            "https://api.deepseek.com/anthropic/v1/",
            "https://api.deepseek.com/anthropic/v1/messages",
            "x-api-key",
            "",
        ),
        (
            "https://api.minimax.cn/anthropic/v1/",
            "https://api.minimax.cn/anthropic/v1/messages",
            "authorization",
            "Bearer ",
        ),
        (
            "https://api.minimax.io/anthropic/v1/",
            "https://api.minimax.io/anthropic/v1/messages",
            "authorization",
            "Bearer ",
        ),
    ],
)
async def test_fragmented_utf8_frames_exact_endpoint_and_request_boundary(
    base, expected, auth_header, auth_prefix, monkeypatch
):
    wire_bytes = text_stream("中文界面")
    provider, wire, requests = source([wire_bytes[i : i + 1] for i in range(len(wire_bytes))])
    options = []
    original = httpx.AsyncClient

    def client(**kwargs):
        options.append(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(P.httpx, "AsyncClient", client)
    events = await collect(provider, model_cfg=config(base))
    assert [e["text"] for e in events if e["type"] == "text_delta"] == ["中文界面"]
    assert events[-1]["content"] == [{"type": "text", "text": "中文界面"}]
    assert events[-2] == {"type": "usage", "input_tokens": 3, "output_tokens": 7}
    assert events[-1]["usage_complete"] is True
    assert wire.closed and len(requests) == 1 and str(requests[0].url) == expected
    assert requests[0].headers[auth_header] == auth_prefix + config()["api_key"]
    other_auth_header = "authorization" if auth_header == "x-api-key" else "x-api-key"
    assert other_auth_header not in requests[0].headers
    assert config()["api_key"].encode() not in requests[0].content
    assert requests[0].headers["accept-encoding"] == "identity"
    assert options[0]["trust_env"] is False and options[0]["follow_redirects"] is False


@pytest.mark.parametrize(
    "initial,final", [({}, {}), ({"input_tokens": 5}, {}), ({"input_tokens": 5, "output_tokens": 0}, {})]
)
async def test_absent_or_unfinished_usage_is_unknown_not_synthesized_zero(initial, final):
    wire = frame("message_start", message={"role": "assistant", "content": [], "usage": initial})
    wire += frame("message_delta", delta={"stop_reason": "end_turn"}, usage=final)
    wire += frame("message_stop")
    transport, _, _ = source([wire])
    events = await collect(transport)
    assert events[-1]["usage_complete"] is False
    for event in events:
        if event["type"] == "usage":
            assert {key for key in event if key != "type"} == set(initial)


async def test_text_is_not_buffered_until_eof_and_early_close_releases_transport():
    first = (
        start()
        + frame("content_block_start", index=0, content_block={"type": "text", "text": ""})
        + frame("content_block_delta", index=0, delta={"type": "text_delta", "text": "first"})
    )
    provider, wire, _ = source(Chunks([first], wait_after=asyncio.Event()))
    iterator = provider.stream(
        [{"role": "user", "content": "hi"}],
        system="",
        tools=[],
        model_cfg=config(),
        max_tokens=1,
        timeout_seconds=1,
    )
    assert (await anext(iterator))["type"] == "usage"
    assert await anext(iterator) == {"type": "text_delta", "text": "first"}
    assert not wire.waiting.is_set()
    await iterator.aclose()
    assert wire.closed


def dsml_text_block(deltas, *, initial="", index=0, close=True):
    data = frame("content_block_start", index=index, content_block={"type": "text", "text": initial})
    data += b"".join(
        frame("content_block_delta", index=index, delta={"type": "text_delta", "text": piece})
        for piece in deltas
    )
    return data + frame("content_block_stop", index=index) if close else data


def dsml_invoke(name, params="", *, prefix="｜DSML｜"):
    return f'<{prefix}invoke name="{name}">{params}</{prefix}invoke>'


def dsml_parameter(name, value, mode=None, *, prefix="｜DSML｜"):
    string = f' string="{mode}"' if mode is not None else ""
    return f'<{prefix}parameter name="{name}"{string}>{value}</{prefix}parameter>'


@pytest.mark.parametrize(
    "prefix,wrapper,reason",
    [("｜DSML｜", "function_calls", "end_turn"), (" | DSML | ", "calls", "stop_sequence")],
)
async def test_fragmented_dsml_is_recovered_as_tool_use_without_streaming_markup(prefix, wrapper, reason):
    claims = [{"kind": "fact", "entity": "拓普集团"}]
    parameter = dsml_parameter("claims", json.dumps(claims, ensure_ascii=False), "FALSE", prefix=prefix)
    invoke = dsml_invoke("research_record_claims", parameter, prefix=prefix)
    text = f"<{prefix}{wrapper}>\n{invoke}\n</{prefix}{wrapper}>"
    data = start() + dsml_text_block(text[1:], initial=text[0]) + stop(reason)
    provider, wire, _ = source([data[i : i + 11] for i in range(0, len(data), 11)])
    events = await collect(provider)
    assert not any(event["type"] == "text_delta" for event in events)
    assert wire.closed
    call, done = events[-2:]
    assert call == {
        "type": "tool_call",
        "id": "dsml_call_1",
        "name": "research_record_claims",
        "arguments": {"claims": claims},
    }
    assert done["stop_reason"] == "tool_use"
    assert done["content"].continuation() == [
        {"type": "tool_use", "id": call["id"], "name": call["name"], "input": call["arguments"]}
    ]


@pytest.mark.parametrize(
    "deltas,reason,expected",
    [
        (("PE <", " 15 且 PB < 2"), "end_turn", ["PE ", "< 15 且 PB < 2"]),
        (("a <", "b>"), "end_turn", ["a ", "<b>"]),
        (("a <",), "end_turn", ["a ", "<"]),
        (("a <",), "max_tokens", ["a ", "<"]),
    ],
)
async def test_false_dsml_prefix_and_terminal_literal_angle_bracket_preserve_text(deltas, reason, expected):
    data = start() + dsml_text_block(deltas, close=reason != "max_tokens") + stop(reason)
    provider, _, _ = source([data])
    events = await collect(provider)
    assert [event["text"] for event in events if event["type"] == "text_delta"] == expected
    assert events[-1]["stop_reason"] == reason
    assert events[-1]["content"] == [{"type": "text", "text": "".join(deltas)}]


async def test_dsml_max_tokens_preserves_complete_invoke_and_marks_truncated_invokes_invalid():
    params = (
        dsml_parameter("literal", " [1] ", "TRUE")
        + dsml_parameter("object", ' {"n": 1} ')
        + dsml_parameter("fallback", "[plain text]")
        + dsml_parameter("number_as_text", " 2 ")
    )
    complete = dsml_invoke("market_quote", params)
    no_parameter_end = dsml_invoke("market_kline", '<｜DSML｜parameter name="bars" string="false">[1')
    no_invoke_end = '<｜DSML｜invoke name="market_fundamentals">'
    data = (
        start()
        + dsml_text_block(
            (f"先核实。 \n<｜DSML｜calls>{complete}{no_parameter_end}{no_invoke_end}",), close=False
        )
        + stop("max_tokens")
    )
    provider, _, _ = source([data])
    events = await collect(provider)
    calls = [event for event in events if event["type"] == "tool_call"]
    assert [event["text"] for event in events if event["type"] == "text_delta"] == ["先核实。 \n"]
    assert [call["name"] for call in calls] == ["market_quote", "market_kline", "market_fundamentals"]
    assert calls[0]["arguments"] == {
        "literal": " [1] ",
        "object": {"n": 1},
        "fallback": "[plain text]",
        "number_as_text": " 2 ",
    }
    assert all(call["arguments"] is None and call["arguments_invalid"] for call in calls[1:])
    assert events[-1]["stop_reason"] == "tool_use"
    continuation = events[-1]["content"].continuation()
    assert continuation[0] == {"type": "text", "text": "先核实。"}
    assert [block["input"] for block in continuation[1:]] == [calls[0]["arguments"], {}, {}]


@pytest.mark.parametrize(
    "params",
    [
        dsml_parameter("duplicate", "a") + dsml_parameter("duplicate", "b"),
        dsml_parameter("bad_json", "nope", "false"),
        dsml_parameter("nested_duplicate", '{"x":1,"x":2}', "false"),
        dsml_parameter("", "empty name"),
        dsml_parameter("x" * 129, "long name"),
    ],
)
async def test_dsml_invalid_parameters_produce_single_invalid_call(params):
    text = dsml_invoke("market_quote", params)
    provider, _, _ = source([start() + dsml_text_block(text) + stop()])
    events = await collect(provider)
    call, done = events[-2:]
    assert call["type"] == "tool_call" and call["arguments"] is None and call["arguments_invalid"]
    assert done["content"].continuation()[0]["input"] == {}
    assert not any(event["type"] == "text_delta" for event in events)


async def test_dsml_recovery_reserves_prior_ids_and_tracks_later_wire_blocks():
    text = dsml_invoke("invalid/tool/name") + dsml_invoke("market_quote") + dsml_invoke("market_kline")
    data = start() + dsml_text_block((text,)) + dsml_text_block(("后续文字",), index=1) + stop()
    provider, _, _ = source([data])
    messages = [{"role": "user", "content": "查询"}]
    first = await collect(provider, messages=messages)
    first_blocks = first[-1]["content"].continuation()
    assert [(block["id"], block["name"]) for block in first_blocks[:-1]] == [
        ("dsml_call_1", "market_quote"),
        ("dsml_call_2", "market_kline"),
    ]
    assert first_blocks[-1] == {"type": "text", "text": "后续文字"}
    messages.extend(
        [
            {"role": "assistant", "content": first_blocks},
            {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": block["id"], "content": "完成"}
                    for block in first_blocks[:-1]
                ],
            },
        ]
    )
    provider, _, _ = source([data])
    second = await collect(provider, messages=messages)
    assert [event["id"] for event in second if event["type"] == "tool_call"] == ["dsml_call_3", "dsml_call_4"]


@pytest.mark.parametrize(
    "max_blocks,max_bytes,code",
    [(1, 1024, "provider_protocol_error"), (10, 80, "provider_tool_json_too_large")],
)
async def test_dsml_obeys_synthesized_block_and_tool_json_limits(max_blocks, max_bytes, code):
    text = dsml_invoke("market_quote", dsml_parameter("ticker", "x" * 100)) + dsml_invoke("market_kline")
    provider, _, _ = source(
        [start() + dsml_text_block((text,)) + stop()],
        limits=P.ProviderLimits(max_blocks=max_blocks, max_tool_json_bytes=max_bytes),
    )
    with pytest.raises(P.ProviderError, match=f"^{code}$"):
        await collect(provider)


def tool_stream(terminal=True, arguments='{"company":"中文","limit":2}'):
    data = start() + frame(
        "content_block_start",
        index=0,
        content_block={"type": "tool_use", "id": "call1", "name": "research_read", "input": {}},
    )
    for piece in (arguments[:8], arguments[8:]):
        data += frame(
            "content_block_delta", index=0, delta={"type": "input_json_delta", "partial_json": piece}
        )
    data += frame("content_block_stop", index=0)
    return data + stop("tool_use") if terminal else data


async def test_fragmented_tool_json_emitted_only_after_closed_terminal():
    provider, wire, _ = source([tool_stream()])
    events = []
    async for event in provider.stream(
        [{"role": "user", "content": "hi"}],
        system="",
        tools=[],
        model_cfg=config(),
        max_tokens=20,
        timeout_seconds=5,
    ):
        if event["type"] in {"tool_call", "done"}:
            assert wire.closed
        events.append(event)
    assert [e for e in events if e["type"] == "tool_call"] == [
        {
            "type": "tool_call",
            "id": "call1",
            "name": "research_read",
            "arguments": {"company": "中文", "limit": 2},
        }
    ]
    assert events[-1]["content"].continuation()[0]["input"]["limit"] == 2


async def test_truncated_stream_never_exposes_executable_tool_call():
    provider, wire, _ = source([tool_stream(terminal=False)])
    events = []
    with pytest.raises(P.ProviderError, match="^provider_stream_truncated$"):
        async for event in provider.stream(
            [{"role": "user", "content": "hi"}],
            system="",
            tools=[],
            model_cfg=config(),
            max_tokens=20,
            timeout_seconds=5,
        ):
            events.append(event)
    assert not any(e["type"] in {"tool_call", "done"} for e in events)
    assert wire.closed


@pytest.mark.parametrize("arguments", ['{"incomplete":', '{"x":1,"x":2}', "[1,2]"])
async def test_unparsable_tool_json_degrades_to_one_error_call(arguments):
    # Production run 1f70e9239401829679ecaae59c37bad8 ran out of output budget in
    # the middle of a claim-pass tool-argument JSON. The unparsable call must
    # reach the runtime as one is_error tool result so the run can still write its
    # report, instead of failing as a protocol error before any claim is recorded.
    provider, wire, _ = source([tool_stream(arguments=arguments)])
    events = await collect(provider)

    assert [e for e in events if e["type"] == "tool_call"] == [
        {
            "type": "tool_call",
            "id": "call1",
            "name": "research_read",
            "arguments": None,
            "arguments_invalid": True,
        }
    ]
    assert events[-1]["type"] == "done" and events[-1]["stop_reason"] == "tool_use"
    # The closed block stays protocol-valid for the assistant continuation.
    assert events[-1]["content"].continuation()[0]["input"] == {}
    assert wire.closed


async def test_output_budget_cut_after_unparsable_tool_json_still_closes_the_turn():
    data = tool_stream(terminal=False, arguments='{"incomplete":') + stop("max_tokens")
    provider, wire, _ = source([data])
    events = await collect(provider)

    assert [e["type"] for e in events if e["type"] in {"tool_call", "done"}] == ["tool_call", "done"]
    assert [e["name"] for e in events if e["type"] == "tool_call"] == ["research_read"]
    assert events[-1]["stop_reason"] == "tool_use"
    assert wire.closed


async def test_output_budget_cut_after_valid_tool_use_closes_as_tool_turn():
    data = tool_stream(terminal=False, arguments='{"company":"工业富联"}') + stop("max_tokens")
    provider, wire, _ = source([data])
    events = await collect(provider)

    calls = [e for e in events if e["type"] == "tool_call"]
    assert len(calls) == 1 and calls[0]["arguments"] == {"company": "工业富联"}
    assert events[-1]["type"] == "done" and events[-1]["stop_reason"] == "tool_use"
    assert wire.closed


async def test_output_budget_cut_while_block_still_open_recovers_cleanly():
    # Provider truncates mid-thinking or mid-tool_use and jumps straight to message_delta(max_tokens)
    data = (
        start()
        + frame("content_block_start", index=0, content_block={"type": "thinking", "thinking": ""})
        + frame("content_block_delta", index=0, delta={"type": "thinking_delta", "thinking": "截断思考"})
        + stop("max_tokens")
    )
    provider, wire, _ = source([data])
    events = await collect(provider)
    assert events[-1]["type"] == "done" and events[-1]["stop_reason"] == "max_tokens"
    assert events[-1]["content"].continuation()[0]["thinking"] == "截断思考"
    assert wire.closed

    tool_open = (
        start()
        + frame(
            "content_block_start",
            index=0,
            content_block={"type": "tool_use", "id": "call_cut", "name": "source_find", "input": {}},
        )
        + frame(
            "content_block_delta", index=0, delta={"type": "input_json_delta", "partial_json": '{"q":"cut'}
        )
        + stop("max_tokens")
    )
    provider2, wire2, _ = source([tool_open])
    events2 = await collect(provider2)
    calls2 = [e for e in events2 if e["type"] == "tool_call"]
    assert len(calls2) == 1 and calls2[0]["arguments_invalid"] is True
    assert events2[-1]["type"] == "done" and events2[-1]["stop_reason"] == "tool_use"
    assert wire2.closed


async def test_server_web_search_blocks_preserve_actual_urls_and_tool_configuration():
    use = {
        "type": "server_tool_use",
        "id": "server1",
        "name": "web_search",
        "input": {"query": "site:sse.com.cn"},
    }
    result = {
        "type": "web_search_tool_result",
        "tool_use_id": "server1",
        "content": [
            {"type": "web_search_result", "url": "https://www.sse.com.cn/disclosure/example", "title": "线索"}
        ],
    }
    data = start()
    for index, block in enumerate((use, result)):
        data += frame("content_block_start", index=index, content_block=block)
        data += frame("content_block_stop", index=index)
    data += stop()
    provider, wire, requests = source([data])
    tools = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}]
    events = await collect(provider, tools=tools)
    assert [e["block"] for e in events if e["type"].startswith("server_tool")] == [use, result]
    assert json.loads(requests[0].content)["tools"] == tools and wire.closed


async def test_reasoning_and_opaque_only_in_ram_not_serialized_or_emitted():
    data = start()
    blocks = [
        {"type": "thinking", "thinking": "", "signature": ""},
        {"type": "future_private_block", "data": "opaque-private-fixture"},
        {"type": "text", "text": "公开结论"},
    ]
    for index, block in enumerate(blocks):
        data += frame("content_block_start", index=index, content_block=block)
        if index == 0:
            data += frame(
                "content_block_delta",
                index=0,
                delta={"type": "thinking_delta", "thinking": "private-reasoning-fixture"},
            )
            data += frame(
                "content_block_delta",
                index=0,
                delta={"type": "signature_delta", "signature": "opaque-signature"},
            )
        data += frame("content_block_stop", index=index)
    provider, _, _ = source([data + stop()])
    events = await collect(provider)
    serialized = json.dumps(events)
    assert "private-reasoning-fixture" not in serialized and "opaque-private-fixture" not in serialized
    assert "private-reasoning-fixture" not in repr(events)
    full = events[-1]["content"].continuation()
    assert full[0] == {
        "type": "thinking",
        "thinking": "private-reasoning-fixture",
        "signature": "opaque-signature",
    }
    assert full[1] == blocks[1]
    full[0]["thinking"] = "mutated"
    assert events[-1]["content"].continuation()[0]["thinking"] == "private-reasoning-fixture"


async def test_private_vendor_fields_on_public_blocks_are_not_serialized():
    block = {"type": "text", "text": "answer", "reasoning_content": "vendor-private-reasoning"}
    data = start() + frame("content_block_start", index=0, content_block=block)
    data += frame("content_block_stop", index=0) + stop()
    provider, _, _ = source([data])
    events = await collect(provider)
    assert "vendor-private-reasoning" not in json.dumps(events)
    assert events[-1]["content"].continuation() == [block]


async def test_module_entry_closes_inner_transport_on_explicit_close(monkeypatch):
    provider, wire, _ = source(Chunks([start()], wait_after=asyncio.Event()))
    monkeypatch.setattr(P, "AnthropicMessagesProvider", lambda: provider)
    iterator = P.stream(
        [{"role": "user", "content": "hi"}],
        system="",
        tools=[],
        model_cfg=config(),
        max_tokens=1,
        timeout_seconds=1,
    )
    assert (await anext(iterator))["type"] == "usage"
    await iterator.aclose()
    assert wire.closed


@pytest.mark.parametrize(
    "url",
    [
        "http://api.deepseek.com/anthropic",
        "https://api.deepseek.com.evil/anthropic",
        "https://user:secret@api.deepseek.com/anthropic",
        "https://api.deepseek.com:443/anthropic",
        "https://api.deepseek.com/anthropic?key=secret",
        "https://api.deepseek.com/anthropic#x",
        "https://api.minimax.io/anthropic",
        "https://127.0.0.1/anthropic",
        "https://example.org/messages",
    ],
)
async def test_nonconfigured_origins_or_paths_rejected_before_transport(url):
    provider, _, requests = source([text_stream()])
    with pytest.raises(P.ProviderError, match="^provider_configuration_error$"):
        await collect(provider, model_cfg=config(url))
    assert requests == []


@pytest.mark.parametrize(
    "status,code",
    [
        (401, "provider_auth_error"),
        (403, "provider_auth_error"),
        (429, "provider_rate_limited"),
        (400, "provider_http_error"),
        (500, "provider_http_error"),
        (302, "provider_http_error"),
    ],
)
async def test_http_error_body_never_read_echoed_or_retried(status, code):
    provider, wire, requests = source(
        [b"secret-fixture-error-body-key"],
        status=status,
        headers={"location": "https://attacker.invalid/secret"},
    )
    with pytest.raises(P.ProviderError) as caught:
        await collect(provider)
    assert str(caught.value) == code and "secret" not in repr(caught.value)
    assert caught.value.diagnostic == {"http_status": status}
    assert wire.reads == 0 and wire.closed and len(requests) == 1


@pytest.mark.parametrize(
    "base",
    [
        "https://api.minimax.cn/anthropic/v1",
        "https://api.minimax.io/anthropic/v1",
        "https://api.minimaxi.com/anthropic/v1",
    ],
)
@pytest.mark.parametrize(
    "envelope,expected",
    [
        ({"error": {"message": "synthetic-sensitive-message (2061)", "type": "bad_request_error"}}, 2061),
        ({"base_resp": {"status_code": 2013, "status_msg": "synthetic-sensitive-message"}}, 2013),
        (
            {"error": {"code": 2067, "message": "synthetic-sensitive-message", "headers": {"key": "secret"}}},
            2067,
        ),
        ({"error": {"code": "2061", "message": "synthetic-sensitive-message"}}, None),
        ({"error": {"code": True}}, None),
        ({"error": {"code": 999999}}, None),
        ({"error": {"code": 2061}, "base_resp": {"status_code": 2013}}, None),
    ],
)
async def test_minimax_error_exports_only_bounded_known_numeric_diagnostics(base, envelope, expected):
    provider, wire, requests = source(
        [json.dumps(envelope).encode()],
        status=400,
        headers={"content-type": "application/json; charset=utf-8"},
    )
    with pytest.raises(P.ProviderError) as caught:
        await collect(provider, model_cfg=config(base))
    diagnostic = {"http_status": 400}
    if expected is not None:
        diagnostic["provider_status"] = expected
    assert caught.value.diagnostic == diagnostic
    assert str(caught.value) == "provider_http_error"
    assert "sensitive" not in repr(caught.value) and "secret" not in json.dumps(caught.value.diagnostic)
    assert wire.closed and len(requests) == 1


@pytest.mark.parametrize(
    "chunks",
    [
        [b'{"error":{"code":2061,"code":2013}}'],
        [b'{"error":{"code":NaN}}'],
        [b"not-json-secret"],
        [b'{"error":{"message":"' + b"x" * 20000],
    ],
)
async def test_minimax_malformed_diagnostic_preserves_original_failure_without_retry(chunks):
    provider, wire, requests = source(chunks, status=400, headers={"content-type": "application/json"})
    with pytest.raises(P.ProviderError, match="^provider_http_error$") as caught:
        await collect(provider, model_cfg=config("https://api.minimaxi.com/anthropic/v1"))
    assert caught.value.diagnostic == {"http_status": 400}
    assert wire.closed and len(requests) == 1


async def test_current_minimax_billing_error_does_not_retry_or_switch_endpoint():
    base = "https://api.minimax.cn/anthropic/v1"
    provider, wire, requests = source(
        [b'{"base_resp":{"status_code":1008}}'],
        status=402,
        headers={"content-type": "application/json"},
    )
    with pytest.raises(P.ProviderError, match="^provider_http_error$") as caught:
        await collect(provider, model_cfg={**config(base), "model": "MiniMax-M3"})
    assert caught.value.diagnostic == {"http_status": 402, "provider_status": 1008}
    assert wire.closed and len(requests) == 1
    assert str(requests[0].url) == base + "/messages"


async def test_minimax_error_diagnostic_cannot_wait_past_the_original_call_deadline():
    provider, wire, requests = source(
        Chunks([b'{"error":'], wait_after=asyncio.Event()),
        status=400,
        headers={"content-type": "application/json"},
    )
    with pytest.raises(P.ProviderError, match="^provider_http_error$") as caught:
        await asyncio.wait_for(
            collect(
                provider, model_cfg=config("https://api.minimaxi.com/anthropic/v1"), timeout_seconds=0.05
            ),
            0.5,
        )
    assert caught.value.diagnostic == {"http_status": 400}
    assert wire.closed and len(requests) == 1


@pytest.mark.parametrize(
    "data,code",
    [
        (start() + frame("error", error={"message": "secret-in-upstream-error"}), "provider_upstream_error"),
        (start() + b"data: not-json-secret\n\n", "provider_protocol_error"),
        (start() + frame("message_stop"), "provider_protocol_error"),
        (start() + b'event: wrong\ndata: {"type":"message_stop"}\n\n', "provider_protocol_error"),
        (start() + b'data: {"type":"ping","type":"error"}\n\n', "provider_protocol_error"),
        (start() + b"data: " + '{"type":"ping"}'.encode("utf-16") + b"\n\n", "provider_protocol_error"),
        (start(), "provider_stream_truncated"),
        # Server tool inputs stay strict: the runtime cannot answer an unparsable
        # server call with a tool_result.
        (
            start()
            + frame(
                "content_block_start",
                index=0,
                content_block={
                    "type": "server_tool_use",
                    "id": "server1",
                    "name": "web_search",
                    "input": {},
                },
            )
            + frame(
                "content_block_delta",
                index=0,
                delta={"type": "input_json_delta", "partial_json": '{"query":'},
            )
            + frame("content_block_stop", index=0)
            + stop("tool_use"),
            "provider_protocol_error",
        ),
        # A complete tool call closed with end_turn (not tool_use or max_tokens
        # truncation) stays a protocol error.
        (tool_stream(terminal=False) + stop("end_turn"), "provider_protocol_error"),
    ],
)
async def test_malformed_or_upstream_errors_have_only_sanitized_codes(data, code):
    provider, wire, _ = source([data])
    with pytest.raises(P.ProviderError) as caught:
        await collect(provider)
    assert str(caught.value) == code and "secret" not in str(caught.value)
    assert wire.closed


@pytest.mark.parametrize(
    "limits,data,code",
    [
        (P.ProviderLimits(max_event_bytes=40), text_stream(), "provider_event_too_large"),
        (P.ProviderLimits(max_response_bytes=50), text_stream(), "provider_response_too_large"),
        (P.ProviderLimits(max_tool_json_bytes=8), tool_stream(), "provider_tool_json_too_large"),
        (P.ProviderLimits(max_events=1), text_stream(), "provider_response_too_large"),
        (P.ProviderLimits(max_request_bytes=10), text_stream(), "provider_input_error"),
    ],
)
async def test_byte_and_event_bounds(limits, data, code):
    provider, wire, requests = source([data], limits=limits)
    with pytest.raises(P.ProviderError, match="^" + code + "$"):
        await collect(provider)
    assert wire.closed if requests else not requests


@pytest.mark.parametrize(
    "content",
    [
        # Production run e09527c7 appended the wrap-up note as a bare dict; the
        # Messages API answered 422 and the claim pass was lost upstream.
        {"type": "text", "text": "bare dict content"},
        [],
        ["plain string block"],
        [{"text": "missing type"}],
        [{"type": "text", "text": 1}],
        [
            {
                "type": "tool_use",
                "id": "call-1",
                "name": "research_read",
                "input": "not-a-dict",
            }
        ],
        [{"type": "tool_use", "id": "call-1", "name": "research_read"}],
        [{"type": "tool_result"}],
    ],
)
async def test_invalid_message_content_fails_locally_without_transport(content):
    provider, wire, requests = source([text_stream()])
    with pytest.raises(P.ProviderError, match="^provider_input_error$"):
        await collect(provider, messages=[{"role": "user", "content": content}])
    # The request body never reaches the transport, so it cannot burn a call on
    # an upstream 422.
    assert requests == [] and not wire.closed


async def test_valid_block_content_reaches_the_transport_unchanged():
    provider, wire, requests = source([text_stream()])
    messages = [
        {"role": "user", "content": "合成研究问题"},
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "合成私有推理"},
                {"type": "text", "text": "收尾报告前半段"},
                {"type": "tool_use", "id": "call-1", "name": "research_read", "input": {"path": "账本"}},
            ],
        },
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "call-1", "content": "合成结果", "is_error": False},
                {"type": "text", "text": "上下文即将用尽"},
            ],
        },
    ]
    events = await collect(provider, messages=messages)
    assert json.loads(requests[0].content)["messages"] == messages
    assert events[-1]["content"] == [{"type": "text", "text": "hello"}]


async def test_timeout_and_task_cancellation_close_stream_without_retry():
    provider, wire, requests = source(Chunks([], wait_after=asyncio.Event()))
    with pytest.raises(P.ProviderError, match="^provider_timeout$"):
        await collect(provider, timeout_seconds=0.01)
    assert wire.closed and len(requests) == 1
    provider, wire, requests = source(Chunks([], wait_after=asyncio.Event()))
    task = asyncio.create_task(collect(provider))
    await wire.waiting.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert wire.closed and len(requests) == 1


async def test_multiline_data_crlf_bom_ping_and_unknown_top_level_events():
    data = b"\xef\xbb\xbf: keepalive\r\n\r\n" + start()
    data += frame("new_provider_metadata", metadata={"do_not_emit": "private"})
    data += b'event: ping\r\ndata: {"type":\r\ndata: "ping"}\r\n\r\n'
    data += frame("content_block_start", index=0, content_block={"type": "text", "text": "ok"})
    data += frame("content_block_stop", index=0) + stop()
    provider, _, _ = source([data[i : i + 3] for i in range(0, len(data), 3)])
    events = await collect(provider)
    assert events[-1]["content"] == [{"type": "text", "text": "ok"}]
    assert "do_not_emit" not in json.dumps(events)
