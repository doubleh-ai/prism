"""Parity must be traceable to comparable, independently dated source observations."""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from test_agent_market_evidence import _snapshot
from test_mcp_provider import call_tool
from test_mcp_provider import mcp_headers as mcp_headers
from test_native_agent_tools import native as native

from server import futures, mcp_provider
from server import futures_fundamental_research as research
from server import futures_global as gl
from server import futures_workspace as workspace

DAY = "2026-12-15"
OLD = "2026-11-20"


def quote(code, price, day=DAY):
    return f'var hq_str_hf_{code}="{price},,,,,,16:00:00,,,,,,{day},,0";'


def fx(day=DAY):
    return f'var hq_str_fx_susdcnh="16:00:00,7.25,,,,,,,7.25,,,,,,,,,{day}";'


@pytest.fixture
def feed(monkeypatch):
    state = SimpleNamespace(lines=[], now=datetime(2026, 12, 15, 16, tzinfo=gl.SHANGHAI))

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return state.now.astimezone(tz)

    def respond(request):
        return httpx.Response(200, content="\n".join(state.lines).encode("gbk"))

    monkeypatch.setattr(gl, "datetime", Clock)
    monkeypatch.setattr(gl, "time", SimpleNamespace(monotonic=lambda: state.now.timestamp()))
    monkeypatch.setattr(workspace, "_now", lambda: state.now)
    monkeypatch.setattr(workspace, "_cards", {})
    monkeypatch.setattr(
        gl.public_network,
        "async_client",
        lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    state.get_history = gl.get_global_history
    monkeypatch.setattr(gl, "get_global_history", AsyncMock(return_value=[]))
    monkeypatch.setattr(futures, "series_history", lambda symbol: None)
    gl.reset_caches()
    mcp_provider.clear_all_swr_caches()
    yield state
    gl.reset_caches()
    mcp_provider.clear_all_swr_caches()


def domestic(symbol, price, day=DAY):
    return {
        "status": "collected",
        "data_as_of": day,
        "source": {"name": "日线"},
        "values": {"quote_unit": futures._QUOTE_UNITS[symbol], "close": price},
    }


@pytest.mark.parametrize(
    ("symbol", "code", "match"),
    [
        ("CU", "CAD", True),
        ("AL", "AHD", True),
        ("NI", "NID", True),
        ("SN", "SND", True),
        ("CU", "ZSD", False),
        ("AL", "ZSD", False),
        ("AO", "AHD", False),
        ("SS", "NID", False),
    ],
)
async def test_same_commodity_in_both_directions(feed, symbol, code, match):
    feed.lines = [quote(code, 10000), fx()]
    reverse = await gl.build_global_card(code, {}, {symbol: [{"close": 80000, "date": DAY}]})
    peer = next(p for p in reverse["domestic_peers"] if p["symbol"] == symbol)
    assert ("沪伦比" in peer["parity_note"]) is match
    assert "实时" not in peer["parity_note"] and "窗口" not in peer["parity_note"]
    linked = gl.enrich_linkage_with_domestic_close(
        await gl.read_global_linkage(symbol), symbol, domestic(symbol, 80000)
    )
    row = linked["items"][0]
    assert row["price"] == 10000 and row["data_as_of"] == DAY
    if match:
        assert row["parity"]["shfe_lme_ratio"] == 8
        assert row["comparison_status"] == "comparable"
    else:
        assert row["parity"] is None and row["comparison_status"] == "reference_only"
        assert row["reason"] and peer["reason"]


@pytest.mark.parametrize("day", [OLD, "2026-12-16", "bad-date", ""])
async def test_pairwise_time_gate_in_mcp_preserves_valid_zero(feed, client, mcp_headers, day):
    feed.lines = [
        quote("OIL", 80),
        quote("CL", 80),
        quote("GC", 2400),
        quote("SI", 30, day),
        quote("HG", 450),
        quote("CAD", 10000, day),
        fx(),
    ]
    data = await call_tool(client, mcp_headers, "global_macro_parity")
    assert [s["value"] for s in data["cross_spreads"] if s["value"] is not None] == ["+0.00 美元/桶"]
    cad = next(row for row in data["items"] if row["code"] == "CAD")
    assert cad["data_as_of"] != DAY and cad["status"] != "collected"
    cu = await call_tool(client, mcp_headers, "global_macro_parity", {"symbol": "CU"})
    assert cu["status"] != "collected"
    assert cu["items"][0]["parity"] is None and cu["items"][0]["reason"]


async def test_refresh_does_not_rejuvenate_other_leg(feed, client, mcp_headers):
    async def read():
        mcp = await call_tool(client, mcp_headers, "global_macro_parity", {"symbol": "CU"})
        tile = next(i for i in gl.cached_universe_benchmarks() if i["code"] == "CAD")["quote_preview"]
        row = mcp["items"][0]
        assert tile["rmb_equiv"] == (row["parity"] or {}).get("rmb_equiv")
        return mcp, row

    feed.lines = [quote("CAD", 10000), fx()]
    data, item = await read()
    assert item["parity"]["rmb_equiv"] == 81925
    feed.now += timedelta(seconds=61)
    feed.lines = []
    data, item = await read()
    assert item["parity"] is None and item["stale"] and data["usdcnh"] is None
    feed.now += timedelta(days=7)
    next_day = feed.now.date().isoformat()
    feed.lines = [quote("CAD", 10500, next_day)]
    await gl.refresh_global_quotes(force=True)
    data, item = await read()
    assert item["price"] == 10500 and item["parity"] is None
    assert data["fx"]["data_as_of"] == DAY and data["fx"]["stale"]
    feed.now += timedelta(days=1)
    feed.lines = [fx(feed.now.date().isoformat())]
    await gl.refresh_global_quotes(force=True)
    data, item = await read()
    assert data["fx"]["data_as_of"] == feed.now.date().isoformat()
    assert item["data_as_of"] == next_day and item["parity"] is None


async def test_native_and_saved_evidence_preserve_quote_fields(
    feed, client, auth_cookies, native, monkeypatch
):
    bars = [
        dict(date=day, close=v, open=v, high=v, low=v, volume=42)
        for day, v in [("2026-12-11", 9000), ("2026-12-14", 9900)]
    ]
    monkeypatch.setattr(gl, "get_global_history", AsyncMock(return_value=bars))
    feed.lines = [quote("CAD", 10000), fx()]
    card = (await client.get("/api/futures/global/CAD/card", cookies=auth_cookies)).json()
    result = await native.tools.execute("futures_intelligence", {"symbol": "HF_CAD"}, "test-quote-days")
    for market in [card["market"]["values"], result["data"]["market"]]:
        assert market["close"] == 10000 and market["volume"] == 0
        assert all(market[key] is None for key in ("open", "high", "low", "prev_settle", "change_pct"))
    _, pages = _snapshot(native, result, "futures_intelligence", DAY)
    excerpt = pages[0]["excerpt"]
    assert "成交量" in excerpt and "0手" in excerpt.replace(" ", "")
    assert "涨跌幅" not in excerpt and "9900" not in excerpt and "42手" not in excerpt.replace(" ", "")
    gl.reset_caches()
    feed.lines = [fx()]
    history = await gl.build_global_card("CAD", {}, {})
    assert history["market"]["data_as_of"] == "2026-12-14"
    assert history["market"]["values"]["prev_settle"] is None
    assert history["market"]["values"]["change_pct"] == 10
    assert history["market"]["values"]["volume"] == 42 and history["parity"] is None


async def test_zinc_never_enters_copper_research_even_without_primary(
    feed, client, auth_cookies, monkeypatch
):
    feed.lines = [quote("ZSD", 3000), fx()]
    bars = [
        dict(date=d, close=80000, open=80000, high=80000, low=80000, volume=100, open_interest=150)
        for d in ("2026-12-14", DAY)
    ]
    monkeypatch.setattr(
        futures, "snapshot", AsyncMock(return_value=futures.analyze("CU", bars, feed.now.isoformat()))
    )
    for name in ("_spread_dimension", "_inventory_dimension", "_basis_dimension"):
        monkeypatch.setattr(workspace.futures_panel, name, AsyncMock(return_value={"status": "unavailable"}))
    monkeypatch.setattr(workspace, "_history", AsyncMock(return_value={"status": "unavailable"}))

    async def read():
        res = await client.get("/api/futures/CU/card", cookies=auth_cookies)
        assert res.status_code == 200
        return res.json()

    card = await read()
    assert card["global_linkage"]["items"][0]["code"] == "ZSD"
    for status in ("collected", "unavailable"):
        card["global_linkage"]["status"] = status
        baseline, evidence, _ = research._research_packet("CU", card)
        assert "26.67" not in json.dumps(baseline)
        assert "ZSD" not in evidence and "26.67" not in evidence
    feed.lines.append(quote("CAD", 10000))
    gl.reset_caches()
    workspace._cards.clear()
    fresh = await read()
    baseline, evidence, _ = research._research_packet("CU", fresh)
    assert "沪伦比" in json.dumps(baseline, ensure_ascii=False)
    assert "CAD" in evidence and "ZSD" not in evidence
    feed.now += timedelta(seconds=61)
    feed.lines = []
    cached = await read()
    assert cached["global_linkage"]["items"][0]["parity"] is None
    for old in (fresh, cached):
        assert "CAD" not in research._research_packet("CU", old)[1]
    feed.now += timedelta(seconds=61)
    feed.lines = [line.replace("16:00:00", "16:02:02") for line in (quote("CAD", 12500), fx())]
    recovered = await read()
    assert recovered["global_linkage"]["items"][0]["parity"]["shfe_lme_ratio"] == 6.4
    assert futures.snapshot.await_count == 2  # Two cold cards. Neither cached hit refetched the daily series.


@pytest.mark.parametrize("leg", [0, 1])
@pytest.mark.parametrize("clock", ["09:00:00", "16:00:01", "not-a-time"])
async def test_source_clock_cannot_be_replaced_by_acquisition_time(feed, leg, clock):
    feed.lines = [quote("CAD", 10000), fx()]
    feed.lines[leg] = feed.lines[leg].replace("16:00:00", clock)
    row = (await gl.read_global_linkage("CU"))["items"][0]
    assert row["parity"] is None and row["reason"]


@pytest.mark.parametrize("day", [OLD, "2026-12-16", "2026-02-29", "", None])
async def test_fx_cannot_be_inferred_from_collection_day(feed, day):
    feed.lines = [quote("OIL", 80), quote("CL", 80)]
    if day is not None:
        feed.lines.append(fx(day))
    data = await gl.read_global_linkage("SC")
    assert data["usdcnh"] is None and data["fx"]["status"] != "collected"
    assert all(row["parity"] is None and row["reason"] for row in data["items"])
    assert data["cross_spreads"][0]["value"] == "+0.00 美元/桶"


def test_domestic_leg_does_not_borrow_an_unrelated_source_day():
    snapshot = {
        "series_status": "collected",
        "source": {"name": "日线", "url": "https://example.test/quotes"},
        "latest": {"close": 80000},
        "data_as_of": DAY,
    }
    assert workspace._market(snapshot, "CU", datetime.fromisoformat(DAY).date())["status"] == "unavailable"


async def test_only_same_day_domestic_close_and_compatible_units(feed):
    feed.lines = [quote("CL", 80), quote("OIL", 80), quote("NG", 3), fx()]
    raw = await gl.read_global_linkage("SC")

    def compare(market):
        return gl.enrich_linkage_with_domestic_close(raw, "SC", market)["items"][0]

    current = domestic("SC", 580)
    assert compare(current)["parity"]["spread"] == 0
    assert "持平" in compare(current)["parity"]["note"]
    for change in (
        {"data_as_of": OLD},
        {"data_as_of": None},
        {"stale": True},
        {"source": None},
        {"values": {"close": 580, "quote_unit": "元/吨"}},
        {"values": {"close": 580, "quote_unit": "元/桶", "series_symbol": "BU0"}},
        {"status": "unavailable"},
    ):
        row = compare({**current, **change})
        assert row["parity"] is None and row["reason"]
    card = await gl.build_global_card("CL", {}, {"SC": [{"close": 580, "date": OLD}]})
    assert all(r["parity"] is None for r in card["domestic_peers"])
    assert card["domestic_peers"][0]["domestic_as_of"] == OLD
    assert (await gl.build_global_card("NG", {}, {}))["cross_spreads"] == []
    raw["items"][0]["quote_unit"] = "美元/吨"
    assert compare(current)["parity"] is None


async def test_silver_uses_taxed_anchor_and_does_not_compare_with_silicon(feed):
    feed.lines = [quote("SI", 30), fx()]
    raw = await gl.read_global_linkage("AG")
    row = gl.enrich_linkage_with_domestic_close(raw, "AG", domestic("AG", 8000))["items"][0]
    parity = row["parity"]
    assert parity["rmb_unit"] == "元/千克"
    assert parity["spread_anchor"] == round(parity["rmb_equiv"] * 1.13, 1)
    assert parity["spread"] == round(8000 - parity["spread_anchor"], 1)
    assert (await gl.read_global_linkage("SI"))["status"] == "not_applicable"


async def test_invalid_quote_does_not_borrow_bar_date_or_create_todays_receipt(feed, native, monkeypatch):
    feed.lines = [quote("CAD", 10000, "bad-day"), fx()]
    monkeypatch.setattr(gl, "get_global_history", AsyncMock(return_value=[{"date": OLD, "close": 9900}]))
    result = await native.tools.execute("futures_intelligence", {"symbol": "HF_CAD"}, "test-bad-date")
    market = result["data"]["market"]
    assert market["status"] == "unavailable" and market["data_as_of"] is None
    assert not result.get("data_snapshot") and not result["data"]["parity"]


async def test_later_same_day_price_does_not_refresh_expired_fx(feed):
    feed.lines = [quote("CAD", 10000), fx()]
    first = await gl.read_global_linkage("CU")
    feed.now += timedelta(seconds=59)
    feed.lines = [quote("CAD", 10500).replace("16:00:00", "16:00:59")]
    await gl.refresh_global_quotes(force=True)
    feed.now += timedelta(seconds=1)
    current = await gl.read_global_linkage("CU")
    assert current["fx"]["collected_at"] == first["fx"]["collected_at"]
    assert current["fx"]["stale"] and current["usdcnh"] is None
    assert current["items"][0]["price"] == 10500
    assert not current["items"][0]["stale"] and current["items"][0]["parity"] is None


def history_rows(last, count=20):
    rows = []
    while len(rows) < count:
        if last.weekday() < 5:
            rows.append({"date": last.isoformat(), "close": 119 - len(rows)})
        last -= timedelta(days=1)
    return rows[::-1]


async def test_future_history_never_enters_cache_or_becomes_fallback(feed, monkeypatch):
    feed.lines = [fx()]
    valid = history_rows(feed.now.date())
    raw = [*valid, {"date": "20261215", "close": 2}, {"date": "2026-12-16", "close": 1}]
    calls = []

    def respond(request):
        if str(request.url).startswith(gl.SINA_HF_KLINE_URL):
            calls.append(request.url.path)
            return httpx.Response(200, text="callback(" + json.dumps(raw) + ")")
        return httpx.Response(200, content="\n".join(feed.lines).encode("gbk"))

    monkeypatch.setattr(gl, "get_global_history", feed.get_history)
    monkeypatch.setattr(
        gl.public_network,
        "async_client",
        lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    card = await gl.build_global_card("CAD", {}, {})
    assert card["percentiles"]["close_pct_5y"] == 100
    stored = gl._history_cache["CAD"][1]
    assert [b["date"] for b in stored] == [b["date"] for b in valid]
    assert await gl.get_global_history("CAD") == stored and len(calls) == 1
    preview = next(r["quote_preview"] for r in gl.cached_universe_benchmarks() if r["code"] == "CAD")
    assert preview["close"] == 119 and preview["data_as_of"] == DAY
    assert preview["percentiles_as_of"] == DAY and preview["pct_5y"] == 100


@pytest.mark.parametrize(
    "days,offset,reverse,expected", [(20, 0, False, 100), (20, 365, True, 0), (19, 0, False, None)]
)
async def test_visible_history_matches_mcp_research_and_native(
    feed, client, mcp_headers, native, monkeypatch, days, offset, reverse, expected
):
    end = feed.now.date() - timedelta(days=offset)
    rows = history_rows(end, days)
    if reverse:
        for row in rows:
            row["close"] = 219 - row["close"]
    rows.extend([{"date": "2026-12-40", "close": 1}, {"date": "2026-12-16", "close": 1}])
    rows = [dict(b, high=b["close"], low=b["close"], open=b["close"]) for b in rows]
    gl._history_cache["CAD"] = (gl.time.monotonic(), rows)
    monkeypatch.setattr(gl, "get_global_history", feed.get_history)
    feed.lines = [quote("CAD", 119), fx()]
    day = end.isoformat() if expected is not None else None
    tool = await native.tools.execute("futures_intelligence", {"symbol": "HF_CAD"}, "cutoff")
    pct = tool["data"]["percentiles"]
    assert pct.get("close_pct_5y") == expected and pct.get("data_as_of") == day
    preview = next(r["quote_preview"] for r in gl.cached_universe_benchmarks() if r["code"] == "CAD")
    mcp = await call_tool(client, mcp_headers, "global_macro_parity", {"symbol": "CU"})
    card = {"symbol": "CU", "market": domestic("CU", 952), "global_linkage": gl.cached_linkage("CU")}
    _, evidence, _ = research._research_packet("CU", card)
    for row in (preview, mcp["items"][0], json.loads(evidence)["global_linkage"]["items"][0]):
        assert row["data_as_of"] == DAY
        assert row["pct_5y"] == expected
        assert row["percentiles_as_of"] == day
        assert row["span_label"] == pct.get("span_label")
    assert len(await gl.get_global_history("CAD")) == days


@pytest.mark.parametrize("stamp", [None, "2026-02-30", "2026-12-16"])
async def test_cached_percentage_requires_its_own_date(feed, stamp):
    feed.lines = [quote("CAD", 119), fx()]
    link = await gl.read_global_linkage("CU")
    link["items"][0].update(pct_5y=87, percentiles_as_of=stamp)
    card = {"symbol": "CU", "market": domestic("CU", 952), "global_linkage": link}
    row = gl.research_linkage(card)["items"][0]
    assert row["pct_5y"] is None and row["percentiles_as_of"] is None
    assert row["comparison_status"] == "comparable"


async def test_cached_link_cannot_import_a_rank_after_the_research_cutoff(feed):
    feed.lines = [quote("CAD", 119), fx()]
    gl._history_cache["CAD"] = (gl.time.monotonic(), history_rows(feed.now.date()))
    link = await gl.read_global_linkage("CU")
    card = {
        "symbol": "CU",
        "generated_at": (feed.now - timedelta(days=1)).isoformat(),
        "market": domestic("CU", 952),
        "global_linkage": link,
    }
    assert gl.research_linkage(card) is None
    assert link["items"][0]["pct_5y"] == 100


def test_cached_rank_detects_revision_inside_window(feed):
    rows = history_rows(feed.now.date())
    assert gl.futures_signals.percentiles(rows)["close_pct_5y"] == 100
    for i, row in enumerate(rows):
        if i not in (0, 10, 18, 19):
            row["close"] = 200
    assert gl.futures_signals.percentiles(rows)["close_pct_5y"] == 15.8


def test_rank_cache_keeps_open_interest_and_invalid_prices_distinct(feed):
    rows = history_rows(feed.now.date())
    for i, row in enumerate(rows):
        row["open_interest"] = i + 1
    rows[0]["close"] = 1
    assert gl.futures_signals.percentiles(rows)["open_interest_pct_rank"] == 100
    rows[3]["open_interest"] = 100
    assert gl.futures_signals.percentiles(rows)["open_interest_pct_rank"] == 94.7
    rows[0]["open_interest"] = True
    assert gl.futures_signals.percentiles(rows)["open_interest_pct_rank"] is None
    rows[0]["open_interest"] = 1
    rows[0]["close"] = True
    assert gl.futures_signals.percentiles(rows) == {}


@pytest.mark.parametrize(
    "code,local,overseas", [("SI", "工业硅", "白银"), ("SM", "锰硅", "豆粕"), ("C", "玉米", "玉米")]
)
async def test_native_examples_match_the_instrument_and_link(
    feed, native, monkeypatch, code, local, overseas
):
    feed.lines = [quote(code, 30), fx()]
    bars = [
        dict(b, open=b["close"], high=b["close"], low=b["close"], volume=100, open_interest=100)
        for b in history_rows(feed.now.date(), 2)
    ]
    monkeypatch.setattr(
        futures, "snapshot", AsyncMock(return_value=futures.analyze(code, bars, feed.now.isoformat()))
    )
    for name in ("_spread_dimension", "_inventory_dimension", "_basis_dimension"):
        monkeypatch.setattr(workspace.futures_panel, name, AsyncMock(return_value={"status": "unavailable"}))
    monkeypatch.setattr(workspace, "_history", AsyncMock(return_value={"status": "unavailable"}))
    name = "futures_intelligence"
    definition = next(d for d in native.tools.definitions() if d["name"] == name)
    for symbol, label, key in [(code, local, "symbol"), ("HF_" + code, overseas, "global")]:
        result = await native.tools.execute(name, {"symbol": symbol}, "target-" + symbol)
        assert label in result["data"]["name"]
        assert result["call"]["target"]["href"] == f"/futures?{key}={code}"
    assert f"HF_{code}=" in definition["description"]
    hint = definition["input_schema"]["properties"]["symbol"]["description"]
    assert f"{code}={local}" in hint and f"HF_{code}" in hint
