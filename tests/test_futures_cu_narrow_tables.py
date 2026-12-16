"""Narrow-viewport futures wide-table contract and CSS containment checks."""

import re
from datetime import datetime, timedelta
from pathlib import Path

from server import (
    futures,
    futures_global,
    futures_panel,
    futures_spot_history,
    futures_workspace,
)

FUTURES_CSS = Path(__file__).resolve().parent.parent / "static" / "css" / "futures.css"


def _css_block(css_text: str, selector: str) -> str:
    pattern = re.compile(re.escape(selector) + r"\s*\{([^}]*)\}", re.DOTALL)
    match = pattern.search(css_text)
    assert match is not None, f"missing CSS block for {selector}"
    return match.group(1)


def _filled_cu_snapshot():
    day = "2026-12-15"
    start = datetime.fromisoformat("2026-12-15T16:00:00+08:00").date() - timedelta(days=119)
    bars = [
        {
            "date": (start + timedelta(days=idx)).isoformat(),
            "open": 78000 + idx * 10,
            "high": 78400 + idx * 10,
            "low": 77800 + idx * 10,
            "close": 78200 + idx * 10,
            "volume": 100000 + idx * 100,
            "open_interest": 190000 + idx * 50,
        }
        for idx in range(120)
    ]
    bars[-1]["date"] = day
    contracts_daily = [
        {
            "contract": f"cu27{m:02d}",
            "close": 78250 + idx * 150,
            "settlement": 78210 + idx * 150,
            "volume": 124580 - idx * 7800,
            "open_interest": 198420 - idx * 12400,
        }
        for idx, m in enumerate(range(1, 13))
    ]
    contracts_dates = [
        {
            "contract": f"cu27{m:02d}",
            "listed_expiry_date": f"2027-{m:02d}-15",
            "delivery_start": f"2027-{m:02d}-16",
            "delivery_end": f"2027-{m:02d}-20",
        }
        for m in range(1, 13)
    ]
    contracts_params = [
        {
            "contract": f"cu27{m:02d}",
            "upper_limit_pct": 8.0,
            "lower_limit_pct": 8.0,
            "spec_long_margin_pct": 12.0,
            "spec_short_margin_pct": 12.0,
        }
        for m in range(1, 13)
    ]
    shfe_url = "https://www.shfe.com.cn/data/dailydata/kx/kx20261215.dat"
    return {
        "series_status": "collected",
        "data_as_of": day,
        "collected_at": "2026-12-15T16:00:00+08:00",
        "latest": bars[-1],
        "bars": bars,
        "source": {"name": "合成行情样本", "url": "https://example.test/cu"},
        "workspace_technicals": {"ma20": 77620, "ema20": 77685, "adx14": 28.4},
        "workspace_positioning": {"volume": 124580, "open_interest": 198420, "change": 4320},
        "exchange_daily": {
            "status": "collected",
            "data_as_of": day,
            "source_url": shfe_url,
            "quote_unit": "元/吨",
            "contracts": contracts_daily,
        },
        "contract_dates": {
            "status": "collected",
            "data_as_of": day,
            "source_url": shfe_url,
            "contracts": contracts_dates,
        },
        "exchange_parameters": {
            "status": "collected",
            "data_as_of": day,
            "source_url": "https://example.test/shfe-params",
            "contracts": contracts_params,
        },
    }


def test_futures_css_clamps_grid_tracks_and_enables_table_scroll():
    css = FUTURES_CSS.read_text(encoding="utf-8")

    panel_group = _css_block(css, ".futures-panel-group")
    assert "grid-template-columns: minmax(0, 1fr)" in panel_group
    assert "min-width: 0" in panel_group
    assert "max-width: 100%" in panel_group

    for selector in (".futures-main", "#futures-content", ".futures-panels", ".futures-tile, .futures-card"):
        block = _css_block(css, selector)
        assert "min-width: 0" in block
        assert "max-width: 100%" in block

    details_block = _css_block(css, ".futures-card details")
    assert "min-width: 0" in details_block
    assert "max-width: 100%" in details_block

    scroll_block = _css_block(css, ".futures-table-scroll")
    assert "overflow-x: auto" in scroll_block
    assert "max-width: 100%" in scroll_block
    assert "min-width: 0" in scroll_block
    assert "overscroll-behavior-x: contain" in scroll_block

    table_block = _css_block(css, ".futures-table-scroll table")
    assert "width: max-content" in table_block
    assert "min-width: 100%" in table_block


async def test_filled_cu_card_exposes_wide_contract_tables(client, auth_cookies, monkeypatch):
    now = datetime.fromisoformat("2026-12-15T16:00:00+08:00")
    cu_snapshot = _filled_cu_snapshot()

    async def fake_snapshot(symbol, *, workspace=False):
        return cu_snapshot

    async def fake_spread(symbol, trading_day):
        return {
            "status": "collected",
            "data_as_of": "2026-12-15",
            "near_contract": "cu2701",
            "far_contract": "cu2702",
            "near_settlement": 78210,
            "far_settlement": 78360,
            "far_minus_near": 150,
            "quote_unit": "元/吨",
            "source": {"name": "合成日报", "url": "https://example.test/spread"},
        }

    async def fake_inventory(symbol):
        return {
            "status": "collected",
            "data_as_of": "2026-12-15",
            "quantity": 36420,
            "change": -480,
            "unit": "吨",
            "source": {"name": "合成仓单", "url": "https://example.test/inv"},
        }

    async def fake_basis(symbol):
        return {
            "status": "collected",
            "data_as_of": "2026-12-15",
            "spot_price": 78560,
            "futures_contract": "cu2701",
            "futures_price": 78250,
            "basis": 310,
            "quote_unit": "元/吨",
            "source": {"name": "合成基差", "url": "https://example.test/basis"},
        }

    async def fake_history(symbol, start, end):
        return {
            "status": "collected",
            "first_date": "2026-12-10",
            "last_date": "2026-12-14",
            "sample_count": 3,
            "unit": "元/吨",
            "source": {"name": "合成现货历史", "url": "https://example.test/hist"},
            "observations": [
                {"date": "2026-12-10", "price": 78110},
                {"date": "2026-12-11", "price": 78340},
                {"date": "2026-12-14", "price": 78560},
            ],
        }

    async def fake_global(symbol):
        return {"status": "unavailable", "items": [], "cross_spreads": [], "usdcnh": None}

    monkeypatch.setattr(futures, "snapshot", fake_snapshot)
    monkeypatch.setattr(futures, "series_history", lambda sym: cu_snapshot["bars"])
    monkeypatch.setattr(futures_workspace, "_now", lambda: now)
    monkeypatch.setattr(futures_workspace, "_cards", {})
    monkeypatch.setattr(futures_panel.futures_spread, "spread", fake_spread)
    monkeypatch.setattr(futures_panel.futures_inventory, "snapshot", fake_inventory)
    monkeypatch.setattr(futures_panel.futures_basis, "snapshot", fake_basis)
    monkeypatch.setattr(futures_spot_history, "history", fake_history)
    monkeypatch.setattr(futures_global, "read_global_linkage", fake_global)

    resp = await client.get("/api/futures/CU/card", cookies=auth_cookies)
    assert resp.status_code == 200
    body = resp.json()

    assert body["settlements"]["status"] == "collected"
    assert len(body["settlements"]["values"]["contracts"]) == 12
    assert set(body["settlements"]["values"]["contracts"][0]) == {
        "contract",
        "close",
        "settlement",
        "volume",
        "open_interest",
    }

    assert body["contract_dates"]["status"] == "collected"
    assert len(body["contract_dates"]["values"]["contracts"]) == 12
    assert set(body["contract_dates"]["values"]["contracts"][0]) == {
        "contract",
        "listed_expiry_date",
        "delivery_start",
        "delivery_end",
    }

    assert body["contract_parameters"]["status"] == "collected"
    assert len(body["contract_parameters"]["values"]["contracts"]) == 12
    assert set(body["contract_parameters"]["values"]["contracts"][0]) == {
        "contract",
        "upper_limit_pct",
        "lower_limit_pct",
        "spec_long_margin_pct",
        "spec_short_margin_pct",
    }
