"""Exercise the native provider, tool dispatcher and evidence ledger together."""

import json

import httpx
from test_native_agent_provider import frame, start, stop, text_stream
from test_native_runtime_continuation import done, events, execute
from test_native_runtime_continuation import engine as engine

from server import market_thermometer
from server.agent import runtime, store
from server.agent.provider import AnthropicMessagesProvider
from server.database import get_db
from server.research import ledger


async def test_deep_ashare_report_runs_recovered_dsml_claim_pass_and_passes_evidence_gate(
    engine, monkeypatch
):
    day = "2026-05-18"
    source = "https://qt.gtimg.cn/q=sh601689"
    question = "机器人概念的强势票"
    report = "拓普集团收于 46.56 元，成交额 35.2 亿元，列入机器人概念强势观察名单。"
    claim_rows = [
        {
            "kind": "fact",
            "entities": ["拓普集团"],
            "statement": "拓普集团行情快照收盘价为 46.56 元。",
            "metric": "收盘价",
            "value": "46.56",
            "unit": "元",
            "currency": "CNY",
            "period": day,
            "source": "腾讯行情",
            "published_at": day,
        },
        {
            "kind": "fact",
            "entities": ["拓普集团"],
            "statement": "拓普集团行情快照成交额为 35.2 亿元。",
            "metric": "成交额",
            "value": "35.2",
            "unit": "亿元",
            "currency": "CNY",
            "period": day,
            "source": "腾讯行情",
            "published_at": day,
        },
    ]

    async def observations(symbols):
        assert symbols == ["601689"]
        return [
            {
                "symbol": "601689",
                "name": "拓普集团",
                "status": "available",
                "price": 46.56,
                "change_pct": 3.65,
                "volume": 76182100,
                "turnover_yi": 35.2,
                "ma20": 43.78,
                "source_url": source,
                "data_as_of": f"{day}T15:00:00+08:00",
            }
        ]

    engine.run = store.create_run(
        engine.user,
        engine.conv,
        question,
        "synthetic-model",
        "research",
        page_context={"response_mode": "deep"},
    )
    engine.service.limits = runtime.Limits(model_calls=3)
    monkeypatch.setattr(market_thermometer, "fetch_symbol_observations", observations)

    research_turn = (
        start()
        + frame(
            "content_block_start",
            index=0,
            content_block={
                "type": "tool_use",
                "id": "ashare-screen",
                "name": "ashare_observations",
                "input": {"symbols": ["601689"]},
            },
        )
        + frame("content_block_stop", index=0)
        + stop("tool_use")
    )
    raw_claims = (
        '< | DSML | calls>\n< | DSML | invoke name="research_record_claims">\n'
        '< | DSML | parameter name="claims" string="false">'
        + json.dumps(claim_rows, ensure_ascii=False)
        + "</ | DSML | parameter>\n</ | DSML | invoke>\n</ | DSML | calls>"
    )
    claim_turn = (
        start()
        + frame("content_block_start", index=0, content_block={"type": "text", "text": ""})
        + b"".join(
            frame("content_block_delta", index=0, delta={"type": "text_delta", "text": raw_claims[i : i + 3]})
            for i in range(0, len(raw_claims), 3)
        )
        + frame("content_block_stop", index=0)
        + stop("end_turn")
    )

    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        body = [research_turn, claim_turn, text_stream(report)][len(requests) - 1]
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    adapter = AnthropicMessagesProvider(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(runtime, "model_stream", adapter.stream)
    outcome = await execute(engine)

    assert len(requests) == 3
    assert question == requests[0]["messages"][-1]["content"]
    assert "ashare_observations" in [spec["name"] for spec in requests[0]["tools"]]
    assert [spec["name"] for spec in requests[1]["tools"]] == ["research_record_claims"]
    assert requests[2]["tools"] == []
    assert "禁止输出任何工具调用标签" in requests[2]["system"]
    snapshot = json.loads(requests[1]["messages"][-1]["content"][0]["content"])["data_snapshot"]
    assert snapshot["original_obtained"] is True
    assert snapshot["data_period"] == day
    recovered = requests[2]["messages"][-2]["content"]
    assert len(recovered) == 1
    assert recovered[0]["name"] == "research_record_claims"
    assert recovered[0]["input"] == {"claims": claim_rows}
    returned = requests[2]["messages"][-1]["content"][0]
    assert returned["tool_use_id"] == recovered[0]["id"]
    assert returned["is_error"] is False
    assert json.loads(returned["content"])["ok"] is True

    assert outcome.status == "completed" and outcome.error_code is None
    assert outcome.text == report
    run_id = engine.run["run_id"]
    saved = ledger.read_research_run(engine.user, run_id)
    assert len(saved["documents"]) == 1
    document = saved["documents"][0]
    assert document["document_id"] == snapshot["document_id"]
    assert document["source_kind"] == "market_data_snapshot"
    assert document["original_obtained"] is True
    assert "46.56" in saved["passages"][0]["excerpt"]
    assert "35.2" in saved["passages"][0]["excerpt"]
    saved_claims = {row["statement"]: row for row in saved["claims"]}
    for row in claim_rows:
        assert saved_claims[row["statement"]]["source_locator"] == {
            "document_id": document["document_id"],
            "page": 1,
        }
    revision = saved["report_revisions"][0]
    assert revision["acceptance_status"] in {"completed", "partial"}
    assert report in revision["narrative"]

    with get_db() as db:
        saved_message = db.execute("SELECT content FROM messages WHERE id=?", [outcome.message_id]).fetchone()
        (event,) = db.execute("SELECT kind, message, occurrences FROM diagnostic_events").fetchall()
    assert tuple(event) == ("agent_quality_friction", "Agent friction: dsml_tool_recovered", 1)
    assert saved_message[0] == outcome.message_payload
    assert json.loads(saved_message[0])["report_status"] == revision["acceptance_status"]
    assert "DSML" not in saved_message[0]
    assert "DSML" not in json.dumps(revision, ensure_ascii=False)
    emitted_text = [event["ui"]["text"] for event in events(engine) if event["type"] == "text_delta"]
    assert "".join(emitted_text) == report


async def test_runtime_cleans_stray_dsml_even_if_adapter_emits_raw_text(engine, monkeypatch):
    async def script(messages, **kwargs):
        yield {"type": "text_delta", "text": "已公开。< | DS"}
        yield {"type": "text_delta", "text": "ML | calls>" + " private data" * 40}
        yield {"type": "text_delta", "text": "</ | DSML | calls>继续公开。"}
        yield done()

    monkeypatch.setattr(runtime, "model_stream", script)
    outcome = await execute(engine)

    assert outcome.text == "已公开。继续公开。"
    emitted_text = [event["ui"]["text"] for event in events(engine) if event["type"] == "text_delta"]
    assert "".join(emitted_text) == outcome.text
