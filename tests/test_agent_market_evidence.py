"""Native market tool dispatch registers owned, page-addressable evidence."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_native_agent_tools import native as native

from server import (
    capabilities,
    dragon_tiger,
    etf_flows,
    futures,
    futures_global,
    futures_interpretation,
    futures_term_structure,
    futures_workspace,
    market_breadth,
    market_thermometer,
)
from server.market import factory, kline_reads, margin_flows, valuation_percentiles
from server.market.models import Fundamentals, KLine, KLineProvenance, Quote
from server.research import read_research_run
from server.research.locator import auto_locate_claims
from server.research_context import build_research_context
from server.source_urls import public_source_url

DAY = "2026-06-15"
TIMESTAMP = int(datetime(2026, 6, 14, 17, tzinfo=UTC).timestamp())
QUOTE_URL = "https://qt.gtimg.cn/q=sh601689"
KLINE_URL = "https://vip.stock.finance.sina.com.cn/"
SOURCE_URL = "https://data.eastmoney.com/"
EXCHANGE_URL = "https://www.sse.com.cn/"
LHB_URL = "https://data.eastmoney.com/stock/lhb.html"
FUTURES_URL = "https://finance.sina.com.cn/futures/quotes/RB0.shtml"

OBSERVATION = {
    "symbol": "601689",
    "name": "拓普集团",
    "status": "available",
    "price": 46.56,
    "change_pct": 3.11,
    "volume": 75687000,
    "turnover_yi": 35.2,
    "ma20": 43.8,
    "data_as_of": f"{DAY}T15:00:00+08:00",
    "source_url": QUOTE_URL,
}
BAR = KLine(
    timestamp=TIMESTAMP,
    open=45.3,
    high=47.1,
    low=45.15,
    close=46.56,
    volume=75687000,
    turnover=3520000000,
    adjustment="none",
    provenance=KLineProvenance(source="sina", source_url=KLINE_URL, adapter="tencent"),
)


def _ledger(native):
    return read_research_run(native.context["username"], native.context["run_id"])


def _snapshot(native, result, name, day=DAY):
    assert result["ok"], result
    reference = result["data_snapshot"]
    assert reference["data_period"] == day
    assert reference["original_obtained"] is True
    stored = _ledger(native)
    doc_id = reference["document_id"]
    document = next(doc for doc in stored["documents"] if doc["document_id"] == doc_id)
    assert document["original_obtained"] is True
    assert document["source_kind"] == "market_data_snapshot"
    assert document["access_method"] == name
    assert document["data_period"] == day
    assert 1 <= len(document["symbol"]) <= 12
    assert document["source"]["kind"] == "market_data"
    for url in (document["url"], document["source"]["url"]):
        assert url.startswith("https://") and public_source_url(url) == url
    passages = [passage for passage in stored["passages"] if passage["document_id"] == doc_id]
    assert reference["page_count"] == document["page_count"] == len(passages) >= 1
    assert all(passage["locator"]["kind"] == "data_page" for passage in passages)
    assert [passage["locator"]["page"] for passage in passages] == list(range(1, len(passages) + 1))
    assert [section["page"] for section in document["sections"]] == list(range(1, len(passages) + 1))
    return document, passages


async def test_ashare_observation_batches_have_distinct_receipts_and_match_claim_units(native, monkeypatch):
    async def observations(symbols):
        return [
            OBSERVATION
            if symbol == "601689"
            else {**OBSERVATION, "symbol": symbol, "name": "合成股票", "price": 12.34}
            for symbol in symbols
        ]

    monkeypatch.setattr(market_thermometer, "fetch_symbol_observations", observations)
    name = "ashare_observations"
    result = await native.tools.execute(name, {"symbols": ["601689"]}, "observation-single")
    document, passages = _snapshot(native, result, name)
    assert document["symbol"] == "601689"
    assert document["url"] == QUOTE_URL
    assert result["data"]["items"] == [OBSERVATION]
    assert "拓普集团" in passages[0]["excerpt"]
    claims = [
        {
            "kind": "fact",
            "statement": f"拓普集团{metric}为{value}{unit}。",
            "metric": metric,
            "value": value,
            "unit": unit,
            "verification": "unverified",
        }
        for metric, value, unit in [("现价", 46.56, "元"), ("成交额", 35.2, "亿元")]
    ]
    assert len(auto_locate_claims(claims, [document], passages)) == 2
    assert [claim["source_locator"] for claim in claims] == [
        {"document_id": document["document_id"], "page": 1}
    ] * 2

    args = {"symbols": ["601689", "002050"]}
    first = await native.tools.execute(name, args, "observation-batch-a")
    second = await native.tools.execute(name, {"symbols": ["601689", "000858"]}, "observation-batch-b")
    repeated = await native.tools.execute(name, args, "observation-batch-a-repeated")
    first_doc, _ = _snapshot(native, first, name)
    second_doc, _ = _snapshot(native, second, name)
    assert first_doc["symbol"] != second_doc["symbol"]
    assert first_doc["document_id"] != second_doc["document_id"]
    assert repeated["data_snapshot"] == first["data_snapshot"]
    unavailable = AsyncMock(return_value=[{"symbol": "601689", "status": "unavailable", "price": None}])
    monkeypatch.setattr(market_thermometer, "fetch_symbol_observations", unavailable)
    result = await native.tools.execute(name, {"symbols": ["601689"]}, "observation-unavailable")
    assert result["ok"] and "data_snapshot" not in result
    assert len(_ledger(native)["documents"]) == 3


async def test_quote_fundamentals_and_kline_register_provider_date_and_exact_values(native, monkeypatch):
    from server.market import router

    chain = SimpleNamespace(
        get_quote=AsyncMock(
            return_value=(
                Quote(
                    ticker="601689",
                    price=46.56,
                    change=46.56,
                    prev_close=0,
                    turnover=3520000000,
                    timestamp=TIMESTAMP,
                    source="tencent",
                ),
                False,
            )
        ),
        get_fundamentals=AsyncMock(
            return_value=(
                Fundamentals(
                    ticker="601689",
                    pb=4.31,
                    market_cap=80934000000,
                    timestamp=TIMESTAMP,
                    source="tencent",
                    quarterly_filings=[{"period": "2099-12-31"}],
                ),
                False,
            )
        ),
        get_kline=AsyncMock(return_value=([BAR], False)),
    )
    monkeypatch.setattr(factory, "get_chain", lambda: chain)
    monkeypatch.setattr(router, "get_chain", lambda: chain)
    assert "quarterly_filings" not in await router.api_fundamentals("601689", None)
    for name, values in [
        ("market_quote", ("46.56", "3520000000")),
        ("market_fundamentals", ("4.31", "80934000000")),
        ("market_kline", ("46.56", "45.15")),
    ]:
        result = await native.tools.execute(name, {"ticker": "601689"}, f"observed-{name}")
        assert "quarterly_filings" not in str(result)
        document, passages = _snapshot(native, result, name)
        assert document["symbol"] == "601689"
        excerpt = passages[0]["excerpt"]
        assert all(value in excerpt for value in values)
        if name == "market_quote":
            assert all(label not in excerpt for label in ("昨收", "涨跌额", "涨跌幅", "成交量"))

    chain.get_quote.return_value = (
        Quote(ticker="601689", price=0, timestamp=TIMESTAMP, source="tencent"),
        False,
    )
    chain.get_fundamentals.return_value = (
        Fundamentals(ticker="601689", timestamp=TIMESTAMP, source="tencent"),
        False,
    )
    chain.get_kline.return_value = ([], False)
    for name in ("market_quote", "market_fundamentals", "market_kline"):
        missing = await native.tools.execute(name, {"ticker": "601689"}, f"missing-{name}")
        assert "data_snapshot" not in missing
    assert len(_ledger(native)["documents"]) == 3


async def test_live_quote_time_only_uses_shanghai_research_date(native, monkeypatch):
    dispatch = AsyncMock(
        return_value={
            "ok": True,
            "data": {
                "value": {"ticker": "601689", "price": 46.56, "timestamp": "14:30:00", "source": "tencent"}
            },
        }
    )
    monkeypatch.setattr(capabilities, "dispatch_call", dispatch)
    day = build_research_context()["date"]
    result = await native.tools.execute("market_quote", {"ticker": "601689"}, "intraday-quote")
    _, pages = _snapshot(native, result, "market_quote", day)
    assert "14:30:00" in pages[0]["excerpt"]
    dispatch.return_value = {"ok": False, "data": dispatch.return_value["data"]}
    result = await native.tools.execute("market_quote", {"ticker": "601689"}, "failed-quote")
    assert result["ok"] is False and "data_snapshot" not in result
    assert len(_ledger(native)["documents"]) == 1


@pytest.mark.parametrize(
    "name,arguments,source,read,observed,missing,exact",
    [
        (
            "ashare_kline_batch",
            {"symbols": ["601689", "002050"]},
            kline_reads,
            "ashare_kline_batch",
            {
                "status": "partial",
                "symbol_count": 2,
                "items": [
                    {
                        "symbol": "601689",
                        "status": "available",
                        "data_as_of": DAY,
                        "bars": [BAR.model_dump()],
                    },
                    {"symbol": "002050", "status": "unavailable", "bars": []},
                ],
            },
            {
                "status": "unavailable",
                "symbol_count": 1,
                "items": [{"symbol": "601689", "status": "unavailable", "bars": []}],
            },
            "46.56",
        ),
        (
            "equity_valuation_percentiles",
            {"symbols": ["601689"]},
            valuation_percentiles,
            "fetch_equity_valuation_percentiles",
            {
                "status": "partial",
                "items": [
                    {
                        "symbol": "601689",
                        "date": DAY,
                        "pe_ttm": 27.84,
                        "pe_pct_5y": 31.25,
                        "status": "partial",
                        "source_url": SOURCE_URL,
                    }
                ],
            },
            {
                "status": "unavailable",
                "items": [
                    {
                        "symbol": "601689",
                        "date": None,
                        "pe_ttm": None,
                        "status": "unavailable",
                        "sample_count": 0,
                    }
                ],
            },
            "27.84",
        ),
        (
            "etf_share_flows",
            {"symbols": ["510300"]},
            etf_flows,
            "fetch_etf_share_flows",
            {
                "status": "available",
                "items": [
                    {
                        "symbol": "510300",
                        "date": DAY,
                        "shares_outstanding": 122345678,
                        "net_creation_shares": 0,
                        "nav_per_share": 4.283,
                        "net_creation_cny": 0,
                        "flow_status": "zero_change",
                        "source_url": EXCHANGE_URL,
                    }
                ],
            },
            {"status": "unavailable", "items": []},
            "122345678",
        ),
        (
            "market_breadth_sentiment",
            {},
            market_breadth,
            "fetch_market_breadth_sentiment",
            {
                "status": "partial",
                "data_as_of": DAY,
                "advancers": 0,
                "decliners": 3925,
                "sentiment_score": None,
                "lagging_sectors": [
                    {"code": "BK001", "name": "合成行业甲", "change_pct": -7.75},
                    {"code": "BK002", "name": "合成行业乙", "change_pct": -6.45},
                ],
            },
            {"status": "unavailable", "advancers": None, "sentiment_score": None},
            "3925",
        ),
        (
            "margin_and_capital_flows",
            {"symbols": ["601689"], "days": 20},
            margin_flows,
            "fetch_margin_and_capital_flows",
            {
                "status": "available",
                "market_margin": {
                    "status": "available",
                    "data_as_of": DAY,
                    "margin_balance_cny": 2167430990,
                    "source_url": SOURCE_URL,
                },
                "items": [
                    {
                        "symbol": "601689",
                        "status": "available",
                        "data_as_of": DAY,
                        "net_margin_buy_5d_cny": -24560,
                    }
                ],
            },
            {
                "status": "unavailable",
                "market_margin": {"status": "unavailable", "margin_balance_cny": None},
                "items": [],
            },
            "2167430990",
        ),
        (
            "futures_term_structure",
            {"symbols": ["RB"]},
            futures_term_structure,
            "snapshot",
            {
                "status": "available",
                "symbol_count": 1,
                "items": [
                    {
                        "symbol": "RB",
                        "status": "available",
                        "data_as_of": DAY,
                        "quote_unit": "元/吨",
                        "source_url": "https://www.shfe.com.cn/",
                        "near_contract": {"contract": "RB2610", "settlement": 3248.5},
                        "deferred_contract": {"contract": "RB2701", "settlement": 3185.5},
                        "spread_pct": 1.978,
                    }
                ],
            },
            {
                "status": "unavailable",
                "symbol_count": 1,
                "items": [{"symbol": "RB", "status": "unavailable", "near_contract": None}],
            },
            "3248.5",
        ),
        (
            "dragon_tiger_summary",
            {"scope": "ashare", "date": DAY},
            dragon_tiger,
            "fetch_ashare_lhb",
            {
                "trade_date": DAY,
                "summary": {"total_stocks": 1, "total_deal_cny": 127800000},
                "items": [{"ticker": "601689", "name": "拓普集团", "deal_amt": 127800000}],
                "source": {"name": "东方财富", "url": LHB_URL},
            },
            {"trade_date": DAY, "summary": None, "items": []},
            "127800000",
        ),
        (
            "market_thermometer",
            {},
            market_thermometer,
            "fetch_market_thermometer",
            {
                "status": "available",
                "indexes": [{**OBSERVATION, "symbol": "000001", "name": "上证指数", "price": 3621.78}],
                "turnover_yi": 9086.25,
                "up_count": 2949,
            },
            {
                "status": "unavailable",
                "indexes": [{"symbol": "000001", "status": "unavailable", "price": None}],
                "turnover_yi": None,
                "up_count": None,
            },
            "3621.78",
        ),
        (
            "etf_opportunity_pool",
            {},
            market_thermometer,
            "fetch_curated_etf_pool",
            [{**OBSERVATION, "symbol": "510300", "name": "沪深300ETF", "price": 4.231}],
            [{"symbol": "510300", "status": "unavailable", "price": None}],
            "4.231",
        ),
    ],
    ids=[
        "kline-batch",
        "valuation-percentiles",
        "ETF-share-flows",
        "breadth-sentiment",
        "margin-flows",
        "term-structure",
        "dragon-tiger",
        "thermometer",
        "ETF-pool",
    ],
)
async def test_market_dispatch_records_only_observations(
    native, monkeypatch, name, arguments, source, read, observed, missing, exact
):
    fetch = AsyncMock(side_effect=[observed, missing])
    monkeypatch.setattr(source, read, fetch)
    result = await native.tools.execute(name, arguments, "has-market-data")
    _, passages = _snapshot(native, result, name)
    assert any(exact in passage["excerpt"] for passage in passages)
    if name == "etf_opportunity_pool":
        assert result["data"] == observed
    result = await native.tools.execute(name, arguments, "missing-market-data")
    assert result["ok"] and "data_snapshot" not in result
    assert len(_ledger(native)["documents"]) == 1


@pytest.mark.parametrize("global_card", [False, True], ids=["domestic", "global"])
async def test_futures_intelligence_records_its_market_card(native, monkeypatch, global_card):
    url = "https://finance.sina.com.cn/futures/quotes/CL.shtml" if global_card else FUTURES_URL
    expected = 74.89 if global_card else 3248.5
    card = {
        "symbol": "HF_CL" if global_card else "RB",
        "code": "CL",
        "name": "WTI 纽约原油" if global_card else "螺纹钢",
        "exchange": "NYMEX" if global_card else "SHFE",
        "market": {
            "status": "collected",
            "data_as_of": DAY,
            "source": {"name": "新浪财经", "url": url},
            "values": {"close": expected, "quote_unit": "美元/桶" if global_card else "元/吨"},
        },
    }
    fetch = AsyncMock(side_effect=[card, {**card, "market": {"status": "unavailable", "values": None}}])
    if global_card:
        monkeypatch.setattr(futures_global, "build_global_card", fetch)
        monkeypatch.setattr(futures, "series_history", lambda symbol: [])
    else:
        monkeypatch.setattr(futures_workspace, "card", fetch)
        monkeypatch.setattr(futures_interpretation, "enrich", lambda card: card)
    name = "futures_intelligence"
    args = {"symbol": "HF_CL" if global_card else "RB"}
    result = await native.tools.execute(name, args, "has-futures-data")
    document, passages = _snapshot(native, result, name)
    assert document["url"] == url
    assert any(str(expected) in passage["excerpt"] for passage in passages)
    result = await native.tools.execute(name, args, "missing-futures-data")
    assert result["ok"] and "data_snapshot" not in result
    assert len(_ledger(native)["documents"]) == 1


async def test_dragon_tiger_scopes_keep_distinct_receipts_and_observation_dates(native, monkeypatch):
    monkeypatch.setattr(
        dragon_tiger,
        "fetch_ashare_lhb",
        AsyncMock(
            return_value={
                "ok": True,
                "trade_date": DAY,
                "items": [{"ticker": "601689", "deal_amt": 46928300}],
                "source": {"name": "东方财富", "url": LHB_URL},
            }
        ),
    )
    monkeypatch.setattr(
        dragon_tiger,
        "fetch_ashare_stock_seats",
        AsyncMock(
            return_value={
                "ok": True,
                "ticker": "601689",
                "trade_date": DAY,
                "buy_seats": [{"seat_name": "机构专用", "net": 12345678}],
                "sell_seats": [],
                "source": {"name": "东方财富", "url": LHB_URL},
            }
        ),
    )
    monkeypatch.setattr(
        dragon_tiger,
        "fetch_futures_lhb",
        AsyncMock(
            return_value={
                "ok": True,
                "data_as_of": DAY,
                "items": [{"symbol": "RB", "data_as_of": DAY, "net_chg": 1234567}],
            }
        ),
    )
    name = "dragon_tiger_summary"
    board = await native.tools.execute(name, {"scope": "ashare", "date": DAY}, "board")
    stock = await native.tools.execute(
        name, {"scope": "stock_seats", "ticker": "601689", "date": DAY}, "seats"
    )
    future = await native.tools.execute(name, {"scope": "futures"}, "rankings")
    board_doc, board_pages = _snapshot(native, board, name)
    stock_doc, stock_pages = _snapshot(native, stock, name)
    future_doc, future_pages = _snapshot(native, future, name)
    assert len({doc["document_id"] for doc in (board_doc, stock_doc, future_doc)}) == 3
    assert "46928300" in board_pages[0]["excerpt"]
    assert "机构专用" in stock_pages[0]["excerpt"]
    assert "12345678" in stock_pages[0]["excerpt"]
    assert "1234567" in future_pages[0]["excerpt"]
