"""Coverage of the curated cross-market mapping and the four-stage futures canvas."""

from dataclasses import replace
from datetime import datetime

import pytest

from server import (
    futures,
    futures_equity_bridge,
    futures_margins,
    futures_ontology,
    futures_workspace,
    internal_tokens,
)
from server.market import factory
from server.market.cache import MarketCache
from server.market.chain import ProviderChain
from server.market.clock import MARKET_TZ
from server.market_thermometer import classify_ashare_instrument

EXPECTED = {
    "shipping": ("EC",),
    "polyester_aromatics": ("PX", "TA", "EG", "BZ", "PF", "PR"),
    "glass_building_materials": ("SA", "FG", "SH", "FB", "BB"),
    "pulp_paper": ("SP", "LG"),
    "agri_livestock_sideline": ("LH", "JD", "AP", "CJ", "PK"),
}
CHAINS = futures_equity_bridge.SUPPLY_CHAINS


def test_all_80_varieties_map_to_published_chain_members():
    assert set(futures_ontology.ONTOLOGY) == set(futures_workspace.UNIVERSE)
    assert len(futures_ontology.ONTOLOGY) == 80
    for symbol, meta in futures_ontology.ONTOLOGY.items():
        chain = CHAINS[meta.chain_id]
        assert symbol in (*chain.upstream_futures, *chain.downstream_futures)
    for chain_id, symbols in EXPECTED.items():
        assert all(futures_ontology.ONTOLOGY[symbol].chain_id == chain_id for symbol in symbols)

    assert {"LU", "FU"} <= set(CHAINS["shipping"].upstream_futures)
    assert {"SC", "PX", "BZ", "TA", "EG"} <= set(CHAINS["polyester_aromatics"].upstream_futures)
    assert {"PF", "PR", "CY"} <= set(CHAINS["polyester_aromatics"].downstream_futures)


def test_chain_equity_anchors_are_unique_with_all_three_stages():
    for chain in CHAINS.values():
        assert {equity.stage for equity in chain.equities} == {"upstream", "midstream", "downstream"}
        tickers = [equity.ticker for equity in chain.equities]
        assert len(tickers) == len(set(tickers))
        assert all(classify_ashare_instrument(ticker)["asset_kind"] == "stock" for ticker in tickers)
        assert all(margin in futures_margins.SPECS_BY_ID for margin in chain.midstream_margins)

    examples = {
        "ferrous": {"601088", "002478"},
        "shipping": {"601919", "603128", "603565", "600428", "601298", "001872"},
        "polyester_aromatics": {"600346", "603225", "603055", "002064", "002440"},
        "glass_building_materials": {"601636", "600586", "002372", "603260", "601865", "600876", "002163"},
        "building_chem": {"601865", "002163"},
        "energy_chem": {"002064"},
        "nonferrous": {"002475", "601138"},
        "new_energy": {"600900", "688981"},
        "financial_macro": {"601288"},
        "soft_agri": {"600519", "000858", "600276"},
        "pulp_paper": {"002078", "605007", "002831"},
        "agri_livestock_sideline": {"002714", "001201", "002582"},
    }
    for chain_id, tickers in examples.items():
        assert tickers <= {equity.ticker for equity in CHAINS[chain_id].equities}
    assert CHAINS["financials"] == replace(CHAINS["financial_macro"], id="financials")


def test_supply_chain_canvas_exposes_six_anchors_and_new_margin(monkeypatch):
    monkeypatch.setattr(futures_equity_bridge, "_cached_equity_quotes", lambda _: {})
    today = datetime.now(MARKET_TZ).date().isoformat()
    histories = {
        "FG": [{"date": today, "close": 1300}],
        "SA": [{"date": today, "close": 1125}],
    }
    canvas = futures_equity_bridge.build_chain_canvas("FG", {"name": "玻璃"}, histories, [])
    upstream, midstream, _, downstream = canvas["stages"]
    assert canvas["chain_id"] == "glass_building_materials"
    assert len(upstream["equities"]) == 6
    assert "603260" in {row["ticker"] for row in upstream["equities"]}
    assert len(downstream["equities"]) == 6
    assert "002372" in {row["ticker"] for row in downstream["equities"]}
    assert midstream["title"] == "玻璃—纯碱盘面价差"
    assert "175.0 元/吨" in midstream["metric"]
    ferrous = futures_equity_bridge.build_chain_canvas("RB", {}, {}, [])
    assert len(ferrous["stages"][0]["equities"]) == len(ferrous["stages"][3]["equities"]) == 6


@pytest.fixture
def bridge_headers(monkeypatch):
    token = "synthetic-bridge-read-fixture-" + "r" * 32
    monkeypatch.delenv(internal_tokens.DIRECTORY_ENV, raising=False)
    monkeypatch.setenv("PRISM_MCP_READ_TOKEN", token)
    futures_equity_bridge._SUPPLY_CHAIN_SWR.clear()
    yield {"Authorization": f"Bearer {token}"}
    futures_equity_bridge._SUPPLY_CHAIN_SWR.clear()


@pytest.fixture
def bridge_market(monkeypatch):
    products = []
    live = {}
    monkeypatch.setattr(futures_workspace, "universe", lambda **_: {"products": products})
    monkeypatch.setattr(futures, "series_history", lambda _: None)
    monkeypatch.setattr(factory, "_chain", ProviderChain([], MarketCache()))

    async def quotes(symbols):
        return {symbol: live[symbol] for symbol in symbols if symbol in live}

    monkeypatch.setattr(futures_equity_bridge, "_supply_live_quotes", quotes)
    return products, live


async def _call_bridge(client, headers, **query):
    response = await client.post(
        "/api/internal/mcp/call",
        headers=headers,
        json={"name": "supply_chain_bridge", "arguments": query},
    )
    body = response.json()
    assert response.status_code == 200 and body["ok"], body
    return body["data"]


@pytest.mark.parametrize(
    ("query", "expected_chains"),
    [
        ({"symbol": "EC"}, ["shipping"]),
        ({"symbol": "TA"}, ["polyester_aromatics", "energy_chem"]),
        ({"symbol": "FG"}, ["glass_building_materials", "building_chem"]),
        ({"symbol": "SA"}, ["glass_building_materials", "building_chem"]),
        ({"symbol": "SP"}, ["pulp_paper", "energy_chem"]),
        ({"symbol": "LH"}, ["agri_livestock_sideline", "oilseed_feed"]),
        ({"chain_id": "glass_building_materials"}, ["glass_building_materials"]),
        ({"chain_id": "building_chem"}, ["building_chem"]),
        ({"symbol": "002064"}, ["energy_chem", "polyester_aromatics"]),
        ({"symbol": "sz002163", "chain_id": "glass_building_materials"}, ["glass_building_materials"]),
    ],
)
async def test_read_only_mcp_returns_correct_chain(
    client, bridge_headers, bridge_market, query, expected_chains
):
    data = await _call_bridge(client, bridge_headers, **query)
    assert data["status"] == "available"
    assert [item["chain_id"] for item in data["chains"]] == expected_chains
    for item in data["chains"]:
        chain = CHAINS[item["chain_id"]]
        linked = list(dict.fromkeys((*chain.upstream_futures, *chain.downstream_futures)))
        assert item["source"] == "Prism 跨市场产业链图谱"
        assert item["midcap_price_band_cny"] == [5.0, 80.0]
        assert item["linked_futures"] == linked
        assert [row["symbol"] for row in item["equities"]] == [equity.ticker for equity in chain.equities]
        for row, equity in zip(item["equities"], chain.equities, strict=True):
            assert row["stage"] == equity.stage
            assert row["chain_id"] == chain.id and row["chain_name"] == chain.name
            assert row["linked_futures"] == linked
            assert row["linked_future"] == (
                chain.upstream_futures[0]
                if equity.stage == "upstream"
                else (chain.downstream_futures or linked)[0]
            )
            assert row["status"] == "unavailable"
            assert row["price"] is row["change_pct"] is row["midcap_elastic_candidate"] is None


async def test_read_only_mcp_returns_no_chain_for_nonmatching_filters(client, bridge_headers, bridge_market):
    assert await _call_bridge(client, bridge_headers, chain_id="shipping", symbol="002064") == {
        "status": "not_found",
        "chains": [],
    }
    assert await _call_bridge(client, bridge_headers, chain_id="shipping", symbol="TA") == {
        "status": "not_found",
        "chains": [],
    }


async def test_supply_chain_price_band_updates_and_lead_lag(
    client, bridge_headers, bridge_market, monkeypatch
):
    products, live = bridge_market
    day = datetime.now(MARKET_TZ).date().isoformat()
    products.append({"symbol": "EC", "quote_preview": {"change_pct": 2.0, "data_as_of": day}})
    monkeypatch.setattr(futures_equity_bridge, "_SUPPLY_CHAIN_CACHE_SECONDS", 0)

    for price, change, candidate, lead_lag in (
        (5.0, 0.5, True, "futures_leading"),
        (80.0, 3.5, True, "equity_leading"),
        (4.99, 2.0, False, "aligned"),
        (80.01, None, False, "awaiting_quotes"),
    ):
        live["600428"] = {"status": "available", "price": price, "change_pct": change, "source": "fixture"}
        result = (await _call_bridge(client, bridge_headers, symbol="EC"))["chains"][0]
        anchor = next(row for row in result["equities"] if row["symbol"] == "600428")
        assert anchor["midcap_elastic_candidate"] is candidate
        assert anchor["price"] == price and anchor["change_pct"] == change and anchor["source"] == "fixture"
        assert result["lead_lag"]["status"] == lead_lag


async def test_supply_chain_deduplicates_tickers_and_futures_in_order(
    client, bridge_headers, bridge_market, monkeypatch
):
    chain = CHAINS["shipping"]
    duplicate = replace(chain.equities[0], role="duplicate", stage="upstream")
    monkeypatch.setitem(
        CHAINS,
        "shipping",
        replace(chain, equities=(*chain.equities, duplicate), downstream_futures=("EC", "FU")),
    )
    products, live = bridge_market
    day = datetime.now(MARKET_TZ).date().isoformat()
    products.append({"symbol": "FU", "quote_preview": {"change_pct": 2.0, "data_as_of": day}})
    live[chain.equities[0].ticker] = {"status": "available", "price": 50, "change_pct": 2.0}
    result = (await _call_bridge(client, bridge_headers, symbol="EC"))["chains"][0]
    assert [row["symbol"] for row in result["equities"]] == [equity.ticker for equity in chain.equities]
    assert result["equities"][0]["role"] == chain.equities[0].role
    assert result["linked_futures"] == ["LU", "FU", "EC"]
    assert result["lead_lag"]["equity_quote_count"] == result["lead_lag"]["futures_quote_count"] == 1
