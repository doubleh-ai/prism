"""Coverage of the curated cross-market mapping and the four-stage futures canvas."""

from datetime import datetime

import pytest

from server import futures, futures_equity_bridge, futures_margins, futures_ontology, futures_workspace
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
        "shipping": {"601919", "603128", "603565"},
        "polyester_aromatics": {"600346", "603225", "603055"},
        "glass_building_materials": {"601636", "600586", "002372"},
        "pulp_paper": {"002078", "605007", "002831"},
        "agri_livestock_sideline": {"002714", "001201", "002582"},
    }
    for chain_id, tickers in examples.items():
        assert tickers <= {equity.ticker for equity in CHAINS[chain_id].equities}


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
    assert len(upstream["equities"]) == 5
    assert len(downstream["equities"]) == 6
    assert "002372" in {row["ticker"] for row in downstream["equities"]}
    assert midstream["title"] == "玻璃—纯碱盘面价差"
    assert "175.0 元/吨" in midstream["metric"]
    ferrous = futures_equity_bridge.build_chain_canvas("RB", {}, {}, [])
    assert len(ferrous["stages"][0]["equities"]) == len(ferrous["stages"][3]["equities"]) == 6


@pytest.mark.parametrize(
    ("query", "primary"),
    [
        ({"symbol": "EC"}, "shipping"),
        ({"symbol": "TA"}, "polyester_aromatics"),
        ({"symbol": "FG"}, "glass_building_materials"),
        ({"symbol": "SP"}, "pulp_paper"),
        ({"symbol": "LH"}, "agri_livestock_sideline"),
        ({"chain_id": "glass_building_materials"}, "glass_building_materials"),
        ({"chain_id": "building_chem"}, "building_chem"),
    ],
)
async def test_read_only_mcp_returns_correct_chain(client, monkeypatch, query, primary):
    from server import internal_tokens, mcp_provider

    token = "synthetic-bridge-read-fixture-" + "r" * 32
    monkeypatch.delenv(internal_tokens.DIRECTORY_ENV, raising=False)
    monkeypatch.setenv("PRISM_MCP_READ_TOKEN", token)
    monkeypatch.setattr(futures_workspace, "universe", lambda **_: {"products": []})
    monkeypatch.setattr(futures, "series_history", lambda _: None)
    monkeypatch.setattr(factory, "_chain", ProviderChain([], MarketCache()))

    async def quotes(symbols):
        return {}

    monkeypatch.setattr(mcp_provider, "_supply_live_quotes", quotes)
    response = await client.post(
        "/api/internal/mcp/call",
        headers={"Authorization": f"Bearer {token}"},
        json={"name": "supply_chain_bridge", "arguments": query},
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["status"] == "available"
    assert data["chains"][0]["chain_id"] == primary
    assert [row["symbol"] for row in data["chains"][0]["equities"]] == [
        equity.ticker for equity in CHAINS[primary].equities
    ]
