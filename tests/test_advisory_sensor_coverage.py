from server.mcp_provider import _observe_result


def test_batch_content_controls_health():
    assert _observe_result({"600000": {"status": "stale"}}, "ashare_quotes") == ("degraded", "stale_data")
    assert _observe_result([{"status": "unavailable"}], "ashare_observations")[0] == "no_data"
    assert (
        _observe_result({"items": [{"status": "pit_filtered_unavailable"}]}, "ashare_fundamentals")[0]
        == "no_data"
    )
    assert (
        _observe_result(
            [{"status": "available", "change_pct": 0}, {"status": "unavailable"}], "ashare_observations"
        )[0]
        == "degraded"
    )
    assert (
        _observe_result({"items": [{"net_profit": 0, "status": "available"}]}, "ashare_fundamentals")[0]
        == "healthy"
    )


async def test_history_request_preserves_snapshot_and_refuses_conflicting_tail(monkeypatch):
    from server import mcp_provider as m

    rows = [{"date": str(i), "close": i} for i in range(350)]
    sample = {"bars": rows[-120:]}

    async def stub(symbol):
        return sample

    monkeypatch.setattr(m, "_read_futures_snapshot", stub)
    monkeypatch.setattr(m.futures, "snapshot", stub)
    monkeypatch.setattr(m.futures, "series_history", lambda symbol: rows)
    expanded = await m.futures_snapshot_read("JM", 320)
    assert expanded["bars"] == rows[-320:] and expanded["price_unit"] == "元/吨"
    assert (await m.futures_snapshot_read("JM"))["bars"] == rows[-120:]
    monkeypatch.setattr(m.futures, "series_history", lambda symbol: rows[:-1])
    assert (await m.futures_snapshot_read("JM", 320))["bars"] == sample["bars"]


def test_quote_metadata_and_missing_symbol_are_distinct():
    quotes = {"600000": {"price": 1}, "cache_hit": True, "source": {"status": "cached"}}
    assert _observe_result(quotes, "ashare_quotes") == ("cache_hit", None)
    assert _observe_result({**quotes, "000001": None}, "ashare_quotes") == ("degraded", "partial_unavailable")
    assert _observe_result({"cache_hit": True}, "ashare_quotes")[0] == "no_data"
