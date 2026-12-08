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
