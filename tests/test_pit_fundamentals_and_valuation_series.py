"""Verify disclosure fences and point-in-time ranks using synthetic data only."""

from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from server import mcp_provider, public_network
from server.database import get_db
from server.market import valuation_percentiles
from server.market.clock import market_timestamp
from server.market.models import Fundamentals
from server.market.pit_disclosure import is_report_visible_as_of, statutory_available_date
from server.market.series_store import SeriesStore

_SYMBOL = "600519"
_ANCHOR = "2026-02-15"


@pytest.mark.parametrize(
    ("period", "deadline"),
    [
        ("2025-03-31", "2025-04-30"),
        ("2025-06-30", "2025-08-31"),
        ("2025-09-30", "2025-10-31"),
        ("2025-12-31", "2026-04-30"),
    ],
)
def test_statutory_visibility_boundary(period, deadline):
    end = date.fromisoformat(deadline)
    assert statutory_available_date(date.fromisoformat(period)) == end
    assert not is_report_visible_as_of(period, end - timedelta(days=1))
    assert is_report_visible_as_of(period, end)


def current_fundamentals(monkeypatch, **changes):
    fund = Fundamentals(
        **(
            {
                "ticker": _SYMBOL,
                "report_period": "2025-12-31",
                "reporting_period": "2025-12-31",
                "timestamp": market_timestamp("2026-06-01"),
                "net_profit": 5_000_000,
                "revenue": 9_000_000,
                "roe": 12.0,
                "pe_ttm": 20.0,
                "pb": 3.0,
                "source": "fixture",
            }
            | changes
        )
    )
    read = AsyncMock(return_value={_SYMBOL: (fund, False)})
    monkeypatch.setattr(mcp_provider, "get_chain", lambda: SimpleNamespace(get_fundamentals_batch=read))


def history_source(monkeypatch, responses):
    calls = []

    def dispatch(request):
        calls.append(request)
        assert request.url.params["reportName"] == "RPT_F10_FINANCE_MAINFINADATA"
        assert f"(REPORT_DATE<='{_ANCHOR}')" in request.url.params["filter"]
        if responses is None:
            raise httpx.ConnectError("fixture upstream unavailable", request=request)
        return httpx.Response(200, json={"result": {"pages": 1, "data": responses}})

    monkeypatch.setattr(
        public_network,
        "async_client",
        lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(dispatch)),
    )
    return calls


async def test_as_of_excludes_annual_report_when_history_unavailable(monkeypatch):
    current_fundamentals(monkeypatch)
    history_source(monkeypatch, None)
    normal = await mcp_provider.ashare_fundamentals([_SYMBOL])
    assert normal["items"][0]["net_profit"] == 5_000_000 and "as_of" not in normal

    args = mcp_provider.FundamentalsArgs(symbols=[_SYMBOL], as_of=_ANCHOR)
    result = await mcp_provider.ashare_fundamentals(**args.model_dump())
    [row] = result["items"]
    assert row["status"] == "pit_filtered_unavailable" and row["pit_verified"] is False
    assert row["as_of"] == _ANCHOR and row["pit_excluded_report_period"] == "2025-12-31"
    assert all(row[key] is None for key in ("net_profit", "revenue", "report_period", "pe_ttm", "pb"))
    assert result["unavailable_symbols"] == [_SYMBOL]
    with get_db() as db:
        assert db.execute("SELECT 1 FROM sqlite_schema WHERE name='pit_fundamentals'").fetchone() is None


async def test_disclosed_history_is_cached_separately_and_excludes_later_revision(monkeypatch):
    current_fundamentals(monkeypatch)
    calls = history_source(
        monkeypatch,
        [
            {"REPORT_DATE": "2025-12-31", "NOTICE_DATE": "2026-03-01", "PARENTNETPROFIT": 777},
            {
                "REPORT_DATE": "2025-09-30",
                "NOTICE_DATE": "2025-10-25",
                "UPDATE_DATE": "2026-02-20",
                "PARENTNETPROFIT": 999,
            },
            {
                "REPORT_DATE": "2025-09-30",
                "NOTICE_DATE": "2025-10-25",
                "PARENTNETPROFIT": 123,
                "TOTALOPERATEREVE": 456,
                "ROEJQ": 10.5,
            },
        ],
    )
    result = await mcp_provider.ashare_fundamentals([_SYMBOL], as_of=_ANCHOR)
    assert await mcp_provider.ashare_fundamentals([_SYMBOL], as_of=_ANCHOR) == result
    [row] = result["items"]
    assert row["report_period"] == "2025-09-30" and row["pit_verified"] is True
    assert row["net_profit"] == 123 and row["revenue"] == 456 and row["pe_ttm"] is None
    assert row["notice_date"] == "2025-10-25" and row["pit_excluded_report_period"] == "2025-12-31"
    assert SeriesStore().path.is_file() and len(calls) == 1


async def test_explicit_notice_permits_statement_and_fences_future_multiples(monkeypatch):
    current_fundamentals(monkeypatch, notice_date=_ANCHOR)
    calls = history_source(monkeypatch, None)
    [row] = (await mcp_provider.ashare_fundamentals([_SYMBOL], as_of=_ANCHOR))["items"]
    assert row["pit_verified"] is True and row["net_profit"] == 5_000_000
    assert row["pe_ttm"] is None and row["data_timestamp"] is None and not calls


def expected_rank(values, current):
    less = sum(value < current for value in values)
    tied = sum(value == current for value in values)
    return round(100 * (less + (tied - 1) / 2) / (len(values) - 1), 1)


async def test_pit_series_reuses_observations_and_ranks_only_data_known_each_day(monkeypatch):
    start = date(2024, 1, 1)
    sessions = [
        (start + timedelta(days=offset)).isoformat()
        for offset in range(430)
        if (start + timedelta(days=offset)).weekday() < 5
    ]
    history = [
        {"TRADE_DATE": day, "PE_TTM": 10 + index, "PB_MRQ": 500 - index, "DIVIDEND_YIELD_TTM": index % 7}
        for index, day in enumerate(sessions)
    ]
    unpublished = {**history[-7], "PE_TTM": 1, "NOTICE_DATE": sessions[-6]}
    history_read = AsyncMock(return_value=[*history, unpublished])
    distributions = AsyncMock(return_value=[])
    monkeypatch.setattr(valuation_percentiles, "fetch_datacenter_rows", history_read)
    monkeypatch.setattr(valuation_percentiles, "fetch_cash_distributions", distributions)
    monkeypatch.setattr(
        public_network,
        "async_client",
        lambda **_: httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: pytest.fail("unexpected network request"))
        ),
    )
    query = {"symbols": [_SYMBOL], "as_of": sessions[-1]}
    [default] = (await valuation_percentiles.fetch_equity_valuation_percentiles(**query))["items"]
    [expanded] = (await valuation_percentiles.fetch_equity_valuation_percentiles(**query, history_days=10))[
        "items"
    ]
    assert "pit_series" not in default
    series = expanded.pop("pit_series")
    assert expanded == default and history_read.await_count == distributions.await_count == 1
    assert [item["date"] for item in series] == sessions[-10:]
    for index, record in enumerate(series, start=len(history) - 10):
        assert record["pe_ttm_percentile_5y"] == 100
        assert record["pb_percentile_5y"] == 0
        values = [row["DIVIDEND_YIELD_TTM"] for row in history[: index + 1]]
        assert record["dividend_yield_percentile_5y"] == expected_rank(values, values[-1])


def _quarter(period, notice, amount, direct=None, *, revision=None):
    return dict(
        SECURITY_CODE=_SYMBOL,
        REPORT_DATE=period,
        NOTICE_DATE=notice,
        UPDATE_DATE=revision or notice,
        KCFJCXSYJLR=amount,
        DJD_DEDUCTDPNP_YOY=direct,
    )


def _quarter_sample():
    return [
        _quarter("2026-09-30", "2026-10-25", 130),
        _quarter("2026-06-30", "2026-08-23", 110),
        _quarter("2025-09-30", "2025-10-25", 100),
        _quarter("2025-06-30", "2025-08-23", 90),
    ]


async def test_stale_auxiliary_does_not_invalidate_independent_quarter(monkeypatch):
    rows = _quarter_sample()
    rows[0]["DJD_DEDUCTDPNP_YOY"] = 0
    row = await _dated_row(monkeypatch, rows, extra={"reporting_period": "2025-12-31", "net_profit": 17})
    assert not row["stale"] and row["reporting_period"] == "2026-09-30"
    assert row["net_profit"] is None and row["deducted_net_profit_yoy_pct"] == 0


def test_full_batch_retains_inputs_for_previous_quarter(monkeypatch):
    import json
    from urllib.parse import parse_qs, urlsplit

    from server.market import tencent_provider
    from server.market.pit_disclosure import quarterly_evidence

    codes = [f"60000{i}" for i in range(5)]
    series = [
        ("2027-03-31", "2027-04-27", 35),
        ("2026-12-31", "2027-04-26", 160),
        ("2026-09-30", "2026-10-25", 120),
        ("2026-06-30", "2026-08-01", 90),
        ("2026-03-31", "2026-04-25", 30),
        ("2025-12-31", "2026-04-24", 130),
        ("2025-09-30", "2025-10-25", 110),
    ]
    rows = [dict(_quarter(*args), SECURITY_CODE=code) for args in series for code in codes]

    def fetch(req, timeout):
        size = int(parse_qs(urlsplit(req.full_url).query)["pageSize"][0])
        return json.dumps({"result": {"data": rows[:size]}}).encode()

    monkeypatch.setattr(tencent_provider, "_fetch_public", fetch)
    batch = tencent_provider._fetch_eastmoney_quarterly_batch(codes, 2)
    for code in codes:
        facts = quarterly_evidence(batch[code]["quarterly_filings"], code, date(2027, 4, 28))
        assert {p["period"]: p["value"] for p in facts}["2026-12-31"] == 100


async def _dated_row(monkeypatch, rows, *, extra=None, anchor="2026-11-10", history=None):
    from server.market.tencent_provider import TencentProvider, _compute_quarterly_inflection

    fund = TencentProvider()._parse_fundamentals(
        _SYMBOL, [], fin_extra=extra, quarter_extra=_compute_quarterly_inflection(rows)
    )
    read = AsyncMock(return_value={_SYMBOL: (fund, False)})
    monkeypatch.setattr(mcp_provider, "get_chain", lambda: SimpleNamespace(get_fundamentals_batch=read))
    monkeypatch.setattr(mcp_provider, "fetch_pit_fundamentals", AsyncMock(return_value=history or {}))
    return (await mcp_provider.ashare_fundamentals([_SYMBOL], as_of=anchor))["items"][0]


@pytest.mark.parametrize("field", ["NOTICE_DATE", "UPDATE_DATE"])
@pytest.mark.parametrize("stamp", ["2026-12-01", "bad-date"])
async def test_yoy_needs_every_dated_input_but_direct_zero_is_independent(monkeypatch, field, stamp):
    rows = _quarter_sample()
    rows[-1][field] = stamp
    metric = "deducted_net_profit_yoy_pct"
    missing = await _dated_row(monkeypatch, rows)
    assert missing[metric] is None and metric in missing["unavailable_fields"]
    rows[0]["DJD_DEDUCTDPNP_YOY"] = 0
    direct = await _dated_row(monkeypatch, rows)
    assert direct[metric] == 0
    fact = direct["quarterly_evidence"][0]
    assert fact["method"] == "direct" and len(fact["inputs"]) == 1


async def test_quarterly_revision_order_and_tie_do_not_pick_first_row(monkeypatch):
    rows = _quarter_sample()
    derived = await _dated_row(monkeypatch, rows)
    metric = "deducted_net_profit_yoy_pct"
    assert derived[metric] == 100
    assert len(derived["quarterly_evidence"][0]["inputs"]) == 4
    old = dict(rows[0], DJD_DEDUCTDPNP_YOY=-2)
    for revision, expected in [
        ("2026-11-05", 2),
        ("2026-12-01", -2),
        ("2026-10-25", None),
        ("invalid", None),
    ]:
        new = dict(old, UPDATE_DATE=revision, DJD_DEDUCTDPNP_YOY=2)
        for order in [[new, old], [old, new]]:
            row = await _dated_row(monkeypatch, order)
            assert row[metric] == expected
    extra = {"reporting_period": "2026-12-31", "net_profit": 17}
    row = await _dated_row(monkeypatch, [old], extra=extra)
    assert row[metric] == -2 and row["net_profit"] is None


async def test_historical_quarter_query_covers_prior_ytd_and_independent_direct_zero(monkeypatch):
    from server import ashare_calendar
    from server.market.pit_disclosure import fetch_pit_fundamentals

    rows = [
        _quarter("2026-12-31", "2027-03-31", 170),
        _quarter("2026-09-30", "2026-10-25", 130),
        _quarter("2025-12-31", "2026-03-31", 130),
        _quarter("2025-09-30", "2025-10-25", 100),
    ]

    async def request(*args, filters):
        lower = filters.split("'")[1]
        return [row for row in rows if row["REPORT_DATE"] >= lower]

    monkeypatch.setattr(ashare_calendar, "fetch_datacenter_rows", request)
    for day in [3, 4]:
        fund = (await fetch_pit_fundamentals([_SYMBOL], date(2027, 4, day)))[_SYMBOL]
        assert fund.deducted_net_profit_yoy_pct == 33.3333
    rows[:] = [_quarter("2026-12-31", "2027-03-31", None, 0)]
    fund = (await fetch_pit_fundamentals([_SYMBOL], date(2027, 4, 5)))[_SYMBOL]
    assert fund.deducted_net_profit_yoy_pct == 0


async def test_historical_bundle_cannot_overwrite_or_redate_an_independent_fact(monkeypatch):
    from server.market.pit_disclosure import _latest_visible_summary

    direct = dict(_quarter_sample()[0], DJD_DEDUCTDPNP_YOY=0)
    late = {"reporting_period": "2026-12-31", "net_profit": 999}
    for other, expected in [(None, 0), (3, None)]:
        prior = dict(direct, KCFJCXSYJLR=None, DJD_DEDUCTDPNP_YOY=other, PARENTNETPROFIT=34)
        history = _latest_visible_summary([prior], _SYMBOL, date(2026, 11, 10))
        item = await _dated_row(monkeypatch, [direct], extra=late, history={_SYMBOL: history})
        assert item["deducted_net_profit_yoy_pct"] == expected
        assert item["net_profit"] == 34
    newer = dict(direct, UPDATE_DATE="2026-11-05", PARENTNETPROFIT=200, DJD_DEDUCTDPNP_YOY=1)
    older = dict(direct, PARENTNETPROFIT=100)
    for order in [[newer, older], [older, newer]]:
        item = await _dated_row(monkeypatch, order)
        assert item["deducted_net_profit_yoy_pct"] == 1
        assert item["net_profit"] != 100 and item["revision_date"] == "2026-11-05"


@pytest.mark.parametrize(
    "patch",
    [
        {"ticker": "600998"},
        {"revision_date": "2026-12-01"},
        {"notice_date": "2026-12-01"},
        {"stale": True},
        {"latest_quarter": "2026Q1"},
        {"deducted_net_profit_yoy_pct": None},
        {"quarterly_filings": None},
    ],
)
async def test_untrusted_historical_cache_requires_new_source(monkeypatch, patch):
    import time

    from server import ashare_calendar
    from server.market.pit_disclosure import _latest_visible_summary, fetch_pit_fundamentals

    anchor = date(2026, 11, 10)
    valid = _latest_visible_summary(_quarter_sample(), _SYMBOL, anchor)
    store = SeriesStore()
    store.write_pit_fundamentals(_SYMBOL, anchor, valid.model_copy(update=patch), int(time.time()))
    read = AsyncMock(return_value=[])
    monkeypatch.setattr(ashare_calendar, "fetch_datacenter_rows", read)
    assert not await fetch_pit_fundamentals([_SYMBOL], anchor)
    read.assert_awaited_once()
