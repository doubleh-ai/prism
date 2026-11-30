"""Tests for A-share sizing ticket, T+1 shadow portfolio, holdings OCR & independent sub-feature permissions."""

from unittest.mock import patch

import pytest


def test_ashare_board_lot_cage_and_fee_math():
    from server.ashare_trade import (
        build_sizing_ticket,
        classify_ashare_board,
        compute_ashare_fees,
        round_down_ashare_lot,
    )

    # STAR market (688): min 200 shares, 1-share increment above 200, ±20% limit, ±2% cage
    star = classify_ashare_board("688041", "海光信息")
    assert star["board"] == "star"
    assert star["min_lot"] == 200 and star["lot_step"] == 1 and star["has_price_cage"] is True
    assert round_down_ashare_lot(199.9, star) == 0
    assert round_down_ashare_lot(237.8, star) == 237

    # GEM (300): min 100, 100-share step, ±2% cage
    gem = classify_ashare_board("300308", "中际旭创")
    assert gem["board"] == "gem" and gem["has_price_cage"] is True
    assert round_down_ashare_lot(385.0, gem) == 300

    # Fees: ¥5 min commission, sell-only 0.05% stamp duty, SH 0.001% transfer fee
    buy_sh = compute_ashare_fees("600519", "buy", 10000.0)
    assert buy_sh["commission"] == 5.0
    assert buy_sh["stamp_duty"] == 0.0
    assert buy_sh["transfer_fee"] == 0.1

    sell_sz = compute_ashare_fees("000977", "sell", 40000.0)
    assert sell_sz["commission"] == 10.0  # 40000 * 0.00025 = 10 > 5
    assert sell_sz["stamp_duty"] == 20.0  # 40000 * 0.0005 = 20
    assert sell_sz["transfer_fee"] == 0.0

    # Sizing ticket: 300,000 capital, 30% max pos (90,000), 1.5% max risk (4,500)
    # Entry 100.0, Stop 92.0 (risk = 8/share -> risk shares = 4500/8 = 562.5 -> 500 shares on GEM)
    tkt = build_sizing_ticket(
        ticker="300308",
        name="中际旭创",
        live_price=100.0,
        prev_close=98.0,
        entry_price=100.0,
        stop_price=92.0,
        target_price=118.0,
        account_capital=300000.0,
        max_pos_pct=30.0,
        max_risk_pct=1.5,
        broker="ths",
        entry_mode="breakout",
    )
    assert tkt["recommended_shares"] == 500
    assert tkt["cage_buy_cap"] <= 102.0
    assert "同花顺" in tkt["broker_name"]
    assert "09:25" in tkt["recipe"]["t1_stop_trigger"]


@pytest.mark.asyncio
async def test_independent_subfeature_403_isolation(client):
    from server.auth import create_session, hash_password
    from server.billing_ops import set_user_feature_flags
    from server.database import get_db

    with get_db() as db:
        for u in ("only_ticket", "only_shadow", "only_ocr"):
            db.execute(
                "INSERT INTO users(username, password_hash) VALUES(?, ?)", [u, hash_password("pass12345")]
            )

    set_user_feature_flags("only_ticket", {"exec_ticket": True})
    set_user_feature_flags("only_shadow", {"shadow_paper": True})
    set_user_feature_flags("only_ocr", {"holdings_ocr": True})

    c_tkt = {"token": create_session("only_ticket")}
    c_shd = {"token": create_session("only_shadow")}
    c_ocr = {"token": create_session("only_ocr")}

    async def fake_quote(ticker):
        return {"ticker": "000977", "name": "浪潮信息", "price": 45.0, "prev_close": 44.0, "change_pct": 2.27}

    with patch("server.ashare_trade._resolve_live_quote", side_effect=fake_quote):
        # only_ticket can compute ticket, CANNOT access shadow or ocr
        assert (
            await client.post("/api/trade/sizing-ticket", cookies=c_tkt, json={"ticker": "000977"})
        ).status_code == 200
        assert (await client.get("/api/trade/shadow/state", cookies=c_tkt)).status_code == 403
        assert (
            await client.post(
                "/api/trade/holdings-ocr/parse", cookies=c_tkt, json={"raw_text": "000977 浪潮信息 200 40"}
            )
        ).status_code == 403

        # only_shadow can access shadow, CANNOT compute ticket or ocr
        assert (await client.get("/api/trade/shadow/state", cookies=c_shd)).status_code == 200
        assert (
            await client.post("/api/trade/sizing-ticket", cookies=c_shd, json={"ticker": "000977"})
        ).status_code == 403
        assert (
            await client.post(
                "/api/trade/holdings-ocr/parse", cookies=c_shd, json={"raw_text": "000977 浪潮信息 200 40"}
            )
        ).status_code == 403

        # only_ocr can parse & apply holdings, CANNOT access ticket or shadow
        ocr_r = await client.post(
            "/api/trade/holdings-ocr/parse",
            cookies=c_ocr,
            json={"raw_text": "000977 浪潮信息 1200 41.50"},
        )
        assert ocr_r.status_code == 200
        items = ocr_r.json()["items"]
        assert len(items) == 1 and items[0]["code"] == "000977" and items[0]["quantity"] == 1200
        apply_r = await client.post(
            "/api/trade/holdings-ocr/apply",
            cookies=c_ocr,
            json={"position_pct": 60, "items": items, "sync_watchman_stops": True},
        )
        assert apply_r.status_code == 200
        assert apply_r.json()["position_state"]["position_pct"] == 60
        assert apply_r.json()["watchman_rules_added"] == 1
        assert (await client.get("/api/trade/shadow/state", cookies=c_ocr)).status_code == 403


def test_shadow_paper_t1_freeze_and_next_day_unfreeze():
    from fastapi import HTTPException

    from server.ashare_trade import execute_shadow_order_sync, get_shadow_portfolio_state_sync
    from server.auth import hash_password
    from server.database import get_db

    with get_db() as db:
        db.execute(
            "INSERT INTO users(username, password_hash) VALUES('paper_u', ?)", [hash_password("pass12345")]
        )

    # Day 1 buy 1000 shares @ 20.00 -> gross 20,000, fee ¥5.00
    buy_rec = execute_shadow_order_sync(
        "paper_u",
        ticker="000977",
        name="浪潮信息",
        side="buy",
        quantity=1000,
        exec_price=20.0,
        strategy_tag="严选启动",
        trade_date_override="2026-11-30",
    )
    assert buy_rec["fees"]["total_fee"] == 5.0

    # Same-day sell must fail due to A-share T+1 settlement
    with pytest.raises(HTTPException) as exc:
        execute_shadow_order_sync(
            "paper_u",
            ticker="000977",
            name="浪潮信息",
            side="sell",
            quantity=500,
            exec_price=21.5,
            trade_date_override="2026-11-30",
        )
    assert exc.value.status_code == 400
    assert "T+1" in exc.value.detail

    # Next trading day (2026-12-01): unfreezes and allows selling with 0.05% stamp duty + commission
    sell_rec = execute_shadow_order_sync(
        "paper_u",
        ticker="000977",
        name="浪潮信息",
        side="sell",
        quantity=1000,
        exec_price=22.0,
        trade_date_override="2026-12-01",
    )
    assert sell_rec["fees"]["stamp_duty"] == pytest.approx(11.0)  # 22000 * 0.0005
    assert sell_rec["fees"]["commission"] == pytest.approx(5.5)  # 22000 * 0.00025
    assert sell_rec["realized_pnl"] == pytest.approx(22000.0 - 16.5 - 20005.0)

    with patch("server.private_agent.fetch_fast_quotes", return_value={}):
        st = get_shadow_portfolio_state_sync("paper_u")
    assert st["closed_trades"] == 1 and st["win_trades"] == 1
    assert st["win_rate_pct"] == 100.0
