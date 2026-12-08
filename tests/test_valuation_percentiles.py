"""Offline historical-percentile, distribution-yield and PIT tests."""

from datetime import date, timedelta

import httpx
import pytest

from server.market import valuation_percentiles

_FIRST = date(2024, 1, 2)


@pytest.fixture(autouse=True)
def clear_cache():
    valuation_percentiles._CACHE.clear()
    yield
    valuation_percentiles._CACHE.clear()


def _days(count):
    day = _FIRST
    while count:
        if day.weekday() < 5:
            yield day
            count -= 1
        day += timedelta(days=1)


def _history(count=275):
    return [
        {
            "SECURITY_CODE": "600519",
            "SECURITY_NAME_ABBR": "贵州茅台",
            "TRADE_DATE": day.isoformat(),
            "CLOSE_PRICE": 100,
            "PE_TTM": 10 + index / 10,
            "PB_MRQ": 2 + (count - index) / 10,
            "DIVIDEND_YIELD_TTM": 1 if index == count - 1 else 0.5 if index % 2 == 0 else 1.5,
        }
        for index, day in enumerate(_days(count))
    ]


def _install_market(monkeypatch, histories, dividends=(), fund_html="", etf_klines=(), sina_klines=None):
    requests = []

    def dispatch(request):
        requests.append(request)
        if request.url.host == "fundf10.eastmoney.com":
            return httpx.Response(200, text=fund_html)
        if request.url.host == "push2his.eastmoney.com":
            assert request.url.params["fqt"] == "0"
            if etf_klines is None:
                return httpx.Response(502)
            return httpx.Response(
                200, json={"data": {"code": "510300", "name": "沪深300ETF", "klines": etf_klines}}
            )
        if request.url.copy_with(query=None) == httpx.URL(valuation_percentiles._SINA_KLINE_URL):
            assert sina_klines is not None
            assert dict(request.url.params) == {
                "symbol": "sh510300",
                "scale": "240",
                "ma": "no",
                "datalen": "1600",
            }
            return httpx.Response(200, json=sina_klines)
        if request.url.params["reportName"] == "RPT_VALUEANALYSIS_DET":
            rows = histories
        else:
            assert request.url.params["reportName"] == "RPT_SHAREBONUS_DET"
            rows = dividends
        return httpx.Response(200, json={"success": True, "result": {"data": rows, "pages": 1}})

    monkeypatch.setattr(
        valuation_percentiles.public_network,
        "async_client",
        lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(dispatch), trust_env=False),
    )
    return requests


@pytest.mark.asyncio
async def test_exact_valuation_ranks_and_historical_truncation(monkeypatch):
    history = _history()
    anchor = history[-1]["TRADE_DATE"]
    observed = _install_market(monkeypatch, history)
    baseline = await valuation_percentiles.fetch_equity_valuation_percentiles(
        ["600519", "600519"], as_of=anchor
    )
    item = baseline["items"][0]
    assert len(baseline["items"]) == 1
    assert item["date"] == anchor
    assert item["sample_count"] == 275
    assert item["span_days"] >= 365
    assert item["pe_pct_5y"] == 100
    assert item["pb_pct_5y"] == 0
    assert item["dividend_yield_pct_5y"] == 50
    assert item["dividend_yield"] == 1
    assert item["source_url"] == "https://data.eastmoney.com/gzfx/detail/600519.html"
    assert anchor in observed[0].url.params["filter"]
    valuation_percentiles._CACHE.clear()
    contaminated = history + [
        history[-1] | {"PE_TTM": 10000, "TRADE_DATE": "2026-04-29"},
        history[-1] | {"PB_MRQ": -333, "NOTICE_DATE": "2026-04-29"},
    ]
    _install_market(monkeypatch, contaminated)
    result = await valuation_percentiles.fetch_equity_valuation_percentiles(["600519"], as_of=anchor)
    assert result == baseline


@pytest.mark.asyncio
async def test_dividend_feed_failure_recovers_without_caching_partial_history(monkeypatch):
    history = _history()
    for row in history:
        row.pop("DIVIDEND_YIELD_TTM")
    requests = _install_market(monkeypatch, history)
    distribution_reads = 0

    async def distributions(*_):
        nonlocal distribution_reads
        distribution_reads += 1
        if distribution_reads == 1:
            raise TimeoutError
        return []

    monkeypatch.setattr(valuation_percentiles, "fetch_cash_distributions", distributions)
    anchor = history[-1]["TRADE_DATE"]
    partial = await valuation_percentiles.fetch_equity_valuation_percentiles(["600519"], as_of=anchor)
    assert partial["items"][0]["pe_ttm"] is not None and partial["items"][0]["dividend_yield"] is None
    recovered = await valuation_percentiles.fetch_equity_valuation_percentiles(["600519"], as_of=anchor)
    assert recovered["items"][0]["dividend_yield"] == 0.0
    warm = await valuation_percentiles.fetch_equity_valuation_percentiles(["600519"], as_of=anchor)
    assert warm["cache_hit"] is True and len(requests) == distribution_reads == 2


async def test_loss_making_pe_preserves_pb_and_yield_ranks(monkeypatch):
    history = _history()
    history[-1]["PE_TTM"] = -1
    _install_market(monkeypatch, history)
    result = await valuation_percentiles.fetch_equity_valuation_percentiles(
        ["600519"], as_of=history[-1]["TRADE_DATE"]
    )
    item = result["items"][0]
    assert item["pe_ttm"] == -1 and item["pe_pct_5y"] is None
    assert item["metric_reasons"] == {"pe_ttm": "negative_or_zero_pe_loss_making"}
    assert item["pb_pct_5y"] == 0 and item["dividend_yield_pct_5y"] == 50


@pytest.mark.asyncio
@pytest.mark.parametrize("sample_count", (130, 250))
async def test_valuation_requires_both_history_count_and_span(monkeypatch, sample_count):
    history = _history(sample_count)
    _install_market(monkeypatch, history)
    result = await valuation_percentiles.fetch_equity_valuation_percentiles(
        ["600519"], as_of=history[-1]["TRADE_DATE"]
    )
    item = result["items"][0]
    assert item["sample_count"] == sample_count
    assert item["invalid_reason"] == "insufficient_history_samples"
    assert item["pe_pct_5y"] is item["pb_pct_5y"] is item["dividend_yield_pct_5y"] is None


@pytest.mark.asyncio
async def test_valuation_requires_positive_pe_sample_coverage(monkeypatch):
    history = _history()
    for row in history[:30]:
        row["PE_TTM"] = 0
    _install_market(monkeypatch, history)
    result = await valuation_percentiles.fetch_equity_valuation_percentiles(
        ["600519"], as_of=history[-1]["TRADE_DATE"]
    )
    item = result["items"][0]
    assert item["pe_pct_5y"] is None
    assert item["metric_reasons"]["pe_ttm"] == "insufficient_positive_pe_samples"
    assert item["pb_pct_5y"] == 0


@pytest.mark.asyncio
async def test_stock_trailing_yield_uses_implemented_cash_and_excludes_late_publication(monkeypatch):
    history = [
        {key: value for key, value in row.items() if key != "DIVIDEND_YIELD_TTM"} for row in _history()
    ]
    anchor = history[-1]["TRADE_DATE"]
    dividend = {
        "EX_DIVIDEND_DATE": "2024-06-20",
        "NOTICE_DATE": "2024-06-18",
        "EQUITY_RECORD_DATE": "2024-06-19",
        "PRETAX_BONUS_RMB": 15,
        "IMPL_PLAN_PROFILE": "10派15元(含税)",
    }
    late = dividend | {
        "NOTICE_DATE": "2026-06-18",
        "PRETAX_BONUS_RMB": 1000,
        "IMPL_PLAN_PROFILE": "10派1000元(含税)",
    }
    undated = late | {"NOTICE_DATE": None, "EQUITY_RECORD_DATE": "2024-06-18"}
    _install_market(monkeypatch, history, [dividend, late, undated])
    result = await valuation_percentiles.fetch_equity_valuation_percentiles(["600519"], as_of=anchor)
    assert result["items"][0]["dividend_yield"] == 1.5
    assert result["items"][0]["distribution_source_urls"] == [
        "https://data.eastmoney.com/yjfp/detail/600519.html"
    ]
    valuation_percentiles._CACHE.clear()
    _install_market(monkeypatch, history, [dividend])
    baseline = await valuation_percentiles.fetch_equity_valuation_percentiles(["600519"], as_of=anchor)
    assert result == baseline


@pytest.mark.asyncio
async def test_etf_distributions_use_realized_cash_and_skip_constituent_pe_pb(monkeypatch):
    html = """<title>沪深300ETF(510300) 基金分红送配</title><table><tr><td>2024年</td>
    <td>2024-07-04</td><td>2024-07-05</td><td>每10份派现金1.2000元</td><td>2024-07-08</td></tr>
    <tr><td>2025年</td><td>2025-01-03</td><td>2025-01-06</td><td>每10份派现金100.0000元</td>
    <td>2026-01-08</td></tr></table>"""
    days = list(_days(275))
    klines = [f"{day},10,10" for day in days]
    _install_market(monkeypatch, [], fund_html=html, etf_klines=klines)
    result = await valuation_percentiles.fetch_equity_valuation_percentiles(
        ["518880", "159001", "159003", "159005", "510300"], as_of=days[-1].isoformat()
    )
    gold, *cash_funds, etf = result["items"]
    assert gold["invalid_reason"] == "etf_non_equity_underlying"
    assert all(fund["invalid_reason"] == "etf_non_equity_underlying" for fund in cash_funds)
    assert gold["symbol"] in result["unavailable_symbols"]
    assert etf["invalid_reason"] == "etf_constituent_valuation_unavailable"
    assert etf["pe_ttm"] is etf["pb"] is None
    assert etf["dividend_yield"] == 1.2
    assert etf["dividend_yield_pct_5y"] is not None
    assert etf["source"] == "东方财富 ETF 日线"
    assert etf["source_url"] == "https://fund.eastmoney.com/510300.html"


@pytest.mark.asyncio
@pytest.mark.parametrize("eastmoney_error", (True, False), ids=("http-502", "no-in-range-bars"))
async def test_etf_falls_back_to_unadjusted_sina_history(monkeypatch, eastmoney_error):
    days = list(_days(275))
    anchor = days[-1]
    future = anchor + timedelta(days=1)
    sina_klines = [
        {"day": "2018-01-02", "close": "0.01"},
        *({"day": day.isoformat(), "close": "10"} for day in days),
        {"day": future.isoformat(), "close": "0.01"},
    ]
    html = """<title>沪深300ETF(510300) 基金分红送配</title><table><tr><td>2024年</td>
    <td>2024-07-04</td><td>2024-07-05</td><td>每10份派现金1.2000元</td><td>2024-07-08</td></tr>
    </table>"""
    _install_market(
        monkeypatch,
        [],
        fund_html=html,
        etf_klines=None if eastmoney_error else [f"{future},1,1"],
        sina_klines=sina_klines,
    )
    result = await valuation_percentiles.fetch_equity_valuation_percentiles(["510300"], as_of=str(anchor))

    item = result["items"][0]
    assert item["date"] == str(anchor)
    assert item["sample_count"] == len(days)
    assert item["pe_ttm"] is item["pb"] is None
    assert item["invalid_reason"] == "etf_constituent_valuation_unavailable"
    assert item["dividend_yield"] == 1.2
    assert item["dividend_yield_pct_5y"] is not None
    assert item["source"] == "新浪财经 ETF 日线"
    assert item["source_url"] == "https://finance.sina.com.cn/fund/quotes/510300/bc.shtml"
    assert item["distribution_source_urls"] == ["https://fundf10.eastmoney.com/fhsp_510300.html"]
