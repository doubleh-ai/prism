"""Discover and execute workbench actions through the owned Native Agent stream."""

import asyncio
import json
from dataclasses import replace
from html import escape

import pandas as pd
import pytest
from pydantic import BaseModel, ConfigDict, Field

from server import capabilities
from server.agent import runtime, store
from server.agent.tools import NativeTools
from server.database import get_db
from server.indicators import router as indicators
from server.indicators import scanner, translator
from server.indicators.dsl import evaluate, validate
from server.indicators.models import IndicatorCreate, TranslateRequest
from server.platform_guide import lookup_platform_guide
from server.research import create_research_run, read_research_run
from server.research_context import EvidenceTracker, build_research_context
from server.watchlist import get_watchlist
from server.work_lifecycle import Manager
from server.workbench_actions import (
    WORKBENCH_ACTIONS,
    AddWatchlistParams,
    FocusTickerParams,
    ScanParams,
    WorkbenchActionError,
    WorkbenchActionSpec,
    execute_workbench_action,
)


def _manual_actions(topic, query=""):
    return {
        action["action_id"]: action
        for chapter in lookup_platform_guide(topic, query)["chapters"]
        for action in chapter["available_actions"]
    }


async def test_manual_and_universal_tool_discover_new_registration(monkeypatch, test_user):
    class Params(BaseModel):
        model_config = ConfigDict(extra="forbid")
        symbol: str = Field(default="000001", pattern=r"^[0-9]{6}$")

    action_id = "fixture.inspect"
    username = test_user["username"]
    calls = []

    async def inspect(context, params, *, emit_intent=None):
        calls.append((context["username"], params.symbol))
        return {
            "ui_intent": {
                "protocol": "prism.ui_intent.v1",
                "action_id": action_id,
                "label": "已打开合成行情",
                "view": "market",
                "params": {"ticker": params.symbol},
                "focus_id": params.symbol,
            }
        }

    spec = WorkbenchActionSpec(
        action_id=action_id,
        topic="market_kline",
        label="打开合成行情",
        summary="查看合成行情",
        schema=Params,
        example_params={"symbol": "000001"},
        handler=inspect,
    )
    monkeypatch.setitem(WORKBENCH_ACTIONS, action_id, spec)
    for topic in ("copilot_actions", "all"):
        actions = _manual_actions(topic)
        assert set(actions) == set(WORKBENCH_ACTIONS)
        for key, registered in WORKBENCH_ACTIONS.items():
            assert actions[key]["params_schema"] == registered.schema.model_json_schema()
    assert _manual_actions("market_kline")[action_id]["example_params"] == spec.example_params
    assert action_id in _manual_actions("", action_id)

    conv_id, run_id = "action-owned", "action-synthetic"
    with get_db() as db:
        db.execute("INSERT INTO conversations(id,username) VALUES(?,?)", [conv_id, username])
    create_research_run(username, conv_id, "合成行情", build_research_context(run_id=run_id))
    manager = Manager(max_workers=2)
    lease = manager.admit("agent", persist_required=False)
    events = []
    try:
        with capabilities.native_run_context(username, conv_id, run_id, parent_lease=lease) as context:
            tools = NativeTools(context, lease, EvidenceTracker(run_id), emit_intent=events.append)
            definition = next(tool for tool in tools.definitions() if tool["name"] == "workbench_action")
            assert action_id in definition["input_schema"]["properties"]["action_id"]["description"]
            assert definition["input_schema"]["required"] == ["action_id"]
            manual = await tools.execute("platform_guide", {"topic": "copilot_actions"}, "manual")
            chapter = manual["data"]["chapters"][0]
            assert any("慢速演示" in detail and "极速直达" in detail for detail in chapter["details"])
            assert {
                action["action_id"]: action["params_schema"] for action in chapter["available_actions"]
            } == {key: registered.schema.model_json_schema() for key, registered in WORKBENCH_ACTIONS.items()}
            invalid = {"action_id": action_id, "params": {"symbol": "000001", "extra": True}}
            bad = await tools.execute("workbench_action", invalid, "invalid")
            assert bad["error"]["kind"] == "pydantic"
            assert bad["error"]["details"][0]["type"] == "extra_forbidden"
            for index, invalid in enumerate(
                ({}, {"action_id": "  "}, {"action_id": action_id, "params": []})
            ):
                bad = await tools.execute("workbench_action", invalid, f"invalid-{index}")
                assert bad["error"]["code"] == "invalid_arguments"
            assert not calls and not events
            args = {"action_id": f" {action_id} ", "params": spec.example_params}
            result = await tools.execute("workbench_action", args, "valid")
            assert result["ok"] and events == [result["data"]["ui_intent"]]
            assert await tools.execute("workbench_action", args, "valid") == result
            assert calls == [(username, "000001")] and len(events) == 1
            for index, optional in enumerate(({}, {"params": None})):
                args = {"action_id": action_id, **optional}
                result = await tools.execute("workbench_action", args, f"optional-{index}")
                assert result["ok"] and events[-1] == result["data"]["ui_intent"]
            assert calls == [(username, "000001")] * 3 and len(events) == 3
    finally:
        lease.release()
        manager._pool.shutdown(wait=True, cancel_futures=False)


def test_scan_params_accept_named_tickers_and_explicit_scope():
    args = {
        "indicator_id": "sample",
        "universe": "custom",
        "tickers": ["600895(张江高科)"],
        "boards": ["main"],
        "markets": ["SH"],
        "min_turnover": 100000,
        "wait_seconds": 2,
    }
    params = ScanParams.model_validate(args, strict=True)
    assert params.indicator_ids == ["sample"]
    assert params.tickers == ["600895"]
    assert params.boards == ["main"]
    assert params.markets == ["SH"]
    assert type(params.min_turnover) is float and params.min_turnover == 100000
    assert type(params.wait_seconds) is float and params.wait_seconds == 2
    assert args["indicator_id"] == "sample" and args["tickers"] == ["600895(张江高科)"]


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        (
            {
                "trigger_window": None,
                "min_turnover": None,
                "wait_seconds": None,
                "exclude_st": None,
                "universe": None,
                "candidate_label": None,
                "period": None,
            },
            (3, 0, 8.0, True),
        ),
        (
            {
                "trigger_window": "5",
                "min_turnover": "10000000",
                "wait_seconds": "6.5",
                "exclude_st": " FALSE ",
            },
            (5, 10000000.0, 6.5, False),
        ),
        ({"trigger_window": 3.0, "exclude_st": "TrUe"}, (3, 0, 8.0, True)),
    ],
)
async def test_scan_action_accepts_null_defaults_and_numeric_strings(
    monkeypatch, test_user, arguments, expected
):
    action_id = "screener.scan"
    spec = WORKBENCH_ACTIONS[action_id]

    async def capture(_context, params, *, emit_intent=None):
        assert (
            params.trigger_window,
            params.min_turnover,
            params.wait_seconds,
            params.exclude_st,
        ) == expected
        assert type(params.trigger_window) is int
        assert type(params.exclude_st) is bool
        assert type(params.wait_seconds) is float
        if isinstance(arguments.get("min_turnover"), str):
            assert type(params.min_turnover) is float
        assert (params.universe, params.candidate_label, params.period) == ("market", "", "1d")
        return params.model_dump(exclude_unset=True)

    monkeypatch.setitem(WORKBENCH_ACTIONS, action_id, replace(spec, handler=capture))
    nullable = {"tickers": None, "boards": None, "markets": None}
    request = {"indicator_ids": ["sample"], **nullable, **arguments}
    result = await execute_workbench_action({"username": test_user["username"]}, action_id, request)
    assert result["indicator_ids"] == ["sample"]
    assert {field: result[field] for field in nullable} == nullable
    assert request == {"indicator_ids": ["sample"], **nullable, **arguments}


@pytest.mark.parametrize(
    "invalid",
    [
        {"indicator_ids": None},
        {"unknown": None},
        {"trigger_window": 3.5},
        {"trigger_window": True},
        {"trigger_window": "3.0"},
        {"trigger_window": "9" * 5000},
        {"min_turnover": True},
        {"wait_seconds": True},
        {"wait_seconds": "abc"},
        {"wait_seconds": "1e1"},
        {"wait_seconds": "9" * 500},
        {"min_turnover": 10**500},
        {"exclude_st": "1"},
        {"boards": ["unknown"]},
        {"markets": ["sh"]},
        {"tickers": [600895]},
    ],
    ids=lambda invalid: next(iter(invalid)),
)
async def test_scan_action_preserves_strict_validation(invalid):
    with pytest.raises(WorkbenchActionError) as error:
        await execute_workbench_action(
            {"username": "fixture"}, "screener.scan", {"indicator_ids": ["sample"], **invalid}
        )
    assert error.value.code == "invalid_arguments"
    assert error.value.details[0]["loc"][0] == next(iter(invalid))


def test_focus_and_watchlist_params_normalize_ticker_tokens():
    focus = FocusTickerParams.model_validate({"ticker": " sh_600895（张江高科） "}, strict=True)
    assert focus.ticker == "600895"
    single = AddWatchlistParams.model_validate({"ticker": "BJ-830799（合成证券）"}, strict=True)
    assert single.tickers == ["830799"]
    multiple = AddWatchlistParams.model_validate({"tickers": ["sh.600895", "SZ000001"]}, strict=True)
    assert multiple.tickers == ["600895", "000001"]


async def test_actions_respect_indicator_ownership_and_add_watchlist_idempotently(test_user, monkeypatch):
    with get_db() as db:
        db.execute("INSERT INTO users(username,password_hash) VALUES('peer','synthetic')")
    indicator = indicators.create_owned_indicator(
        "peer", IndicatorCreate(name="合成均线", kind="plot", dsl={"ma": 20})
    )
    username = test_user["username"]
    context = {"username": username}
    for action, params in (
        ("market.focus_ticker", {"ticker": "000001", "indicator_id": indicator["id"]}),
        ("screener.scan", {"indicator_ids": [indicator["id"]]}),
    ):
        with pytest.raises(WorkbenchActionError) as error:
            await execute_workbench_action(context, action, params)
        assert error.value.code == "not_found"

    monkeypatch.setattr(scanner, "reference_names", lambda tickers: {"000001": "合成证券"})
    args = {"tickers": ["000001", "000001"]}
    result = await execute_workbench_action(context, "watchlist.add", {"ticker": "SZ000001(合成证券)"})
    assert result["added"] == [{"ticker": "000001", "name": "合成证券"}]
    assert result["ui_intent"]["params"]["reload_watchlist"] is True
    assert result["ui_intent"]["change_kind"] == "write"
    assert result["ui_intent"]["summary"] == "新增 1 只自选：合成证券(000001)"
    repeated = await execute_workbench_action(context, "watchlist.add", args)
    assert repeated["added"] == []
    assert repeated["ui_intent"]["change_kind"] == "write"
    assert repeated["ui_intent"]["summary"] == "标的已在自选池中，未重复写入"
    assert [row["ticker"] for row in get_watchlist(username)] == ["000001"]
    assert not get_watchlist("peer")


async def test_navigation_intent_describes_destination(test_user):
    result = await execute_workbench_action(
        {"username": test_user["username"]},
        "workspace.navigate",
        {"view": "futures", "tab": "global", "symbol": "HF_CL"},
    )
    assert result["ui_intent"]["change_kind"] == "navigate"
    assert result["ui_intent"]["summary"] == "切换工作区：期货工作区 · 子面板：global · 标的：HF_CL"
    defaulted = await execute_workbench_action(
        {"username": test_user["username"]},
        "workspace.navigate",
        {"view": "futures", "tab": None, "symbol": None},
    )
    assert defaulted["ui_intent"]["params"] == {"tab": "", "symbol": ""}


async def test_watchlist_receipt_keeps_sample_codes_with_long_names(test_user, monkeypatch):
    tickers = [f"{value:06d}" for value in range(1, 6)]
    monkeypatch.setattr(
        scanner, "reference_names", lambda codes: {code: "合成证券名称" * 13 for code in codes}
    )
    result = await execute_workbench_action(
        {"username": test_user["username"]}, "watchlist.add", {"tickers": tickers}
    )
    intent = result["ui_intent"]
    summary = intent["summary"]
    assert intent["params"]["added_tickers"] == tickers
    assert len(summary) <= 160 and summary.endswith(" 等")
    assert all(f"({ticker})" in summary for ticker in tickers[:4])


_BREAKOUT_FORMULA = """{ 指标名称：定妖起爆 }
{ 适用周期：日线；适用范围：沪深主板 }
{ 第一步：定义高位脉冲非涨停试盘线 }
试盘线:=
VOL>2*REF(MA(VOL,20),2) AND
HIGH=HHV(HIGH,30) AND
VOL>3*REF(VOL,1) AND
CLOSE>OPEN AND
CLOSE<ZTPRICE(REF(CLOSE,1),0.1);
{ 第二步：锁定试盘日收盘基准线 }
生命线:=
REF(CLOSE,BARSLAST(试盘线));
{ 第三步：定妖起爆 }
定妖起爆:
REF(COUNT(试盘线,20)>0,1) AND
CLOSE>OPEN AND
CLOSE=HHV(CLOSE,BARSLAST(试盘线)) AND
CLOSE>生命线 AND
REF(CLOSE,1)<=生命线 AND
IF(CODELIKE('688'),0,1) AND
IF(CODELIKE('30'),0,1) AND
IF(CODELIKE('83'),0,1);"""


@pytest.mark.parametrize("escaped", [False, True])
async def test_tongdaxin_breakout_creates_evaluates_and_scans(escaped, client, auth_cookies, monkeypatch):
    formula = _BREAKOUT_FORMULA
    if escaped:
        comment = "{ 导入说明\n" + "日线历史观测\n" * 120 + "}\n"
        formula = f"```pascal\n{escape(comment + formula)}\n```"
        assert 1000 < len(formula) <= 4000

    draft = translator.translate(TranslateRequest(input=formula).input)
    assert (draft["name"], draft["kind"], draft["source"]) == ("定妖起爆", "signal", "formula")
    assert draft["plan"]["boards"] == ["main"]
    assert draft["plan"]["markets"] == ["SH", "SZ"]
    assert validate(draft["dsl"])

    context = {"username": "testuser"}
    created = await execute_workbench_action(context, "indicator.create", {"input_text": formula})
    indicator_id = created["indicator_id"]
    intent = created["ui_intent"]
    assert intent["change_kind"] == "write"
    assert intent["params"] == {"indicator_id": indicator_id, "indicator_name": "定妖起爆"}
    assert intent["summary"] == "写入指标库：定妖起爆 · 类型：信号选股 · 适用范围：沪深主板"
    [indicator] = indicators.load_owned_indicators("testuser", [indicator_id])
    assert indicator["dsl"] == draft["dsl"]
    assert indicator["plan"]["boards"] == ["main"]

    close = [10.0] * 37 + [10.5, 10.4, 10.7]
    frame = pd.DataFrame(
        {
            "t": [1793404800 + 86400 * i for i in range(len(close))],
            "open": [10.0] * 37 + [10.1, 10.5, 10.4],
            "high": [10.1] * 37 + [10.8, 10.6, 10.9],
            "low": [9.9] * 37 + [10.0, 10.3, 10.3],
            "close": close,
            "volume": [100] * 37 + [500, 100, 100],
            "amount": [1000] * len(close),
        }
    )
    for ticker in ("600519", "688001", "300750", "830799"):
        expected = ticker == "600519"
        result = evaluate(indicator["dsl"], frame, {"ticker": ticker})
        assert bool(result.iloc[-1]) is expected
        assert not result.iloc[:-1].fillna(False).any()
        response = await client.post(
            f"/api/indicators/{indicator_id}/eval",
            cookies=auth_cookies,
            json={"ticker": ticker, "kline": frame.to_dict("records")},
        )
        assert response.status_code == 200, response.text
        assert response.json()["latest"] is expected

    evaluated = []

    async def build_df(ticker, *args, **kwargs):
        evaluated.append(ticker)
        return frame, {}

    async def universe():
        return scanner._universe_from_frame(
            pd.DataFrame(
                {
                    "code": ["600519", "000001", "688001", "300750", "830799"],
                    "name": ["贵州茅台", "平安银行", "合成科创股", "合成创业股", "合成北交股"],
                }
            )
        )

    monkeypatch.setattr(indicators, "_build_df", build_df)
    monkeypatch.setattr(scanner, "load_universe", universe)
    second = indicators.create_owned_indicator(
        "testuser",
        IndicatorCreate(
            name="沪市茅台",
            kind="signal",
            dsl={"namelike": "茅台"},
            plan={"markets": ["SH", "BJ", "invalid"], "boards": ["main", "star", "invalid"]},
        ),
    )
    scan = await execute_workbench_action(
        context, "screener.scan", {"indicator_ids": [indicator_id, second["id"]], "trigger_window": 1}
    )
    assert scan["ui_intent"]["change_kind"] == "task"
    assert (
        scan["ui_intent"]["summary"]
        == "扫描指标：定妖起爆 + 沪市茅台 · 日线 · 回溯 1 根 K 线 · 范围：主板（沪市）"
    )
    job = scanner.get_job(scan["job_id"], "testuser")
    assert job["config"]["boards"] == ["main"]
    assert job["config"]["markets"] == ["SH"]
    assert scan["status"] == "completed", job
    assert evaluated == ["600519"]
    assert [row["ticker"] for row in scan["results"]] == ["600519"]


@pytest.mark.parametrize(("response_mode", "wait_seconds"), [("compact", 8), ("deep", 8), ("compact", 0)])
async def test_create_scan_focus_stream_delivers_live_owned_intents(
    client, auth_cookies, test_user, monkeypatch, response_mode, wait_seconds
):
    entered, finish_scan = asyncio.Event(), asyncio.Event()
    evaluated = []
    # Use the real scanner with synthetic bars. Pause it to observe a durable
    # UI intent before the scan tool has returned or the next model turn begins.
    close = [10.0 + 0.5 * i for i in range(30)]

    async def build_df(ticker, *args, **kwargs):
        evaluated.append(ticker)
        entered.set()
        await finish_scan.wait()
        df = pd.DataFrame(
            {
                "t": [1793404800 + 86400 * i for i in range(30)],
                "open": close,
                "high": [value + 0.2 for value in close],
                "low": [value - 0.2 for value in close],
                "close": close,
                "volume": [5000] * 30,
                "amount": [50000] * 30,
            }
        )
        df.attrs["price_observation"] = {"source": "tencent", "source_url": "https://qt.gtimg.cn/"}
        return df, {}

    async def no_market_universe():
        pytest.fail("custom scan must use its supplied candidates")

    async def quote_metadata(tickers):
        return {ticker: {"name": "合成证券"} for ticker in tickers}

    monkeypatch.setattr(indicators, "_build_df", build_df)
    monkeypatch.setattr(scanner, "load_universe", no_market_universe)
    monkeypatch.setattr(scanner, "_prefetch_quote_meta_batch", quote_metadata)
    observed = {}
    turn = 0

    async def scripted(messages, **kwargs):
        nonlocal turn
        current = turn
        turn += 1
        if current < 4:
            assert "workbench_action" in {tool["name"] for tool in kwargs["tools"]}
        if current == 0:
            name, arguments = "platform_guide", {"topic": "copilot_actions"}
        else:
            result = json.loads(messages[-1]["content"][0]["content"])
            if not result["ok"]:
                observed["tool_error"] = result["error"]
            assert result["ok"], result
            if current == 1:
                assert result["data"]["chapters"][0]["topic"] == "copilot_actions"
                action_id = "indicator.create"
                params = {"input_text": "XG:CLOSE>MA(CLOSE,5);", "name": "高于五日线"}
            elif current == 2:
                observed["indicator_id"] = result["data"]["indicator_id"]
                action_id = "screener.scan"
                params = {
                    "indicator_id": observed["indicator_id"],
                    "universe": "custom",
                    "tickers": ["SZ000001(平安银行)", "600000"],
                    "candidate_label": "合成候选池",
                    "boards": ["main"],
                    "markets": ["SH", "SZ"],
                    "min_turnover": 0,
                    "wait_seconds": wait_seconds,
                }
            elif current == 3:
                observed["scan"] = result
                action_id = "market.focus_ticker"
                params = {
                    "ticker": "SZ.000001（平安银行）",
                    "period": "1w",
                    "indicator_id": observed["indicator_id"],
                }
            else:
                yield {"type": "text_delta", "text": "已创建指标，扫描指定股票池并打开个股图表。"}
                yield {"type": "done", "stop_reason": "end_turn", "content": []}
                return
            name, arguments = "workbench_action", {"action_id": action_id, "params": params}
        call_id = f"action-{current}"
        yield {"type": "tool_call", "id": call_id, "name": name, "arguments": arguments}
        yield {
            "type": "done",
            "stop_reason": "tool_use",
            "content": [{"type": "tool_use", "id": call_id, "name": name, "input": arguments}],
        }

    monkeypatch.setattr(runtime, "model_stream", scripted)
    conv = (await client.post("/api/convs", cookies=auth_cookies, json={"skill": "prism-research"})).json()
    pending = asyncio.create_task(
        client.post(
            "/api/agent/chat/stream",
            cookies=auth_cookies,
            json={
                "conv_id": conv["id"],
                "question": "创建收盘价高于五日均线的指标，扫描候选池并打开平安银行周线。",
                "page_context": {"response_mode": response_mode},
            },
        )
    )
    username = test_user["username"]
    try:
        try:
            await asyncio.wait_for(entered.wait(), 5)
        except TimeoutError:
            pytest.fail(f"Scan did not start after {turn} model turns: {observed}")
        run_id = store.list_runs(username, conv["id"])[0]["run_id"]
        events = store.list_events(username, run_id)
        early = [event["ui"]["ui_intent"] for event in events if event["type"] == "ui_intent"]
        assert [intent["action_id"] for intent in early[:2]] == ["indicator.create", "screener.scan"]
        job_id = early[1]["focus_id"]
        scan_config = scanner.get_job(job_id, username)["config"]
        assert scan_config["boards"] == ["main"]
        assert scan_config["markets"] == ["SH", "SZ"]
        if wait_seconds:
            assert len(early) == 2 and not pending.done() and turn == 3
        else:
            await asyncio.wait_for(asyncio.shield(pending), 4)
            assert observed["scan"]["data"]["status"] == "running"
            assert store.get_run(username, run_id)["status"] == "completed"
        job = await client.get(f"/api/indicators/scan-jobs/{job_id}", cookies=auth_cookies)
        assert job.json()["job"]["status"] == "running"
    finally:
        finish_scan.set()
        response = await asyncio.wait_for(pending, 10)

    assert response.status_code == 200
    frames = [
        json.loads(line[6:])
        for line in response.text.splitlines()
        if line.startswith("data: ") and line != "data: [DONE]"
    ]
    intents = [frame["ui_intent"] for frame in frames if frame.get("agent", {}).get("event") == "ui_intent"]
    assert [intent["action_id"] for intent in intents] == [
        "indicator.create",
        "screener.scan",
        "market.focus_ticker",
    ]
    assert all(intent["protocol"] == "prism.ui_intent.v1" for intent in intents)
    assert [intent["change_kind"] for intent in intents] == ["write", "task", "navigate"]
    assert [intent["summary"] for intent in intents] == [
        "写入指标库：高于五日线 · 类型：信号选股 · 适用范围：全市场 A 股",
        "扫描指标：高于五日线 · 日线 · 回溯 3 根 K 线 · 范围：合成候选池",
        "定位个股：000001 · 周期：周线 · 叠加指标：高于五日线",
    ]
    assert intents[-1]["params"] == {
        "ticker": "000001",
        "period": "1w",
        "indicator_id": observed["indicator_id"],
    }
    assert frames[-1]["agent"]["status"] == "completed"
    replay = await client.get(f"/api/agent/runs/{run_id}/stream?after_seq=0", cookies=auth_cookies)
    assert replay.text == response.text

    if not wait_seconds:
        for _ in range(100):
            if scanner.get_job(job_id, username)["status"] == "completed":
                break
            await asyncio.sleep(0.02)
        assert scanner.get_job(job_id, username)["matched"] == 2
        return

    scan = observed["scan"]
    assert scan["data"]["status"] == "completed"
    assert scan["data"]["scanned"] == scan["data"]["total"] == scan["data"]["matched_count"] == 2
    assert sorted(evaluated) == ["000001", "600000"]
    assert {item["ticker"] for item in scan["data"]["results"]} == set(evaluated)
    snapshot = scan["data_snapshot"]
    assert snapshot["page_count"] == 2
    docs = read_research_run(username, run_id)["documents"]
    assert any(document["document_id"] == snapshot["document_id"] for document in docs)
