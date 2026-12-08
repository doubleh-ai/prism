"""Offline regression tests for the read-only MCP market sensors."""

import asyncio
import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from server import (
    event_radar,
    futures,
    futures_equity_bridge,
    futures_inventory,
    internal_tokens,
    market_breadth,
    market_thermometer,
    mcp_provider,
    public_network,
    warehouse_receipts,
)
from server.database import get_db
from server.market import chain, factory, swr_cache, tencent_provider
from server.market.clock import MARKET_TZ
from server.market.models import KLine

DAY = date(2026, 10, 19)
IOPV_FIELDS = ("iopv", "premium_discount_pct", "iopv_as_of")


@pytest.fixture
def headers(monkeypatch):
    token = "synthetic-mcp-test-" + "x" * 32
    monkeypatch.delenv(internal_tokens.DIRECTORY_ENV, raising=False)
    monkeypatch.setenv("PRISM_MCP_READ_TOKEN", token)
    mcp_provider.reset_tool_telemetry_for_tests()
    yield {"Authorization": f"Bearer {token}"}
    mcp_provider.reset_tool_telemetry_for_tests()


async def _call(client, headers, name, **arguments):
    response = await client.post(
        "/api/internal/mcp/call", headers=headers, json={"name": name, "arguments": arguments}
    )
    body = response.json()
    assert response.status_code == 200 and body["ok"], body
    return body["data"]


def _quote_fields(code, when, iopv=None):
    fields = [""] * (78 if iopv is None else 79)
    fields[1], fields[2], fields[3], fields[4] = "样本", code, "10.1", "10"
    fields[6], fields[30], fields[37] = "6", when.strftime("%Y%m%d%H%M%S"), "30000"
    if iopv is not None:
        fields[78] = iopv
    return fields


async def test_etf_iopv_is_populated_only_from_its_quote_field(client, headers, monkeypatch):
    when = datetime(2026, 10, 19, 10, tzinfo=MARKET_TZ)
    quotes = {
        "sh510300": "10",
        "sh518880": "",
        "sz159915": None,
        "sh512480": "NaN",
        "sh513100": "-1",
        "sh588000": "inf",
        "sz159980": "0",
        "sh600519": "9.5",
        "sh000001": "9.5",
    }
    raw = "\n".join(
        f'v_{alias}="{"~".join(_quote_fields(alias[2:], when, iopv))}";' for alias, iopv in quotes.items()
    ).encode("gbk")

    async def no_bars(*args, **kwargs):
        return []

    monkeypatch.setattr(market_thermometer, "_fetch_public", lambda *args, **kwargs: raw)
    monkeypatch.setattr(tencent_provider.TencentProvider, "get_kline", no_bars)
    monkeypatch.setattr(factory, "MARKET_PROVIDERS", ["tencent"])
    monkeypatch.setattr(factory, "_chain", None)
    monkeypatch.setattr(market_thermometer, "_linked_futures", lambda: {})
    monkeypatch.setattr(market_thermometer, "_cached_etf_flows", lambda: {})
    symbols = [alias[2:] if alias != "sh000001" else alias for alias in quotes]
    by_symbol = await _call(client, headers, "ashare_quotes", symbols=symbols)
    for symbol in symbols:
        expected = (10.0, 1.0, when.isoformat()) if symbol == "510300" else (None, None, None)
        assert tuple(by_symbol[symbol][key] for key in IOPV_FIELDS) == expected

    observations = await _call(client, headers, "ashare_observations", symbols=["510300", "600519", "600000"])
    etfs = await _call(client, headers, "etf_opportunity_pool")
    gold = next(row for row in etfs if row["symbol"] == "518880")
    assert tuple(observations[0][key] for key in IOPV_FIELDS) == (10.0, 1.0, when.isoformat())
    for row in (*observations[1:], gold):
        assert tuple(row[key] for key in IOPV_FIELDS) == (None, None, None)


@pytest.mark.parametrize(
    ("hour", "minute", "pace", "signal"),
    [(10, 0, 4.8, "volume_price_confirm_up"), (15, 5, 0.6, "price_up_volume_down")],
)
async def test_intraday_pace_and_divergence(client, headers, monkeypatch, hour, minute, pace, signal):
    when = datetime(2026, 10, 19, hour, minute, tzinfo=MARKET_TZ)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return when.astimezone(tz)

    async def quotes(symbols):
        return {
            symbol: {
                "price": 10.1,
                "change_pct": 1,
                "volume": 60,
                "turnover_yi": 3,
                "data_timestamp": int(when.timestamp()),
                "data_as_of": when.isoformat(),
                "status": "available",
            }
            for symbol in symbols
        }

    async def bars(*args, **kwargs):
        return [
            KLine(
                adjustment="none",
                timestamp=int((when - timedelta(days=offset)).timestamp()),
                open=10,
                high=10,
                low=10,
                close=10,
                volume=100,
            )
            for offset in range(20, 0, -1)
        ]

    async def stocks():
        return [
            {
                "f12": code,
                "f14": "样本",
                "f2": 10.1,
                "f3": 1,
                "f5": 100,
                "f15": 10.1,
                "f16": 10,
                "f18": 10,
                "f124": int(when.timestamp()),
            }
            for code in ("600000", "000001")
        ], None

    async def index_history(_client, _secid):
        dates = {DAY - timedelta(days=3): 5e8, DAY - timedelta(days=4): 5e8, DAY: 50e8}
        return dates, "https://example.com/index"

    monkeypatch.setattr(market_thermometer, "fetch_autopilot_quotes", quotes)
    monkeypatch.setattr(tencent_provider.TencentProvider, "get_kline", bars)
    monkeypatch.setattr(market_breadth, "datetime", FrozenDatetime)
    monkeypatch.setattr(market_breadth, "fetch_autopilot_quotes", quotes)
    monkeypatch.setattr(market_breadth, "_stock_feeds", stocks)
    monkeypatch.setattr(market_breadth, "_index_history", index_history)
    monkeypatch.setattr(market_breadth, "_CACHE", {})
    monkeypatch.setattr(market_breadth, "_INFLIGHT", {})
    monkeypatch.setattr(market_breadth, "_LAST_SNAPSHOT", None)

    [observation] = await _call(client, headers, "ashare_observations", symbols=["600000"])
    breadth = await _call(client, headers, "market_breadth_sentiment", include_sectors=False)
    summary = await market_breadth.fetch_breadth_summary()
    for row in (observation, breadth, summary):
        assert row["intraday_vol_pace_ratio"] == pace
        assert row["volume_price_divergence"] == signal
    assert observation["vol_ratio_5d"] == pace
    assert breadth["total_turnover_cny"] == 600_000_000
    assert breadth["advancers"] == 2 and breadth["decliners"] == 0


async def test_repeat_thirty_symbol_observations_reuse_kline_cache(monkeypatch):
    when = datetime(2026, 10, 19, 10, tzinfo=MARKET_TZ)
    symbols = [f"{600000 + offset}" for offset in range(30)]
    calls = []
    price, volume = 10, 10

    async def quotes(codes):
        return {
            code: {
                "price": price,
                "change_pct": (price / 10 - 1) * 100,
                "volume": volume,
                "status": "available",
                "data_as_of": when.isoformat(),
                "data_timestamp": when.timestamp(),
            }
            for code in codes
        }

    async def bars(_self, symbol, *, period, limit, adjustment):
        calls.append((symbol, period, limit, adjustment))
        return [
            KLine(
                adjustment=adjustment,
                timestamp=int((when - timedelta(days=offset)).timestamp()),
                open=10,
                high=10,
                low=10,
                close=10,
                volume=100,
            )
            for offset in range(limit - 1, -1, -1)
        ]

    monkeypatch.setattr(factory, "MARKET_PROVIDERS", ["tencent"])
    monkeypatch.setattr(factory, "_chain", None)
    monkeypatch.setattr(chain, "market_now", lambda: when)
    monkeypatch.setattr(tencent_provider.TencentProvider, "get_kline", bars)
    monkeypatch.setattr(market_thermometer, "fetch_autopilot_quotes", quotes)

    cold = await market_thermometer.fetch_symbol_observations(symbols)

    def unexpected_read(*args, **kwargs):
        pytest.fail("settled observations must be read from the prior-day RAM cache")

    monkeypatch.setattr(chain.SeriesStore, "read_bars", unexpected_read)
    warm = await market_thermometer.fetch_symbol_observations(symbols)

    assert cold == warm and all(row["ma20"] == 10 for row in warm)
    price, volume = 11, 25
    updated = await market_thermometer.fetch_symbol_observations(symbols)
    assert all(row["ma20_dist_pct"] == 10 and row["intraday_vol_pace_ratio"] == 2 for row in updated)
    assert all(row["volume_price_divergence"] == "volume_price_confirm_up" for row in updated)
    assert calls == [(symbol, "1d", 22, "none") for symbol in symbols]


async def test_live_quotes_fetch_only_missing_codes_and_expire(monkeypatch):
    stamp = 100.0
    calls = []

    def quotes(symbols):
        calls.append(tuple(symbols))
        return {code: {"status": "available", "price": 10} for code in symbols}

    monkeypatch.setattr(market_thermometer, "_fetch_quotes", quotes)
    monkeypatch.setattr(market_thermometer, "in_market_hours", lambda _: True)
    monkeypatch.setattr(market_thermometer, "time", SimpleNamespace(monotonic=lambda: stamp))
    first = await market_thermometer.fetch_autopilot_quotes(["600000"])
    first["600000"]["price"] = 99
    stamp += 2.0
    warm = await market_thermometer.fetch_autopilot_quotes(["600000", "600001"])
    assert warm["600000"]["price"] == 10
    assert calls == [("600000",), ("600001",)]
    stamp += 2.0
    await market_thermometer.fetch_autopilot_quotes(["600000", "600001"])
    assert calls[-1] == ("600000",)


def _report(period, deducted, **fields):
    return {"REPORT_DATE": period, "KCFJCXSYJLR": deducted, **fields}


async def test_mcp_fundamentals_single_quarter_turnaround_and_roe(client, headers, monkeypatch):
    turnaround_rows = [
        _report("2025-09-30", -6, PARENTNETPROFIT=100),
        _report("2026-03-31", 20),
        _report("2026-09-30 00:00:00", 30, PARENTNETPROFIT=120, TOTAL_EQUITY_PK=1000),
        _report("2025-12-31", 25, PARENTNETPROFIT=160),
        _report("2025-06-30", 4),
        _report("2026-06-30", 10),
        _report("2026-09-30", 999),
        _report("2026-10-19", 999),
    ]
    loss_rows = [
        _report(
            "2026-03-31", -12, DJD_DEDUCTDPNP_YOY="5.123456", PARENTNETPROFIT=-40, ROEJQ=-4, TOTAL_EQUITY_PK=0
        ),
        _report("2025-12-31", -20, PARENTNETPROFIT=80),
        _report("2025-03-31", -10, PARENTNETPROFIT=20),
    ]
    profit_rows = [
        _report("2025-12-31", 45, ROEJQ=9.876543),
        _report("2025-09-30", 12),
        _report("2025-06-30", 5),
    ]
    undisclosed_rows = [_report("2026-09-30", 25, KCFJCXSYJLRTZ=100)]

    code_rows = {
        "600000": turnaround_rows,
        "600001": loss_rows,
        "600002": profit_rows,
        "600003": undisclosed_rows,
        "510300": turnaround_rows,
    }
    quarterly = {
        code: tencent_provider._compute_quarterly_inflection(rows) for code, rows in code_rows.items()
    }
    when = datetime(2026, 10, 19, 10, tzinfo=MARKET_TZ)
    provider = tencent_provider.TencentProvider()

    async def read_fundamentals(symbols):
        funds = {}
        for code in symbols:
            fields = _quote_fields(code, when)
            fields[39], fields[46] = "12", "2"
            funds[code] = (provider._parse_fundamentals(code, fields, quarter_extra=quarterly[code]), False)
        return funds

    monkeypatch.setattr(
        mcp_provider, "get_chain", lambda: SimpleNamespace(get_fundamentals_batch=read_fundamentals)
    )
    result = await _call(client, headers, "ashare_fundamentals", symbols=list(code_rows))
    assert result["unavailable_symbols"] == []
    rows = result["items"]
    fields = (
        "latest_quarter",
        "report_period",
        "deducted_net_profit_yoy_pct",
        "profit_turnaround",
        "roe_ttm",
    )
    assert [tuple(row[field] for field in fields) for row in rows] == [
        ("2026Q3", "2026-09-30", 300.0, True, 18.0),
        ("2026Q1", "2026-03-31", 5.1235, False, 2.0),
        ("2025Q4", "2025-12-31", None, False, 9.8765),
        ("2026Q3", "2026-09-30", None, None, None),
        (None, None, None, None, None),
    ]
    assert [row["profit_turnaround"] for row in rows] == [True, False, False, None, None]
    for row in rows:
        assert isinstance(row["accounting_scope"], str)
        assert set(fields) & set(row["unavailable_fields"]) == {
            field for field in fields if row[field] is None
        }
    assert rows[0]["reporting_period"] == "2026-09-30" and rows[0]["net_profit"] == 120


async def test_radar_recent_events_projects_macro_transmission(client, headers):
    event_radar.init_event_radar_db()
    fixtures = [
        ("加征关税", "", "", "关税与地缘避险", "headwind", ["AU", "518880", "513100"]),
        (
            "Energy wire",
            "OPEC cuts crude output",
            "",
            "原油能源与航运供给",
            "tailwind",
            ["SC", "159981", "EC"],
        ),
        ("Fed cuts rates", "", "bearish", "汇率与全球流动性", "headwind", ["511010", "513180", "AU"]),
        ("Markets await updates", "The weekly briefing is scheduled.", "", None, "neutral", []),
    ]
    with get_db() as db:
        db.executemany(
            """INSERT INTO radar_events
               (id, source, tier, score, title, body, created_at, url, published_at, cluster_key, playbook_json)
               VALUES (?, 'fixture', 'T1', 70, ?, ?, ?, 'https://example.com/radar', '2026-10-19', 'fixture', ?)""",
            [
                (str(index), title, body, 100 + index, json.dumps({"direction": raw_direction}))
                for index, (title, body, raw_direction, *_) in enumerate(fixtures)
            ],
        )

    rows = await _call(client, headers, "radar_recent_events")
    assert len(rows) == len(fixtures)
    for row, (title, _, _, theme, direction, symbols) in zip(reversed(rows), fixtures, strict=True):
        assert row["title"] == title
        assert "body" not in row
        assert row["macro_theme"] == theme and row["direction"] == direction
        assert [asset["symbol"] for asset in row["related_assets"]] == symbols
        for asset in row["related_assets"]:
            assert asset["name"]
            assert asset["asset_kind"] == ("etf" if asset["symbol"].isdigit() else "futures")
            assert asset["impact"] in {"tailwind", "headwind", "neutral"}
    assert [asset["impact"] for asset in rows[-1]["related_assets"]] == ["tailwind", "tailwind", "headwind"]


@pytest.mark.parametrize(
    ("title", "stored_theme", "macro_theme", "direction"),
    [
        ("铜金龙头发布业绩", "资源品、关税与大宗涨价", None, "neutral"),
        ("PBOC raises interest rates", "", "国内宏观稳市与财政货币", "headwind"),
        ("Fed rules out rate cuts", "", "汇率与全球流动性", "neutral"),
        ("美联储宣布今年不降息", "", "汇率与全球流动性", "neutral"),
    ],
)
def test_radar_uses_specific_theme_evidence_and_affirmative_actions(
    title, stored_theme, macro_theme, direction
):
    tags = event_radar.extract_macro_transmission_tags(title, theme=stored_theme)
    assert (tags["macro_theme"], tags["direction"]) == (macro_theme, direction)
    if macro_theme is None:
        assert tags["related_assets"] == []


async def test_gfex_placeholder_reports_walk_back_to_published_day(monkeypatch):
    day, previous = date(2026, 12, 8), date(2026, 12, 7)
    placeholder = {"variety": "总计", "varietyOrder": ""}
    published = {"variety": "碳酸锂小计", "varietyOrder": "lc", "whAbbr": "", "wbillQty": 17, "diff": -2}

    def document(day, row):
        return {"code": "0", "param": {"gen_date": [day]}, "data": [row]}

    def respond(request):
        assert str(request.url) == warehouse_receipts.GFEX_URL
        requested = request.content.decode("ascii").removeprefix("gen_date=")
        assert requested in {"20261208", "20261207"}
        return httpx.Response(
            200, json=document(requested, placeholder if requested == "20261208" else published)
        )

    def gfex_client(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(respond), **kwargs)

    async def not_covered(*args):
        return {"status": "not_covered"}

    monkeypatch.setattr(public_network, "async_client", gfex_client)
    monkeypatch.setattr(futures.exchange_futures, "read_daily", not_covered)
    monkeypatch.setattr(futures.futures_parameters, "read_contract_dates", not_covered)
    monkeypatch.setattr(futures.futures_parameters, "read_exchange_parameters", not_covered)
    assert (
        warehouse_receipts.parse_gfex_report(json.dumps(document("20261208", placeholder)).encode(), day)
        == []
    )
    async with gfex_client() as client:
        missing = await warehouse_receipts.read_report(client, "LC", day, float("inf"))
        reports, attempts = await futures._reports(client, "LC", day, float("inf"))
    assert missing["error_code"] == "report_not_found"
    assert [attempt["error_code"] for attempt in attempts if attempt["source"] == "warehouse_receipt"] == [
        "report_not_found",
        None,
    ]
    overview = await futures_inventory.latest_exchange_tables(["LC"], day)
    for receipt in (reports["warehouse_receipt"], overview["LC"]):
        assert receipt["data_as_of"] == previous.isoformat()
        assert (receipt["quantity"], receipt["change"], receipt["unit"]) == (17, -2, "手")


async def test_supply_chain_bridge_coalesces_and_expires_results(headers, monkeypatch):
    release = asyncio.Event()
    entered = asyncio.Event()
    calls = []
    clock = SimpleNamespace(now=100.0)

    async def read(chain_id, symbol):
        calls.append((chain_id, symbol))
        entered.set()
        await release.wait()
        return {"status": "available", "chains": [{"lead_lag": {"futures_quote_count": 1}}]}

    monkeypatch.setattr(futures_equity_bridge, "_read_supply_chain_bridge", read)
    monkeypatch.setattr(futures_equity_bridge, "in_market_hours", lambda _: True)
    monkeypatch.setattr(swr_cache, "time", SimpleNamespace(monotonic=lambda: clock.now))
    bridge = futures_equity_bridge.fetch_supply_chain_bridge
    first = asyncio.create_task(bridge(symbol="LC"))
    await entered.wait()
    second = asyncio.create_task(bridge(symbol="LC"))
    release.set()
    assert await first == await second
    clock.now += 29.99
    await bridge(symbol="LC")
    await bridge(chain_id="new_energy", symbol="LC")
    assert calls == [(None, "LC"), ("new_energy", "LC")]

    clock.now = 210.01
    await bridge(symbol="LC")
    mcp_provider.reset_tool_telemetry_for_tests()
    await bridge(symbol="LC")
    assert calls[2:] == [(None, "LC"), (None, "LC")]


async def test_supply_chain_with_only_unavailable_quotes_retries(headers, monkeypatch):
    missing = {"lead_lag": {"futures_quote_count": 0}, "equities": [{"price": None}], "margins": []}
    recovered = {**missing, "equities": [{"price": 10}]}
    snapshots = iter([missing, recovered])

    async def read(chain_id, symbol):
        return {"status": "available", "chains": [next(snapshots)]}

    monkeypatch.setattr(futures_equity_bridge, "_read_supply_chain_bridge", read)
    bridge = futures_equity_bridge.fetch_supply_chain_bridge
    assert (await bridge(symbol="LC"))["chains"] == [missing]
    assert (await bridge(symbol="LC"))["chains"] == [recovered]
    assert (await bridge(symbol="LC"))["chains"] == [recovered]
