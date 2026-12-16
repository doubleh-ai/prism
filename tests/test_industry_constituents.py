import asyncio
from datetime import date, datetime

import pytest
from pydantic import ValidationError

from server import database, mcp_provider
from server.market import industry_constituents as feeds


def sample(day):
    return f"""<h1>申万3级</h1><span>859512.SI（<b>1</b>只）</span><span>{day}</span>
    <table><tr><th>序号</th><th>股票代码</th><th>股票简称</th><th>纳入时间</th><th>申万3级</th></tr>
    <tr class="index-basic-composition-item" data-stock-code="600348.SH">
    <td>1</td><td>600348.SH</td><td>华阳股份</td><td>2003-08-19</td><td>焦煤</td></tr></table>"""


def test_allowlist_and_drift():
    schema = mcp_provider._TOOLS["ashare_industry_constituents"].arguments
    for bad in (
        {"industry_code": "801040", "url": "x"},
        {"industry_code": "999999"},
        {"industry_code": 801040},
    ):
        with pytest.raises(ValidationError):
            schema.model_validate(bad)
    html = sample("2026-12-14")
    for wrong in (
        ("焦煤", "钢铁"),
        ("股票简称", "股票代码"),
        ("<b>1", "<b>2"),
        ("2026-12-14", "2026-12-16"),
        ("2003-08-19", "2027-01-01"),
        ("859512", "801950"),
        ("600348.SH", "600348.SZ"),
    ):
        with pytest.raises(ValueError):
            feeds.parse_page(html.replace(*wrong), "859512", date(2026, 12, 15))


def test_persistence_coalescing_and_outage(monkeypatch):
    calls = []

    async def fetch(code):
        calls.append(code)
        if len(calls) > 1:
            raise feeds.Throttled
        return sample(datetime.now(feeds.MARKET_TZ).date())

    monkeypatch.setattr(feeds, "_page", fetch)

    async def scenario():
        read = feeds.constituents
        a, b = await asyncio.gather(read("859512"), read("859512"))
        assert a == b and a["count"] == 1 and a["items"][0]["symbol"] == "600348"
        assert a["status"] == "available" and not a["cache_hit"]
        feeds._FLIGHTS.clear()
        assert (await read("859512"))["cache_hit"] and calls == ["859512"]
        with database.get_cache_db() as db:
            db.execute(
                "UPDATE market_cache SET expires_at=expires_at-86401 WHERE cache_key=?",
                (feeds.VERSION + ":859512",),
            )
        feeds._FLIGHTS.clear()
        previous = await read("859512")
        assert previous["stale"] and previous["reason_code"] == "rate_limited"
        assert previous["items"] == a["items"] and previous["data_as_of"] == a["data_as_of"]
        other = await read("801040")
        assert other["status"] == "unavailable" and not other["items"] and other["data_as_of"] is None

    asyncio.run(scenario())
