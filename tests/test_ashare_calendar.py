"""Offline public-source and point-in-time coverage for the risk calendar."""

from datetime import datetime

import httpx
import pytest

from server import ashare_calendar

_EARNINGS = {
    "SECURITY_CODE": "600519",
    "SECURITY_NAME_ABBR": "贵州茅台",
    "REPORT_DATE": "2026-03-31",
    "REPORT_DATE_NAME": "2026年一季报",
    "FIRST_APPOINT_DATE": "2026-04-21 00:00:00",
    "FIRST_APPOINT_NOTICE_DATE": "2026-03-20",
    "CHANGE_DATE1": "2026-04-24",
    "CHANGE_NOTICE_DATE1": "2026-04-02",
    "CHANGE_DATE2": "2026-04-27",
    "CHANGE_NOTICE_DATE2": "2026-04-12",
    "ACTUAL_PUBLISH_DATE": "2026-04-27",
}
_LOCKUP = {
    "SECURITY_CODE": "600519",
    "SECURITY_NAME_ABBR": "贵州茅台",
    "FREE_DATE": "2026-04-20",
    "NOTICE_DATE": "2026-03-30",
    "CURRENT_FREE_SHARES": 150,
    "ABLE_FREE_SHARES": 200,
    "TOTAL_RATIO": 1.2,
    "FREE_SHARES_TYPE": "首发原股东限售股份",
}
_DIVIDEND = {
    "SECURITY_CODE": "600519",
    "SECURITY_NAME_ABBR": "贵州茅台",
    "EX_DIVIDEND_DATE": "2026-04-23",
    "EQUITY_RECORD_DATE": "2026-04-22",
    "NOTICE_DATE": "2026-04-17",
    "IMPL_PLAN_PROFILE": "10派22.5元(含税)",
}
_REPORT_ROWS = {
    "RPT_PUBLIC_BS_APPOIN": [_EARNINGS],
    "RPT_LIFT_STAGE": [_LOCKUP],
    "RPT_SHAREBONUS_DET": [_DIVIDEND],
}


@pytest.fixture(autouse=True)
def clear_cache():
    ashare_calendar._CACHE.clear()
    yield
    ashare_calendar._CACHE.clear()


def _datacenter(rows):
    return httpx.Response(200, json={"success": True, "result": {"data": rows, "pages": 1}})


def _install_transport(monkeypatch, handler):
    monkeypatch.setattr(
        ashare_calendar.public_network,
        "async_client",
        lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False),
    )


@pytest.mark.asyncio
async def test_calendar_earnings_revisions_lockup_and_dividend(monkeypatch):
    _install_transport(
        monkeypatch, lambda request: _datacenter(_REPORT_ROWS[request.url.params["reportName"]])
    )
    value = await ashare_calendar.fetch_ashare_calendar(
        ["600519", "600519"], start_date="2026-04-01", end_date="2026-04-30", as_of="2026-04-28"
    )
    assert value["status"] == "available"
    assert value["checked_symbols"] == ["600519"]
    lockup, dividend, report = value["items"]
    assert lockup["event_type"] == "lockup_expiration"
    assert lockup["actual_date"] is None
    assert "150 万股" in lockup["detail"] and "1.2%" in lockup["detail"]
    assert dividend["event_type"] == "dividend_ex_date"
    assert "登记日 2026-04-22" in dividend["detail"]
    assert dividend["status"] == "effective"
    assert report["first_scheduled_date"] == "2026-04-21"
    assert report["previous_scheduled_date"] == "2026-04-24"
    assert report["scheduled_date"] == "2026-04-27"
    assert report["revision_count"] == 2
    assert report["published_at"] == "2026-04-12"
    assert report["actual_date"] == "2026-04-27"
    assert report["status"] == "disclosed"
    assert all(row["source_url"].startswith("https://data.eastmoney.com/") for row in value["items"])
    again = await ashare_calendar.fetch_ashare_calendar(
        ["600519"], start_date="2026-04-01", end_date="2026-04-30", as_of="2026-04-28"
    )
    assert again["cached"] is True


@pytest.mark.asyncio
async def test_calendar_masks_future_revisions_actuals_and_lockup_amounts(monkeypatch):
    unknown_revision = _EARNINGS | {"CHANGE_NOTICE_DATE1": None, "CHANGE_NOTICE_DATE2": "2026-03-31"}
    rows = _REPORT_ROWS | {
        "RPT_PUBLIC_BS_APPOIN": [_EARNINGS, unknown_revision],
        "RPT_SHAREBONUS_DET": [_DIVIDEND, _DIVIDEND | {"NOTICE_DATE": None}],
    }
    _install_transport(monkeypatch, lambda request: _datacenter(rows[request.url.params["reportName"]]))
    value = await ashare_calendar.fetch_ashare_calendar(["600519"], as_of="2026-04-04")
    assert value["start_date"] == "2026-03-28"
    assert value["end_date"] == "2026-07-03"
    assert value["pit_filtered_count"] == 4
    lockup, unrevised, revised = value["items"]
    assert lockup["status"] == "scheduled"
    assert "200 万股" in lockup["detail"]
    assert "150 万股" not in lockup["detail"] and "1.2%" not in lockup["detail"]
    assert unrevised["scheduled_date"] == "2026-04-21"
    assert unrevised["revision_count"] == 0
    assert revised["scheduled_date"] == "2026-04-24"
    assert revised["actual_date"] is None
    assert revised["previous_scheduled_date"] == "2026-04-21"
    assert revised["revision_count"] == 1
    assert revised["status"] == "revised"


@pytest.mark.asyncio
async def test_calendar_keeps_empty_healthy_symbols_and_reports_unavailable_sources(monkeypatch):
    def dispatch(request):
        if request.url.host == "fundf10.eastmoney.com":
            return httpx.Response(200, text="<title>沪深300ETF(510300)</title><p>暂无分红信息!</p>")
        if '(SECURITY_CODE="000001")' in request.url.params.get("filter", ""):
            return _datacenter([])
        return httpx.Response(503)

    _install_transport(monkeypatch, dispatch)
    result = await ashare_calendar.fetch_ashare_calendar(["000001", "510300", "600519"], as_of="2026-04-04")
    assert result["status"] == "partial"
    assert result["checked_symbols"] == ["000001"]
    assert result["items"] == []
    assert result["unavailable_symbols"] == ["510300", "600519"]
    assert result["unavailable_reasons"] == {
        "510300": "etf_distributions_unavailable_in_window",
        "600519": "dividend_earnings_lockup_source_unavailable",
    }


@pytest.mark.asyncio
async def test_calendar_sina_dividend_fallback_and_fund_distribution(monkeypatch):
    anchor = datetime.now(ashare_calendar.MARKET_TZ).date()
    html = """<table><tr><th>公告日期</th><th>除权除息日</th><th>股权登记日</th></tr>
    <tr><td>2026-04-17</td><td>0</td><td>0</td><td>22.5</td><td>实施</td>
        <td>2026-04-23</td><td>2026-04-22</td><td>--</td></tr></table>"""
    fund = """<title>沪深300ETF(510300) 基金分红送配</title><table><tr><td>2026年</td>
    <td>2026-04-22</td><td>2026-04-23</td><td>每10份派现金1.2300元</td><td>2026-04-28</td>
    </tr></table>"""

    def dispatch(request):
        if request.url.host == "fundf10.eastmoney.com":
            return httpx.Response(200, text=fund)
        if request.url.host == "vip.stock.finance.sina.com.cn":
            return httpx.Response(200, text=html)
        if request.url.params["reportName"] == "RPT_SHAREBONUS_DET":
            return httpx.Response(200, json={"success": True, "result": {"data": [{}], "pages": 1}})
        return _datacenter([])

    _install_transport(monkeypatch, dispatch)
    result = await ashare_calendar.fetch_ashare_calendar(
        ["600519", "510300"], start_date="2026-04-01", end_date="2026-04-30"
    )
    assert result["status"] == "available"
    assert result["checked_symbols"] == ["600519", "510300"]
    etf, stock = result["items"]
    assert etf["published_at"] is None
    assert etf["name"] == "沪深300ETF"
    assert etf["status"] == ("effective" if anchor.isoformat() >= "2026-04-23" else "scheduled")
    assert "每10份派现金1.2300元" in etf["detail"]
    assert stock["published_at"] == "2026-04-17"
    assert stock["source"] == "新浪财经分红配股"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "symbols, kwargs",
    (
        (["999999"], {}),
        (["sh600519"], {}),
        ([], {}),
        (["600519"] * 31, {}),
        (["600519"], {"start_date": "20260401"}),
        (["600519"], {"start_date": "2026-04-30", "end_date": "2026-04-20"}),
    ),
)
async def test_calendar_rejects_invalid_symbols_and_ranges(symbols, kwargs):
    with pytest.raises(ValueError):
        await ashare_calendar.fetch_ashare_calendar(symbols, **kwargs)
