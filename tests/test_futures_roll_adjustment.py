"""Distinguish changes in a continuous contract from roll-adjusted returns."""

from copy import deepcopy
from datetime import date, timedelta

import pytest

from server import futures, futures_signals, futures_workspace, market_thermometer


def roll_bars(*, interest=125, close=103.5, roll_day=24):
    start = date(2026, 1, 1)
    return [
        {
            "date": (start + timedelta(days=index)).isoformat(),
            "open": 103.5 if index >= roll_day else 100,
            "close": close if index >= roll_day else 100,
            "high": 105 if index >= roll_day else 101,
            "low": 99,
            "open_interest": interest if index >= roll_day else 100,
            "volume": 10,
        }
        for index in range(25)
    ]


def test_futures_analyze_keeps_raw_price_and_rank_with_flat_intraday_roll(monkeypatch):
    bars = roll_bars()
    original = deepcopy(bars)
    raw_rank = futures_signals.percentiles(bars)["close_pct_5y"]
    snapshot = futures.analyze("CU", bars, "2026-01-25T16:00:00+08:00")
    technical = snapshot["technical"]
    assert technical["change_pct"] == technical["raw_ret_20d_pct"] == 3.5
    assert technical["roll_event_detected"] is True
    assert technical["roll_events_20d"] == [{"date": bars[-1]["date"], "gap_pct": 3.5, "oi_jump_pct": 25}]
    assert technical["roll_adjusted_change_pct"] == technical["roll_adjusted_ret_20d_pct"] == 0
    assert snapshot["latest"]["close"] == 103.5 and bars == original

    monkeypatch.setattr(futures, "series_history", lambda symbol: bars if symbol == "CU" else [])
    monkeypatch.setattr(futures_signals, "_PERCENTILES_CACHE", {})
    universe = {row["symbol"]: row for row in futures_workspace.universe()["products"]}
    [vane] = market_thermometer.extract_futures_wind_vane({"CU": universe["CU"]})
    assert vane["price"] == 103.5 and vane["pct_5y"] == raw_rank
    assert vane["roll_event_detected"] and vane["roll_adjusted_change_pct"] == 0
    assert vane["roll_adjusted_ret_20d_pct"] == 0


def test_preserves_intraday_move_and_requires_open_interest_jump():
    roll = futures.compute_roll_adjusted_metrics(roll_bars(close=104.535))
    assert roll["roll_adjusted_change_pct"] == roll["roll_adjusted_ret_20d_pct"] == 1
    plain = futures.compute_roll_adjusted_metrics(roll_bars(interest=110))
    assert plain["roll_adjusted_ret_20d_pct"] == plain["raw_ret_20d_pct"] == 3.5
    assert plain["roll_events_20d"] == [] and plain["roll_event_detected"] is False


@pytest.mark.parametrize("roll_day", [2, 4])
def test_roll_before_the_twenty_day_baseline_does_not_change_return(roll_day):
    adjusted = futures.compute_roll_adjusted_metrics(roll_bars(roll_day=roll_day))
    assert not adjusted["roll_event_detected"] and adjusted["roll_adjusted_ret_20d_pct"] == 0
