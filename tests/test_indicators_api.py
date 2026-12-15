"""Indicator library CRUD + translate endpoint."""

from unittest.mock import patch

import pytest


@pytest.mark.asyncio
async def test_library_seeds_builtins(client, auth_cookies):
    r = await client.get("/api/indicators", cookies=auth_cookies)
    assert r.status_code == 200
    inds = r.json()["indicators"]
    assert len(inds) >= 7  # built-in starter indicators
    assert any(i["kind"] == "signal" for i in inds)
    assert any(i.get("params", {}).get("items") for i in inds)
    assert all("visual" in i and "plan" in i for i in inds)
    assert any(i["name"] == "多级均线放量共振(5/10/20)" for i in inds)


@pytest.mark.asyncio
async def test_builtin_parameters_have_indicator_specific_ui_metadata(client, auth_cookies):
    r = await client.get("/api/indicators", cookies=auth_cookies)
    assert r.status_code == 200
    by_name = {item["name"]: item for item in r.json()["indicators"]}

    ma = by_name["均线金叉(5/20)"]
    rsi = by_name["RSI超卖反弹"]
    volume = by_name["放量突破"]
    boll = by_name["BOLL上轨"]
    composite = by_name["多级均线放量共振(5/10/20)"]

    assert ma["params"]["ui"]["family"] == "ma_cross"
    assert rsi["params"]["ui"]["family"] == "rsi"
    assert volume["params"]["ui"]["family"] == "volume_breakout"
    assert boll["params"]["ui"]["family"] == "bollinger"
    assert composite["params"]["ui"]["family"] == "ma_stack_volume"
    assert len(composite["params"]["ui"]["conditions"]) == 3
    assert composite["params"]["ui"]["logic_template"].endswith("三个条件全部满足才触发")
    assert ma["params"]["ui"]["logic_template"] != volume["params"]["ui"]["logic_template"]
    assert ma["params"]["ui"]["presets"]
    assert rsi["params"]["items"][0]["control"] == "period"
    assert rsi["params"]["items"][1]["control"] == "threshold"
    assert volume["params"]["items"][1]["control"] == "ratio"
    assert all(item.get("help") for item in boll["params"]["items"])
    composite_params = {item["key"]: item for item in composite["params"]["items"]}
    assert composite_params["sync_window"]["group"] == "共振规则"
    assert "不包含当天" in composite_params["baseline_window"]["help"]


@pytest.mark.asyncio
async def test_existing_library_gets_composite_once_and_deletion_is_respected(client, auth_cookies):
    created = await client.post(
        "/api/indicators",
        cookies=auth_cookies,
        json={"name": "existing-custom", "kind": "plot", "dsl": {"ma": 12}},
    )
    assert created.status_code == 200

    first = await client.get("/api/indicators", cookies=auth_cookies)
    composites = [item for item in first.json()["indicators"] if item["name"] == "多级均线放量共振(5/10/20)"]
    assert len(composites) == 1

    second = await client.get("/api/indicators", cookies=auth_cookies)
    assert sum(item["name"] == "多级均线放量共振(5/10/20)" for item in second.json()["indicators"]) == 1

    deleted = await client.delete("/api/indicators/" + composites[0]["id"], cookies=auth_cookies)
    assert deleted.status_code == 200
    after_delete = await client.get("/api/indicators", cookies=auth_cookies)
    assert not any(item["name"] == "多级均线放量共振(5/10/20)" for item in after_delete.json()["indicators"])


@pytest.mark.asyncio
async def test_legacy_indicator_params_are_enriched_without_rewrite(client, auth_cookies):
    created = await client.post(
        "/api/indicators",
        cookies=auth_cookies,
        json={
            "name": "legacy-window",
            "kind": "plot",
            "dsl": {"ma": {"param": ["window", 20]}},
            "params": {
                "items": [{"key": "window", "label": "周期", "value": 20, "min": 2, "max": 120, "step": 1}]
            },
        },
    )
    assert created.status_code == 200

    listed = await client.get("/api/indicators", cookies=auth_cookies)
    legacy = next(item for item in listed.json()["indicators"] if item["name"] == "legacy-window")
    param = legacy["params"]["items"][0]
    assert param["control"] == "period"
    assert param["quick_values"]
    assert param["help"]
    assert legacy["params"]["ui"]["family"] == "custom"


@pytest.mark.asyncio
async def test_create_and_delete(client, auth_cookies):
    r = await client.post(
        "/api/indicators",
        cookies=auth_cookies,
        json={"name": "myMA", "kind": "plot", "dsl": {"ma": 10}, "description": "x"},
    )
    assert r.status_code == 200
    iid = r.json()["id"]
    r = await client.get("/api/indicators", cookies=auth_cookies)
    assert "myMA" in [i["name"] for i in r.json()["indicators"]]
    r = await client.delete("/api/indicators/" + iid, cookies=auth_cookies)
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_create_rejects_non_whitelist_dsl(client, auth_cookies):
    r = await client.post(
        "/api/indicators",
        cookies=auth_cookies,
        json={"name": "bad", "kind": "plot", "dsl": {"exec": ["malicious"]}},
    )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_translate_passthrough(client, auth_cookies):
    with patch("server.indicators.router.translate") as tr:
        tr.return_value = {
            "name": "金叉",
            "kind": "signal",
            "description": "d",
            "dsl": {"cross_up": [{"ma": 5}, {"ma": 20}]},
        }
        r = await client.post("/api/indicators/translate", cookies=auth_cookies, json={"input": "均线金叉"})
    assert r.status_code == 200
    assert r.json()["dsl"]["cross_up"] is not None


@pytest.mark.asyncio
async def test_translate_requires_auth(client):
    r = await client.post("/api/indicators/translate", json={"input": "x"})
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_isolation_between_users(client, auth_cookies):
    # user A creates an indicator
    await client.post(
        "/api/indicators", cookies=auth_cookies, json={"name": "privateA", "kind": "plot", "dsl": {"ma": 5}}
    )
    # user B (different session) should NOT see it
    from server.auth import create_session, hash_password
    from server.database import get_db

    with get_db() as db:
        db.execute(
            "INSERT OR REPLACE INTO users(username,password_hash) VALUES(?,?)", ["userB", hash_password("p")]
        )
    b_cookies = {"token": create_session("userB")}
    r = await client.get("/api/indicators", cookies=b_cookies)
    assert "privateA" not in [i["name"] for i in r.json()["indicators"]]


@pytest.mark.asyncio
async def test_build_df_uses_sync_market_chain(monkeypatch):
    """Indicator evaluation should call the shared market chain directly."""
    from server.indicators import router as indicator_router
    from server.market import router as market_router
    from server.market.models import Fundamentals, KLine

    class FakeChain:
        def __init__(self):
            self.kline_calls = 0

        async def get_kline(self, ticker, period="1d", limit=150):
            self.kline_calls += 1
            assert ticker == "003000"
            assert period == "1d"
            return [
                KLine(
                    timestamp=1,
                    open=10,
                    high=11,
                    low=9,
                    close=10.5,
                    volume=1000,
                )
            ], False

        async def get_fundamentals(self, ticker):
            return Fundamentals(ticker=ticker, timestamp=1, source="fake", pe_ttm=12.3), False

    fake = FakeChain()
    monkeypatch.setattr(market_router, "get_chain", lambda: fake)

    df, fund = await indicator_router._build_df("003000", period="daily", limit=1)

    assert fake.kline_calls == 1
    assert df is not None
    assert df.iloc[0]["close"] == 10.5
    assert fund["pe"] == 12.3


@pytest.mark.asyncio
async def test_build_df_falls_back_to_chart_cache_limit(monkeypatch):
    """Indicator evaluation should reuse the 120-bar chart cache if 150 bars miss."""
    from server.indicators import router as indicator_router
    from server.market import router as market_router
    from server.market.models import KLine

    class FakeChain:
        def __init__(self):
            self.kline_limits = []

        async def get_kline(self, ticker, period="1d", limit=150):
            self.kline_limits.append(limit)
            if limit == 150:
                raise RuntimeError("provider temporarily unavailable")
            return [
                KLine(timestamp=1, open=10, high=11, low=9, close=10.5, volume=1000),
                KLine(timestamp=2, open=10.5, high=12, low=10, close=11.5, volume=1200),
            ], False

        async def get_fundamentals(self, ticker):
            raise RuntimeError("optional")

    fake = FakeChain()
    monkeypatch.setattr(market_router, "get_chain", lambda: fake)

    df, fund = await indicator_router._build_df("003000", period="daily", limit=150)

    assert fake.kline_limits == [150, 120]
    assert df is not None
    assert df.iloc[-1]["close"] == 11.5
    assert fund == {"ticker": "003000"}


@pytest.mark.asyncio
async def test_eval_uses_client_kline_without_provider(client, auth_cookies, monkeypatch):
    """Chart overlay should compute against current chart data without refetching K-line."""
    from server.indicators import router as indicator_router

    async def fail_build_df(*args, **kwargs):
        raise AssertionError("provider should not be called when kline payload is present")

    monkeypatch.setattr(indicator_router, "_build_df", fail_build_df)
    created = await client.post(
        "/api/indicators",
        cookies=auth_cookies,
        json={"name": "MA2", "kind": "plot", "dsl": {"ma": 2}, "description": "ma"},
    )
    assert created.status_code == 200
    iid = created.json()["id"]

    r = await client.post(
        f"/api/indicators/{iid}/eval",
        cookies=auth_cookies,
        json={
            "ticker": "003000",
            "period": "1d",
            "kline": [
                {"timestamp": 1, "open": 10, "high": 11, "low": 9, "close": 10, "volume": 1000},
                {"timestamp": 2, "open": 10, "high": 12, "low": 9.5, "close": 12, "volume": 1200},
                {"timestamp": 3, "open": 12, "high": 13, "low": 11, "close": 11, "volume": 900},
            ],
        },
    )

    assert r.status_code == 200
    data = r.json()
    assert data["kind"] == "plot"
    assert data["points"][-1]["v"] == 11.5


@pytest.mark.asyncio
async def test_eval_signal_returns_chart_events_and_params(client, auth_cookies, monkeypatch):
    """Signal indicators should return rich chart metadata, not only timestamps."""
    from server.indicators import router as indicator_router

    async def fail_build_df(*args, **kwargs):
        raise AssertionError("provider should not be called when kline payload is present")

    monkeypatch.setattr(indicator_router, "_build_df", fail_build_df)
    created = await client.post(
        "/api/indicators",
        cookies=auth_cookies,
        json={
            "name": "closeAboveMA",
            "kind": "signal",
            "description": "close > ma",
            "dsl": {"gt": [{"price": "close"}, {"ma": {"param": ["window", 2]}}]},
            "params": {
                "items": [{"key": "window", "label": "窗口", "value": 2, "min": 2, "max": 20, "step": 1}]
            },
            "visual": {"style": "signal_track", "color": "#22c55e", "marker": "▲", "track": True},
            "plan": {"period": "1d", "lookback": 120},
        },
    )
    assert created.status_code == 200
    iid = created.json()["id"]

    r = await client.post(
        f"/api/indicators/{iid}/eval",
        cookies=auth_cookies,
        json={
            "ticker": "003000",
            "period": "1d",
            "params": {"window": 2},
            "kline": [
                {"timestamp": 1, "open": 10, "high": 11, "low": 9, "close": 10, "volume": 1000},
                {"timestamp": 2, "open": 10, "high": 12, "low": 9.5, "close": 12, "volume": 1200},
                {"timestamp": 3, "open": 12, "high": 13, "low": 11, "close": 13, "volume": 900},
            ],
        },
    )

    assert r.status_code == 200
    data = r.json()
    assert data["kind"] == "signal"
    assert data["latest"] is True
    assert data["events"][-1]["reason"]
    assert data["events"][-1]["days_ago"] == 0
    assert "strength" not in data and all("strength" not in event for event in data["events"])
    assert data["tracks"][0]["events"]
    assert data["zones"]
    assert data["visual"]["color"] == "#22c55e"
    assert data["params"]["window"] == 2


@pytest.mark.asyncio
async def test_security_metadata_reaches_chart_and_scan(client, auth_cookies, monkeypatch):
    from server.indicators import scanner
    from server.market import router as market_router
    from server.market.models import KLine, Quote

    bar = {"timestamp": 1, "open": 10, "high": 11, "low": 9, "close": 10, "volume": 1000}
    quote_calls = []

    class FakeChain:
        async def get_kline(self, ticker, *, period, limit):
            return [KLine(**bar)], False

        async def get_quote(self, ticker):
            quote_calls.append(ticker)
            return Quote(ticker=ticker, name="示例股份", price=10, timestamp=1, source="fake"), False

    monkeypatch.setattr(market_router, "get_chain", FakeChain)
    monkeypatch.setattr(scanner, "reference_names", lambda tickers: {})
    formula = "XG:CODELIKE('600') AND NAMELIKE('股份');"
    translated = await client.post("/api/indicators/translate", cookies=auth_cookies, json={"input": formula})
    assert translated.status_code == 200, translated.text
    created = await client.post("/api/indicators", cookies=auth_cookies, json=translated.json())
    assert created.status_code == 200, created.text
    indicator_id = created.json()["id"]

    for kline in ([bar], None):
        chart = await client.post(
            f"/api/indicators/{indicator_id}/eval",
            cookies=auth_cookies,
            json={"ticker": "SH.600519", "kline": kline},
        )
        assert chart.status_code == 200, chart.text
        assert chart.json()["latest"] is True

    scan = await client.post(
        f"/api/indicators/{indicator_id}/scan",
        cookies=auth_cookies,
        json={
            "scope": "custom",
            "tickers": ["600519", "600000"],
            "ticker_names": {"600519": "示例股份", "600000": "示例银行"},
        },
    )
    assert scan.status_code == 200, scan.text
    assert [row["ticker"] for row in scan.json()["matches"]] == ["600519"]
    assert quote_calls == ["SH.600519", "SH.600519"]


def test_formula_plan_only_uses_required_code_exclusions():
    from server.indicators.translator import translate

    draft = translate("XG:NOT CODELIKE('689') AND (0=CODELIKE('301')) AND (NOT CODELIKE('92') OR CLOSE>10);")
    assert draft["plan"]["boards"] == ["main", "bse"]
    assert draft["plan"]["markets"] == ["SH", "SZ", "BJ"]


def test_market_universe_filters_market_board_and_st():
    from server.indicators.scanner import _board_for_code, _market_for_code, filter_universe

    assert _market_for_code("920000") == "BJ"
    assert _board_for_code("920000") == "bse"

    rows = [
        {"ticker": "600000", "name": "浦发银行", "market": "SH", "board": "main"},
        {"ticker": "688001", "name": "华兴源创", "market": "SH", "board": "star"},
        {"ticker": "300001", "name": "特锐德", "market": "SZ", "board": "gem"},
        {"ticker": "000001", "name": "ST测试", "market": "SZ", "board": "main"},
        {"ticker": "920000", "name": "安徽凤凰", "market": "BJ", "board": "bse"},
    ]

    selected = filter_universe(
        rows,
        {
            "markets": ["SH", "SZ"],
            "boards": ["main", "gem"],
            "exclude_st": True,
        },
    )

    assert [row["ticker"] for row in selected] == ["600000", "300001"]


@pytest.mark.asyncio
async def test_scan_job_api_persists_full_market_config(client, auth_cookies, monkeypatch):
    from server.indicators import scanner

    library = await client.get("/api/indicators", cookies=auth_cookies)
    indicator = next(item for item in library.json()["indicators"] if item["kind"] == "signal")
    monkeypatch.setattr(scanner, "start_job", lambda *args, **kwargs: None)

    response = await client.post(
        f"/api/indicators/{indicator['id']}/scan-jobs",
        cookies=auth_cookies,
        json={
            "scope": "market",
            "period": "1d",
            "lookback": 180,
            "trigger_window": 3,
            "params": {"fast": 8, "slow": 34},
            "markets": ["SH", "SZ"],
            "boards": ["main", "gem", "star"],
            "exclude_st": True,
            "min_turnover": 50000000,
            "max_results": 80,
            "sort": "recent_signal",
            "direction": "asc",
        },
    )

    assert response.status_code == 202
    job = response.json()["job"]
    assert job["status"] == "queued"
    assert job["config"]["scope"] == "market"
    assert job["config"]["lookback"] == 180
    assert job["config"]["params"]["fast"] == 8
    assert job["config"]["sort"] == "recent_signal"
    assert job["config"]["direction"] == "asc"

    detail = await client.get(f"/api/indicators/scan-jobs/{job['id']}", cookies=auth_cookies)
    assert detail.status_code == 200
    recovered = detail.json()["job"]
    assert recovered["indicator_name"] == indicator["name"]
    assert recovered["config"] == job["config"]
    # The fake runner never creates an execution context. A read reconciles this
    # orphan as interrupted, preserving the exact request without rerunning it.
    assert recovered["status"] == "interrupted"
    assert recovered["completed_at"] is not None
    assert recovered["error"]

    cancelled = await client.post(
        f"/api/indicators/scan-jobs/{job['id']}/cancel",
        cookies=auth_cookies,
    )
    assert cancelled.status_code == 200
    assert scanner.get_job(job["id"], "testuser")["status"] == "interrupted"


@pytest.mark.parametrize("stops", [True, False])
async def test_delete_running_scan_waits_for_stop(client, auth_cookies, monkeypatch, stops):
    from types import SimpleNamespace

    from server.indicators import router as indicator_api
    from server.indicators import scanner

    job_id = scanner.create_job("testuser", {"id": "scan-signal"}, {})["id"]
    path = f"/api/indicators/scan-jobs/{job_id}"
    delays = []
    monkeypatch.setattr(scanner, "_CANCEL_REQUESTED", set())
    monkeypatch.setitem(scanner._TASKS, job_id, SimpleNamespace(done=lambda: stops and len(delays) >= 2))

    async def wait(delay):
        assert scanner.get_job(job_id, "testuser")["status"] == "cancelling"
        assert job_id in scanner._CANCEL_REQUESTED
        delays.append(delay)

    monkeypatch.setattr(indicator_api, "asyncio", SimpleNamespace(sleep=wait))
    response = await client.delete(path, cookies=auth_cookies)
    if stops:
        assert response.status_code == 200
        assert delays == [0.05, 0.05]
        assert scanner.get_job(job_id, "testuser") is None
        assert (await client.delete(path, cookies=auth_cookies)).status_code == 404
    else:
        assert response.status_code == 409
        assert delays == [0.05] * 30
        assert scanner.get_job(job_id, "testuser")["status"] == "cancelling"


@pytest.mark.asyncio
async def test_background_scan_returns_partial_signal_results():
    import pandas as pd

    from server.indicators import scanner

    indicator = {
        "id": "scan-signal",
        "name": "收盘强于均线",
        "kind": "signal",
        "dsl": {"gt": [{"price": "close"}, {"ma": {"param": ["window", 2]}}]},
        "params": {"items": [{"key": "window", "value": 2}]},
    }
    config = {
        "scope": "watchlist",
        "tickers": ["000001", "000002"],
        "ticker_names": {"000001": "平安银行", "000002": "万科A"},
        "period": "1d",
        "lookback": 60,
        "trigger_window": 1,
        "params": {"window": 2},
        "markets": ["SZ"],
        "boards": ["main"],
        "exclude_st": True,
        "min_turnover": 0,
        "max_results": 20,
        "sort": "recent_signal",
        "direction": "desc",
    }
    job = scanner.create_job("testuser", indicator, config)

    async def fake_build_df(ticker, period, limit, include_fundamentals=True):
        closes = [1.0, 2.0, 3.0] if ticker == "000001" else [3.0, 2.0, 1.0]
        return pd.DataFrame(
            {
                "t": [1, 2, 3],
                "open": closes,
                "high": [x + 0.2 for x in closes],
                "low": [x - 0.2 for x in closes],
                "close": closes,
                "volume": [1000, 1200, 1400],
                "amount": [10000, 24000, 42000],
            }
        ), {}

    await scanner._run_job(job, indicator, fake_build_df)
    completed = scanner.get_job(job["id"], "testuser")

    assert completed["status"] == "completed"
    assert completed["processed"] == 2
    assert completed["matched"] == 1
    assert completed["matches"][0]["ticker"] == "000001"
    assert completed["matches"][0]["name"] == "平安银行"
    assert completed["matches"][0]["days_ago"] == 0
    assert "strength" not in completed["matches"][0]

    # Recent-signal ordering uses actual bar age, including beyond the old score floor.

    rows = [{"days_ago": age, "turnover": 1000 - age, "triggered_at": age} for age in [15, 0, 8, 6, 1]]
    scanner._sort_matches(rows, {}, signal=True)
    assert [row["days_ago"] for row in rows] == [0, 1, 6, 8, 15]
    scanner._sort_matches(rows, {"sort": "recent_signal", "direction": "asc"}, signal=True)
    assert [row["days_ago"] for row in rows] == [15, 8, 6, 1, 0]


@pytest.mark.asyncio
async def test_dividend_scan_keeps_progress_when_cancelled_between_batches(test_user, monkeypatch):
    import asyncio

    from server.indicators import scanner

    username = test_user["username"]
    codes = [str(600000 + index) for index in range(25)]
    second_batch_entered = asyncio.Event()
    release_second_batch = asyncio.Event()
    batches = []

    async def universe():
        return [
            {"ticker": code, "name": f"合成证券{code}", "market": "SH", "board": "main"} for code in codes
        ]

    async def enrich(batch, *, ownership_scope):
        assert ownership_scope == "any"
        batches.append(batch)
        if len(batches) == 2:
            second_batch_entered.set()
            await release_second_batch.wait()
        return {code: {"dividend_yield_ttm": 4.5, "price": 10.0} for code in batch}

    async def build_df(*args, **kwargs):
        pytest.fail("分红条件单独筛选时不应读取 K 线")

    monkeypatch.setattr(scanner, "_DIVIDEND_BATCH_SIZE", 10)
    monkeypatch.setattr(scanner, "load_universe", universe)
    monkeypatch.setattr(scanner, "enrich_ownership_and_dividends", enrich)
    indicator = {
        "id": "dividend-filter",
        "name": scanner.FREE_SCAN_INDICATOR_NAME,
        "source": "builtin",
        "kind": "signal",
        "dsl": scanner.FREE_SCAN_INDICATOR_DSL,
    }
    job = scanner.start_scan(username, [indicator], {"scope": "market", "min_dividend_yield": 3.5}, build_df)
    job_id = job["id"]
    handle = scanner._TASKS[job_id]
    try:
        await asyncio.wait_for(second_batch_entered.wait(), 5)
        running = scanner.get_job(job_id, username)
        assert running["status"] == "running"
        assert running["processed"] == running["matched"] == 10
        assert scanner.cancel_job(job_id, username)
    finally:
        release_second_batch.set()
        await asyncio.wait_for(handle.wait_result(), 5)
    completed = scanner.get_job(job_id, username)
    assert completed["status"] == "cancelled"
    assert completed["processed"] == 10
    assert [row["ticker"] for row in completed["matches"]] == codes[:10]
    assert batches == [codes[:10], codes[10:20]]


@pytest.mark.asyncio
async def test_scanner_applies_extra_turnover_vol_ratio_and_yang_filters(client, auth_cookies):
    import pandas as pd

    from server.indicators import scanner

    indicator = {
        "id": "ind-free-base",
        "name": "量价换手自由筛选(配合左侧均量/换手/量比面板)",
        "kind": "signal",
        "dsl": {"gt": [{"vol": 0}, {"const": 0}]},
        "params": {"items": []},
    }
    config = {
        "scope": "watchlist",
        "tickers": ["000977", "601138", "002230"],
        "ticker_names": {"000977": "浪潮信息", "601138": "工业富联", "002230": "科大讯飞"},
        "period": "1d",
        "lookback": 60,
        "trigger_window": 1,
        "params": {},
        "markets": ["SH", "SZ"],
        "boards": ["main"],
        "exclude_st": True,
        "min_turnover": 0,
        "require_vol_above_mavol": True,
        "mavol_window": 5,
        "require_yang_candle": True,
        "require_above_ma20": True,
        "min_turnover_rate": 6.0,
        "min_vol_ratio": 2.8,
        "max_vol_ratio": 3.8,
        "min_float_mcap": 30.0,
        "max_float_mcap": 800.0,
        "position_zone": "low",
        "max_results": 20,
        "sort": "recent_signal",
        "direction": "desc",
    }
    job = scanner.create_job("testuser", indicator, config)

    async def fake_build_df(ticker, period, limit, include_fundamentals=True, **kwargs):
        n = 30
        if ticker == "000977":
            # Low position, above MA20, solid Yang candle, turnover_rate 6.4%, vol_ratio 3.2, above MAVOL5
            closes = [12.0] * 10 + [10.0] * 19 + [10.6]
            opens = [12.0] * 10 + [10.0] * 19 + [10.1]
            highs = [13.5] * 10 + [10.3] * 19 + [10.7]
            lows = [11.5] * 10 + [9.8] * 19 + [10.05]
            vols = [1_000_000.0] * 29 + [3_200_000.0]
            fund = {"float_shares": 50_000_000.0, "float_market_cap": 120.0}
        elif ticker == "601138":
            # High volume ratio 6.0 -> outside [2.8, 3.8]
            closes = [10.0] * 29 + [10.6]
            opens = [10.0] * 29 + [10.1]
            highs = [10.3] * 29 + [10.7]
            lows = [9.8] * 29 + [10.0]
            vols = [1_000_000.0] * 29 + [6_000_000.0]
            fund = {"float_shares": 50_000_000.0, "float_market_cap": 120.0}
        else:
            # Bearish gravestone candle (close < open) -> filtered by require_yang_candle
            closes = [12.0] * 10 + [10.0] * 19 + [10.2]
            opens = [12.0] * 10 + [10.0] * 19 + [10.6]
            highs = [13.5] * 10 + [10.3] * 19 + [10.8]
            lows = [11.5] * 10 + [9.8] * 19 + [10.1]
            vols = [1_000_000.0] * 29 + [3_200_000.0]
            fund = {"float_shares": 50_000_000.0, "float_market_cap": 120.0}
        df = pd.DataFrame(
            {
                "t": list(range(1, n + 1)),
                "open": opens,
                "high": highs,
                "low": lows,
                "close": closes,
                "volume": vols,
                "amount": [v * 10 for v in vols],
            }
        )
        return df, fund

    with patch("server.indicators.scanner._prefetch_quote_meta_batch", return_value={}):
        await scanner._run_job(job, indicator, fake_build_df)
    done = scanner.get_job(job["id"], "testuser")
    assert done["status"] == "completed"
    assert done["matched"] == 1
    hit = done["matches"][0]
    assert hit["ticker"] == "000977"
    assert hit["turnover_rate"] == pytest.approx(6.4)
    assert hit["volume_ratio"] == pytest.approx(3.2)
    assert hit["vol_above_ma5"] is True
    assert hit["formula_tag"] == "严选启动"
    assert "主力吸筹" in hit["quadrant_tag"]


@pytest.mark.asyncio
async def test_per_user_feature_permission_gating_and_ops_batch_grant(client, ops_headers):
    from server.auth import create_session, hash_password
    from server.database import get_db

    with get_db() as db:
        for u in ("regular_viewer", "formula_user", "admin"):
            db.execute(
                "INSERT OR REPLACE INTO users(username, password_hash) VALUES(?, ?)",
                [u, hash_password("pass123456")],
            )
    reg_cookies = {"token": create_session("regular_viewer")}
    admin_cookies = {"token": create_session("admin")}

    # Research features are disabled by default for regular users and enabled for admins.
    me_reg = (await client.get("/api/me", cookies=reg_cookies)).json()
    assert me_reg["features"] == {
        "quant_screener": False,
        "indicator_lab": False,
        "team_advisory": False,
    }
    me_adm = (await client.get("/api/me", cookies=admin_cookies)).json()
    assert me_adm["features"] == {
        "quant_screener": True,
        "indicator_lab": True,
        "team_advisory": True,
    }

    # Direct URL navigation to /prism?mode=screener redirects regular user to /prism?mode=market
    nav_reg = await client.get("/prism?mode=screener", cookies=reg_cookies, follow_redirects=False)
    assert nav_reg.status_code in {302, 307}
    assert nav_reg.headers["location"] == "/prism?mode=market"

    # 2. Regular user only sees classic seed_version=1 built-ins and receives 403 on all gated APIs
    lib_reg = (await client.get("/api/indicators", cookies=reg_cookies)).json()["indicators"]
    reg_names = {item["name"] for item in lib_reg}
    assert "均线金叉(5/20)" in reg_names
    assert "量价启动严选(换手>6%·量比2.8-3.8·量上5日线)" not in reg_names

    any_ind_id = lib_reg[0]["id"]
    assert (await client.get("/api/indicators/universe/summary", cookies=reg_cookies)).status_code == 403
    assert (await client.get("/api/indicators/scan-jobs", cookies=reg_cookies)).status_code == 403
    assert (
        await client.post(
            f"/api/indicators/{any_ind_id}/scan-jobs",
            cookies=reg_cookies,
            json={"scope": "watchlist", "tickers": ["600519"]},
        )
    ).status_code == 403
    assert (
        await client.post(
            f"/api/indicators/{any_ind_id}/scan",
            cookies=reg_cookies,
            json={"scope": "watchlist", "tickers": ["600519"]},
        )
    ).status_code == 403
    assert (
        await client.post(
            "/api/indicators/translate",
            cookies=reg_cookies,
            json={"input": "换手率大于6，量比2.8到3.8，成交量在5日线之上"},
        )
    ).status_code == 403
    assert (
        await client.post(
            "/api/indicators",
            cookies=reg_cookies,
            json={"name": "sneak_pro", "kind": "signal", "dsl": {"gt": [{"turnover_rate": 0}, 6]}},
        )
    ).status_code == 403

    # 3. Ops Admin grants quant_screener + custom quota to regular_viewer via single-user endpoint
    grant_res = await client.put(
        "/api/admin/users/regular_viewer/quota",
        headers=ops_headers,
        json={
            "unlimited_quota": False,
            "daily_calls_limit": 88,
            "monthly_budget_usd": 12.5,
            "preferred_model": "",
            "feature_flags": {"quant_screener": True, "indicator_lab": False},
        },
    )
    assert grant_res.status_code == 200
    assert grant_res.json()["quota"]["features"]["quant_screener"] is True
    assert grant_res.json()["quota"]["features"]["indicator_lab"] is False

    # Immediately unlocked: /api/me reflects grant, seed_version=2 templates backfill, scan & translate return 200
    assert (await client.get("/api/me", cookies=reg_cookies)).json()["features"]["quant_screener"] is True
    lib_after = (await client.get("/api/indicators", cookies=reg_cookies)).json()["indicators"]
    assert any(i["name"] == "量价启动严选(换手>6%·量比2.8-3.8·量上5日线)" for i in lib_after)
    assert (await client.get("/api/indicators/scan-jobs", cookies=reg_cookies)).status_code == 200
    assert (
        await client.post(
            "/api/indicators/translate",
            cookies=reg_cookies,
            json={"input": "换手率大于6，量比2.8到3.8，成交量在5日线之上"},
        )
    ).status_code == 200

    # 4. Ops Admin batch updates permissions with quota_mode="keep" (must preserve daily_calls_limit=88!)
    batch_res = await client.put(
        "/api/admin/users-batch/quota",
        headers=ops_headers,
        json={
            "usernames": ["regular_viewer", "formula_user"],
            "quota_mode": "keep",
            "preferred_model_mode": "keep",
            "feature_modes": {"quant_screener": "disable", "indicator_lab": "enable"},
        },
    )
    assert batch_res.status_code == 200
    users_list = (await client.get("/api/admin/users", headers=ops_headers)).json()
    assert {feature["key"] for feature in users_list["feature_catalog"]} == {
        "quant_screener",
        "indicator_lab",
        "team_advisory",
    }
    by_u = {u["username"]: u for u in users_list["users"]}
    assert by_u["regular_viewer"]["daily_calls_limit"] == 88
    assert by_u["regular_viewer"]["monthly_budget_usd"] == pytest.approx(12.5)
    assert by_u["regular_viewer"]["features"] == {
        "quant_screener": False,
        "indicator_lab": True,
        "team_advisory": False,
    }
    assert by_u["formula_user"]["features"] == {
        "quant_screener": False,
        "indicator_lab": True,
        "team_advisory": False,
    }
    # Batch changes take effect immediately and independently.
    assert (await client.get("/api/indicators/scan-jobs", cookies=reg_cookies)).status_code == 403
    nav_lab = await client.get("/prism?mode=indicators", cookies=reg_cookies, follow_redirects=False)
    assert nav_lab.status_code == 200


def test_current_indicator_library_is_read_only_and_failed_upgrade_rolls_back(test_user, monkeypatch):
    import importlib
    import sqlite3
    from contextlib import closing

    from server.database import DB_PATH, get_db

    library = importlib.import_module("server.indicators.router")
    username = test_user["username"]
    original = library._insert_builtin
    with get_db() as db:

        def interrupt(db, username, definition, now):
            original(db, username, definition, now)
            raise RuntimeError("interrupted seed")

        monkeypatch.setattr(library, "_insert_builtin", interrupt)
        with pytest.raises(RuntimeError, match="interrupted seed"):
            library._ensure_builtin_library(db, username, allow_pro=True)
        assert not db.execute("SELECT 1 FROM indicators WHERE username=?", [username]).fetchone()
        assert not db.execute("SELECT 1 FROM indicator_seed_versions WHERE username=?", [username]).fetchone()
        monkeypatch.setattr(library, "_insert_builtin", original)
        library._ensure_builtin_library(db, username, allow_pro=True)
        total = db.total_changes
        with closing(sqlite3.connect(DB_PATH)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            library._ensure_builtin_library(db, username, allow_pro=True)
        assert total == db.total_changes
