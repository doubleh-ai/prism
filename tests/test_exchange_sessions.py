"""Offline exchange notices and independent closed-date oracles."""

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from server import market_thermometer as tape
from server.market import trading_sessions as sessions
from server.market.clock import MARKET_TZ


def test_calendar_annual_warning_is_per_exchange_and_point_in_time(monkeypatch):
    coverage = sessions.calendar_coverage
    assert coverage(date(2026, 11, 30))["state"] == "ok"
    assert coverage(date(2026, 12, 1))["venues"]["bj"] == {
        "state": "expiring",
        "through": "2026-12-31",
        "days_left": 30,
        "prior_sessions": 20,
    }
    notices = tuple((m, 2027, "2026-12-20", "synthetic", "0101") for m in sessions.MARKETS)
    original = sessions._NOTICES
    monkeypatch.setattr(sessions, "_NOTICES", original + notices[:2])
    assert coverage(date(2026, 12, 20))["venues"]["sh"]["state"] == "expiring"
    partial = coverage(date(2026, 12, 21))
    assert partial["state"] == "expiring"
    assert partial["venues"]["sh"]["through"] == "2027-12-31"
    assert coverage(date(2027, 1, 4))["venues"]["bj"]["state"] == "unknown"
    monkeypatch.setattr(sessions, "_NOTICES", original + notices)
    assert coverage(date(2026, 12, 21))["state"] == "ok"
    for market in sessions.MARKETS:
        day = date(2027, 1, 4)
        assert sessions.session_evidence(market, day)["previous_open"] == "2026-12-31"
        assert len(sessions.prior_sessions(market, day, 20)) == 20
    for invalid in ("0230", "0101 0101", "0102", "not-a-date"):
        monkeypatch.setattr(
            sessions, "_NOTICES", original + (("sh", 2027, "2026-12-20", "synthetic", invalid),)
        )
        assert sessions.is_open("sh", date(2027, 1, 4)) is None
        assert coverage(date(2026, 12, 31))["venues"]["sh"]["days_left"] == 0


def test_notice_windows_and_holes():
    weekdays = [date(2026, 1, 1) + timedelta(days=k) for k in range(349)]
    weekdays = [d for d in weekdays if d.weekday() < 5]
    closed = {
        (1, 1),
        (1, 2),
        (2, 16),
        (2, 17),
        (2, 18),
        (2, 19),
        (2, 20),
        (2, 23),
        (4, 6),
        (5, 1),
        (5, 4),
        (5, 5),
        (6, 19),
        (9, 25),
        (10, 1),
        (10, 2),
        (10, 5),
        (10, 6),
        (10, 7),
    }
    opens = [d for d in weekdays if (d.month, d.day) not in closed]
    assert len(opens[20:]) == 210

    def bar(day):
        return SimpleNamespace(
            timestamp=datetime(day.year, day.month, day.day, 15, tzinfo=MARKET_TZ).timestamp(),
            close=10,
            volume=100,
        )

    for market in sessions.MARKETS:
        invalid_weekdays = invalid_quotes = 0
        for i, current in enumerate(opens[20:]):

            def status(window):
                return tape._history_status(list(map(bar, window)), current.isoformat(), False, market)

            window = opens[i : i + 20]
            assert status(window) == "complete"
            assert status(window[:-2] + window[-1:]) != "complete"
            assert status(window[:-1] + window[-2:-1]) == "coverage_gap"
            assert status(window[:1] + window) == "coverage_gap"
            index = weekdays.index(current)
            fake = weekdays[index - 20 : index]
            if fake != window:
                assert status(fake) == "coverage_gap"
                invalid_weekdays += 1
        for i, current in enumerate(weekdays[20:]):
            if current not in opens:
                assert (
                    tape._history_status(
                        list(map(bar, weekdays[i : i + 20])), current.isoformat(), False, market
                    )
                    != "complete"
                )
                invalid_quotes += 1
        assert (invalid_weekdays, invalid_quotes) == (101, 17)


def test_calendar_provenance_and_revision_cutoff(monkeypatch):
    day = date(2026, 1, 5)
    for market in sessions.MARKETS:
        receipt = sessions.session_evidence(market, day)
        assert receipt["previous_open"] == "2025-12-31"
        assert receipt["previous_version"] != receipt["calendar_version"]
        assert sessions.is_open(market, date(2026, 2, 14)) is False
        assert sessions.is_open(market, date(2027, 1, 4)) is None
        assert sessions.is_open(market, day, date(2025, 12, 22)) is None
    existing = sessions._NOTICES
    notice = ("sh", 2026, "2026-01-05", "synthetic", "0101 0102 0106")
    monkeypatch.setattr(sessions, "_NOTICES", existing + (notice,))
    assert sessions.session_evidence("sh", day)["previous_open"] == "2025-12-31"
    assert sessions.is_open("sh", date(2026, 1, 6)) is False
    assert sessions.is_open("sz", date(2026, 1, 6)) is True
    monkeypatch.setattr(sessions, "_NOTICES", existing + (notice, (*notice[:-1], "0101 0102")))
    assert sessions.is_open("sh", date(2026, 1, 6)) is None


async def test_session_evidence_exists_without_any_quote(monkeypatch):
    monkeypatch.setattr(tape, "fetch_autopilot_quotes", AsyncMock(return_value={}))
    rows = await tape.fetch_symbol_observations(["600000", "000001", "920001"])
    assert [r["session_evidence"]["market"] for r in rows] == ["sh", "sz", "bj"]
    assert all(r["status"] == "unavailable" and not r.get("data_as_of") for r in rows)
