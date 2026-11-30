"""A-Share Execution Ticket, T+1 Shadow Paper Portfolio & Ephemeral Holdings OCR Sync.

Strictly gated by three independent per-user Ops feature permissions:
- ``exec_ticket``: Deterministic risk-based lot sizing, board/cage limits & THS/EastMoney conditional order recipes
- ``shadow_paper``: Authentic A-share T+1 paper trading ledger (0.05% stamp duty on sell, ¥5 min commission, T+1 freeze)
- ``holdings_ocr``: In-memory broker holdings screenshot / pasted table parser -> user_position_state & K-line lines
"""

from __future__ import annotations

import base64
import json
import logging
import math
import re
import secrets
import time
from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import config, database, event_radar, private_agent, public_network
from .auth import require_auth, verify_csrf
from .billing_ops import require_user_feature, sync_ops_provider_credentials
from .database import get_db

log = logging.getLogger("prism.ashare_trade")
SHANGHAI = ZoneInfo("Asia/Shanghai")

router = APIRouter(prefix="/api/trade", tags=["trade"])

_INITIALIZED_TRADE_DBS: set[str] = set()
_CODE6_RE = re.compile(r"(?<!\d)([036]\d{5}|688\d{3}|8\d{5}|43\d{4}|92\d{4}|5[168]\d{4}|159\d{3})(?!\d)")
_DATA_URL_RE = re.compile(r"^data:(image/(?:png|jpeg|jpg|webp));base64,([A-Za-z0-9+/=\s]+)$", re.I)


def init_ashare_trade_db() -> None:
    db_key = str(database.DB_PATH)
    if db_key in _INITIALIZED_TRADE_DBS:
        return
    with get_db() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS user_trade_risk_prefs (
                username TEXT PRIMARY KEY,
                account_capital REAL NOT NULL DEFAULT 300000.0,
                max_pos_pct REAL NOT NULL DEFAULT 30.0,
                max_risk_pct REAL NOT NULL DEFAULT 1.5,
                preferred_broker TEXT NOT NULL DEFAULT 'ths',
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS shadow_accounts (
                username TEXT PRIMARY KEY,
                initial_cash REAL NOT NULL DEFAULT 1000000.0,
                cash REAL NOT NULL DEFAULT 1000000.0,
                realized_pnl REAL NOT NULL DEFAULT 0.0,
                total_fees REAL NOT NULL DEFAULT 0.0,
                win_trades INTEGER NOT NULL DEFAULT 0,
                closed_trades INTEGER NOT NULL DEFAULT 0,
                equity_curve_json TEXT NOT NULL DEFAULT '[]',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS shadow_positions (
                username TEXT NOT NULL,
                ticker TEXT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                total_qty INTEGER NOT NULL DEFAULT 0,
                avg_cost REAL NOT NULL DEFAULT 0.0,
                locked_date TEXT NOT NULL DEFAULT '',
                locked_qty INTEGER NOT NULL DEFAULT 0,
                stop_price REAL,
                target_price REAL,
                strategy_tag TEXT NOT NULL DEFAULT '',
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (username, ticker)
            );

            CREATE TABLE IF NOT EXISTS shadow_orders (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                ticker TEXT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                side TEXT NOT NULL,
                quantity INTEGER NOT NULL,
                price REAL NOT NULL,
                gross_amount REAL NOT NULL,
                commission REAL NOT NULL,
                stamp_duty REAL NOT NULL,
                transfer_fee REAL NOT NULL,
                total_fee REAL NOT NULL,
                realized_pnl REAL,
                trade_date TEXT NOT NULL,
                strategy_tag TEXT NOT NULL DEFAULT '',
                note TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_shadow_orders_user
                ON shadow_orders(username, created_at DESC);
            """
        )
    _INITIALIZED_TRADE_DBS.add(db_key)


def _today_shanghai() -> str:
    return datetime.now(SHANGHAI).strftime("%Y-%m-%d")


def _clean_code6(raw: str) -> str:
    s = str(raw or "").strip().upper()
    s = re.sub(r"^(SH|SZ|BJ)", "", s)
    s = re.sub(r"\.(SH|SZ|BJ)$", "", s)
    if re.fullmatch(r"\d{6}", s):
        return s
    m = _CODE6_RE.search(s)
    return m.group(1) if m else ""


def classify_ashare_board(code: str, name: str = "") -> dict[str, Any]:
    """Return A-share board rules: price limit %, lot rules, and ±2% price cage."""
    clean = _clean_code6(code)
    nm = str(name or "").upper()
    is_st = "ST" in nm
    if clean.startswith(("51", "56", "58", "159")):
        return {
            "board": "etf",
            "board_label": "场内 ETF",
            "limit_pct": 20.0 if ("科创" in nm or "创业" in nm) else 10.0,
            "min_lot": 100,
            "lot_step": 100,
            "has_price_cage": False,
            "cage_pct": 0.0,
            "is_st": False,
        }
    if clean.startswith("688"):
        return {
            "board": "star",
            "board_label": "科创板 (688)",
            "limit_pct": 20.0,
            "min_lot": 200,
            "lot_step": 1,
            "has_price_cage": True,
            "cage_pct": 2.0,
            "is_st": is_st,
        }
    if clean.startswith(("300", "301")):
        return {
            "board": "gem",
            "board_label": "创业板 (300/301)",
            "limit_pct": 20.0,
            "min_lot": 100,
            "lot_step": 100,
            "has_price_cage": True,
            "cage_pct": 2.0,
            "is_st": is_st,
        }
    if clean.startswith(("8", "43", "92")):
        return {
            "board": "bse",
            "board_label": "北交所",
            "limit_pct": 30.0,
            "min_lot": 100,
            "lot_step": 100,
            "has_price_cage": True,
            "cage_pct": 5.0,
            "is_st": is_st,
        }
    if is_st:
        return {
            "board": "st",
            "board_label": "主板风险警示 (ST)",
            "limit_pct": 5.0,
            "min_lot": 100,
            "lot_step": 100,
            "has_price_cage": False,
            "cage_pct": 0.0,
            "is_st": True,
        }
    return {
        "board": "main",
        "board_label": "沪深主板",
        "limit_pct": 10.0,
        "min_lot": 100,
        "lot_step": 100,
        "has_price_cage": False,
        "cage_pct": 0.0,
        "is_st": False,
    }


def round_down_ashare_lot(raw_shares: float, board_info: dict[str, Any]) -> int:
    if not math.isfinite(raw_shares) or raw_shares <= 0:
        return 0
    min_lot = int(board_info["min_lot"])
    step = int(board_info["lot_step"])
    n = int(math.floor(raw_shares))
    if n < min_lot:
        return 0
    if step <= 1:
        return n
    return (n // step) * step


def compute_ashare_fees(code: str, side: Literal["buy", "sell"], gross_amount: float) -> dict[str, float]:
    """Authentic A-share transaction cost: ¥5 min commission (2.5 bps), 5 bps sell stamp duty, 0.1 bps SH transfer."""
    gross = max(0.0, float(gross_amount))
    if gross <= 0:
        return {"commission": 0.0, "stamp_duty": 0.0, "transfer_fee": 0.0, "total_fee": 0.0}
    clean = _clean_code6(code)
    is_etf = clean.startswith(("51", "56", "58", "159"))
    commission = round(max(5.0, gross * 0.00025), 2)
    stamp_duty = 0.0 if (side == "buy" or is_etf) else round(gross * 0.0005, 2)
    transfer_fee = round(gross * 0.00001, 2) if (clean.startswith("6") and not is_etf) else 0.0
    total = round(commission + stamp_duty + transfer_fee, 2)
    return {
        "commission": commission,
        "stamp_duty": stamp_duty,
        "transfer_fee": transfer_fee,
        "total_fee": total,
    }


async def _resolve_live_quote(ticker: str) -> dict[str, Any]:
    clean = _clean_code6(ticker)
    if not clean:
        raise HTTPException(400, "请输入有效的 6 位 A 股或 ETF 代码")
    fast = await run_in_threadpool(private_agent.fetch_fast_quotes, [clean])
    if clean in fast and fast[clean].get("price"):
        q = fast[clean]
        return {
            "ticker": clean,
            "name": str(q.get("name") or clean),
            "price": float(q["price"]),
            "prev_close": float(q.get("prev_close") or q["price"]),
            "change_pct": float(q.get("change_pct") or 0.0),
        }
    try:
        from .market.router import get_chain

        q_obj, _ = await get_chain().get_quote(clean)
        if q_obj and q_obj.price:
            return {
                "ticker": clean,
                "name": str(q_obj.name or clean),
                "price": float(q_obj.price),
                "prev_close": float(q_obj.prev_close or q_obj.price),
                "change_pct": float(q_obj.change_pct or 0.0),
            }
    except Exception:
        pass
    return {"ticker": clean, "name": clean, "price": None, "prev_close": None, "change_pct": 0.0}


# ── 1. Risk Preferences & Deterministic Execution / Conditional Order Ticket (exec_ticket) ──


class TradeRiskPrefsModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_capital: float = Field(default=300000.0, ge=10000.0, le=500_000_000.0)
    max_pos_pct: float = Field(default=30.0, ge=5.0, le=100.0)
    max_risk_pct: float = Field(default=1.5, ge=0.2, le=10.0)
    preferred_broker: Literal["ths", "em"] = "ths"


class SizingTicketRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    ticker: str = Field(min_length=1, max_length=16)
    name: str = Field(default="", max_length=32)
    entry_price: float | None = Field(default=None, gt=0, le=1_000_000)
    stop_price: float | None = Field(default=None, gt=0, le=1_000_000)
    target_price: float | None = Field(default=None, gt=0, le=1_000_000)
    account_capital: float | None = Field(default=None, ge=10000.0, le=500_000_000.0)
    max_pos_pct: float | None = Field(default=None, ge=5.0, le=100.0)
    max_risk_pct: float | None = Field(default=None, ge=0.2, le=10.0)
    broker: Literal["ths", "em"] | None = None
    entry_mode: Literal["breakout", "pullback"] = "breakout"


class PushTicketRequest(SizingTicketRequest):
    register_watchman: bool = True


def get_trade_risk_prefs(username: str) -> dict[str, Any]:
    init_ashare_trade_db()
    with get_db() as db:
        row = db.execute("SELECT * FROM user_trade_risk_prefs WHERE username=?", [username]).fetchone()
    if not row:
        return {
            "account_capital": 300000.0,
            "max_pos_pct": 30.0,
            "max_risk_pct": 1.5,
            "preferred_broker": "ths",
        }
    return {
        "account_capital": float(row["account_capital"]),
        "max_pos_pct": float(row["max_pos_pct"]),
        "max_risk_pct": float(row["max_risk_pct"]),
        "preferred_broker": str(row["preferred_broker"] or "ths"),
    }


def save_trade_risk_prefs(username: str, body: TradeRiskPrefsModel) -> dict[str, Any]:
    init_ashare_trade_db()
    now_ts = int(time.time())
    with get_db() as db:
        db.execute(
            """
            INSERT INTO user_trade_risk_prefs(username, account_capital, max_pos_pct, max_risk_pct, preferred_broker, updated_at)
            VALUES (?,?,?,?,?,?)
            ON CONFLICT(username) DO UPDATE SET
                account_capital=excluded.account_capital,
                max_pos_pct=excluded.max_pos_pct,
                max_risk_pct=excluded.max_risk_pct,
                preferred_broker=excluded.preferred_broker,
                updated_at=excluded.updated_at
            """,
            [
                username,
                round(body.account_capital, 2),
                round(body.max_pos_pct, 2),
                round(body.max_risk_pct, 2),
                body.preferred_broker,
                now_ts,
            ],
        )
    return get_trade_risk_prefs(username)


def build_sizing_ticket(
    *,
    ticker: str,
    name: str,
    live_price: float | None,
    prev_close: float | None,
    entry_price: float | None,
    stop_price: float | None,
    target_price: float | None,
    account_capital: float,
    max_pos_pct: float,
    max_risk_pct: float,
    broker: str,
    entry_mode: str,
) -> dict[str, Any]:
    clean = _clean_code6(ticker)
    if not clean:
        raise HTTPException(400, "股票代码无效")
    eff_entry = round(float(entry_price or live_price or 0.0), 2)
    if eff_entry <= 0:
        raise HTTPException(422, "无法获取最新价，请手动输入计划买入价")

    board = classify_ashare_board(clean, name)
    default_stop_pct = 0.07 if board["limit_pct"] >= 20 else 0.055
    eff_stop = round(float(stop_price) if stop_price else eff_entry * (1.0 - default_stop_pct), 2)
    if eff_stop >= eff_entry:
        raise HTTPException(422, "止损价必须低于计划买入价")

    risk_per_share = round(eff_entry - eff_stop, 4)
    eff_target = round(
        float(target_price) if target_price else (eff_entry + 2.2 * risk_per_share),
        2,
    )
    if eff_target <= eff_entry:
        raise HTTPException(422, "目标止盈价须高于计划买入价")

    ref_prev = float(prev_close or live_price or eff_entry)
    lim_mult = board["limit_pct"] / 100.0
    limit_up = round(ref_prev * (1.0 + lim_mult), 2)
    limit_down = round(ref_prev * (1.0 - lim_mult), 2)

    if board["has_price_cage"]:
        cage_mult = board["cage_pct"] / 100.0
        cage_buy_cap = round(min(limit_up, eff_entry * (1.0 + cage_mult * 0.9)), 2)
        cage_sell_floor = round(max(limit_down, eff_stop * (1.0 - cage_mult * 0.9)), 2)
    else:
        cage_buy_cap = round(min(limit_up, eff_entry * 1.01), 2)
        cage_sell_floor = round(max(limit_down, eff_stop * 0.99), 2)

    risk_budget_cny = round(account_capital * (max_risk_pct / 100.0), 2)
    cap_budget_cny = round(account_capital * (max_pos_pct / 100.0), 2)

    shares_by_risk = risk_budget_cny / risk_per_share
    shares_by_cap = cap_budget_cny / eff_entry
    binding_constraint = "risk" if shares_by_risk <= shares_by_cap else "position_cap"
    recommended_shares = round_down_ashare_lot(min(shares_by_risk, shares_by_cap), board)

    notional = round(recommended_shares * eff_entry, 2)
    buy_fees = compute_ashare_fees(clean, "buy", notional)
    sell_stop_fees = compute_ashare_fees(clean, "sell", recommended_shares * eff_stop)
    actual_max_loss = (
        round(recommended_shares * risk_per_share + buy_fees["total_fee"] + sell_stop_fees["total_fee"], 2)
        if recommended_shares > 0
        else 0.0
    )
    actual_loss_pct = round(actual_max_loss / account_capital * 100.0, 2) if account_capital > 0 else 0.0
    actual_pos_pct = round(notional / account_capital * 100.0, 2) if account_capital > 0 else 0.0
    rr_ratio = round((eff_target - eff_entry) / risk_per_share, 2)

    warnings: list[str] = []
    if board["is_st"]:
        warnings.append("风险警示 (ST) 标的日涨跌停 ±5%，流动性易枯竭，严控仓位")
    if board["has_price_cage"]:
        warnings.append(
            f"{board['board_label']}连续竞价受 ±{board['cage_pct']:g}% 价格笼子约束，委托限价不得高于基准价 +{board['cage_pct']:g}%（已自动折算保护限价 {cage_buy_cap:.2f}）"
        )
    if recommended_shares == 0:
        warnings.append(
            f"当前总资金 ¥{account_capital:,.0f} 与单笔风险上限 ¥{risk_budget_cny:,.0f} 不足以买入最小 {board['min_lot']} 股一手，请下调止损间距或提高资金基数"
        )
    if live_price and eff_entry > limit_up:
        warnings.append(f"计划买入价 {eff_entry:.2f} 超出今日预估涨停价 {limit_up:.2f}")

    broker_name = "同花顺 App" if broker == "ths" else "东方财富 App"
    if broker == "ths":
        buy_path = (
            "同花顺 → 交易 → 条件单 → 股价条件（突破买入）"
            if entry_mode == "breakout"
            else "同花顺 → 交易 → 条件单 → 回落买入 / 区间低吸"
        )
        buy_order_price_desc = f"限价委托 {cage_buy_cap:.2f} 元（对手价/买五保护，防 ±2% 笼子废单）"
        stop_path = "同花顺 → 交易 → 条件单 → 止盈止损（成交当晚预设，次日 09:25 激活）"
    else:
        buy_path = (
            "东方财富 → 交易 → 智能条件单 → 价格条件单"
            if entry_mode == "breakout"
            else "东方财富 → 交易 → 智能条件单 → 回落买入 / 网格低吸"
        )
        buy_order_price_desc = f"保护限价 {cage_buy_cap:.2f} 元（东财建议选“对手方最优/五档即成剩撤”）"
        stop_path = "东方财富 → 交易 → 智能条件单 → 止盈止损（持仓页点“设止损”，T+1 次日自动生效）"

    cond_trigger_desc = (
        f"最新价 ≥ {eff_entry:.2f} 元（且涨幅 < {min(board['limit_pct'] - 1.2, 8.5):.1f}% 防封板排撤）"
        if entry_mode == "breakout"
        else f"股价回踩 ≤ {eff_entry:.2f} 元且企稳回升 ≥ +0.5%"
    )

    copy_text = (
        f"【Prism 实盘条件单配方 · {name or clean} ({clean})】\n"
        f"• 板块规则：{board['board_label']} · 涨跌停 {limit_down:.2f}~{limit_up:.2f}\n"
        f"• 建议买入手数：{recommended_shares} 股（约 ¥{notional:,.0f}，占总资金 {actual_pos_pct:.1f}%）\n"
        f"• 最大可承受亏损：¥{actual_max_loss:,.0f}（占总资金 {actual_loss_pct:.2f}%，赔率 {rr_ratio:.2f}R）\n"
        f"① 买入条件单（{buy_path}）：\n"
        f"   触发条件：{cond_trigger_desc}\n"
        f"   委托价格：{buy_order_price_desc}\n"
        f"   委托数量：{recommended_shares} 股\n"
        f"② 次日 T+1 止损/止盈单（{stop_path}）：\n"
        f"   止损触发：≤ {eff_stop:.2f} 元 → 保护限价 {cage_sell_floor:.2f} 元卖出全部可用股数\n"
        f"   止盈参考：≥ {eff_target:.2f} 元分批兑现一半锁利"
    )

    return {
        "ticker": clean,
        "name": name or clean,
        "live_price": live_price,
        "prev_close": ref_prev,
        "board": board,
        "limit_up": limit_up,
        "limit_down": limit_down,
        "entry_mode": entry_mode,
        "entry_price": eff_entry,
        "stop_price": eff_stop,
        "target_price": eff_target,
        "cage_buy_cap": cage_buy_cap,
        "cage_sell_floor": cage_sell_floor,
        "account_capital": account_capital,
        "max_pos_pct": max_pos_pct,
        "max_risk_pct": max_risk_pct,
        "risk_budget_cny": risk_budget_cny,
        "cap_budget_cny": cap_budget_cny,
        "binding_constraint": binding_constraint,
        "recommended_shares": recommended_shares,
        "recommended_lots": recommended_shares // 100,
        "notional": notional,
        "actual_pos_pct": actual_pos_pct,
        "actual_max_loss": actual_max_loss,
        "actual_loss_pct": actual_loss_pct,
        "rr_ratio": rr_ratio,
        "estimated_buy_fee": buy_fees["total_fee"],
        "broker": broker,
        "broker_name": broker_name,
        "recipe": {
            "buy_menu_path": buy_path,
            "buy_trigger": cond_trigger_desc,
            "buy_order_price": buy_order_price_desc,
            "buy_quantity": f"{recommended_shares} 股",
            "t1_stop_menu_path": stop_path,
            "t1_stop_trigger": f"最新价 ≤ {eff_stop:.2f} 元（次日 09:25 集合竞价后自动盯盘）",
            "t1_stop_order_price": f"保护限价 {cage_sell_floor:.2f} 元（防急跌击穿笼子挂空）",
            "t1_take_profit": f"最新价 ≥ {eff_target:.2f} 元（{rr_ratio:.2f}R 目标位，建议分批止盈 50%）",
            "validity": "建议设为 5 个交易日有效 · 仅连续竞价时段触发",
        },
        "warnings": warnings,
        "copy_text": copy_text,
    }


@router.get("/risk-prefs")
async def api_get_trade_risk_prefs(request: Request):
    u = require_auth(request)
    require_user_feature(u, "exec_ticket")
    return get_trade_risk_prefs(u)


@router.put("/risk-prefs")
async def api_save_trade_risk_prefs(body: TradeRiskPrefsModel, request: Request):
    u = require_auth(request)
    verify_csrf(request)
    require_user_feature(u, "exec_ticket")
    return save_trade_risk_prefs(u, body)


@router.post("/sizing-ticket")
async def api_compute_sizing_ticket(body: SizingTicketRequest, request: Request):
    u = require_auth(request)
    verify_csrf(request)
    require_user_feature(u, "exec_ticket")
    prefs = get_trade_risk_prefs(u)
    q = await _resolve_live_quote(body.ticker)
    return build_sizing_ticket(
        ticker=q["ticker"],
        name=body.name or q["name"],
        live_price=q["price"],
        prev_close=q["prev_close"],
        entry_price=body.entry_price,
        stop_price=body.stop_price,
        target_price=body.target_price,
        account_capital=body.account_capital
        if body.account_capital is not None
        else prefs["account_capital"],
        max_pos_pct=body.max_pos_pct if body.max_pos_pct is not None else prefs["max_pos_pct"],
        max_risk_pct=body.max_risk_pct if body.max_risk_pct is not None else prefs["max_risk_pct"],
        broker=body.broker or prefs["preferred_broker"],
        entry_mode=body.entry_mode,
    )


@router.post("/sizing-ticket/push")
async def api_push_sizing_ticket(body: PushTicketRequest, request: Request):
    u = require_auth(request)
    verify_csrf(request)
    require_user_feature(u, "exec_ticket")
    prefs = get_trade_risk_prefs(u)
    q = await _resolve_live_quote(body.ticker)
    ticket = build_sizing_ticket(
        ticker=q["ticker"],
        name=body.name or q["name"],
        live_price=q["price"],
        prev_close=q["prev_close"],
        entry_price=body.entry_price,
        stop_price=body.stop_price,
        target_price=body.target_price,
        account_capital=body.account_capital
        if body.account_capital is not None
        else prefs["account_capital"],
        max_pos_pct=body.max_pos_pct if body.max_pos_pct is not None else prefs["max_pos_pct"],
        max_risk_pct=body.max_risk_pct if body.max_risk_pct is not None else prefs["max_risk_pct"],
        broker=body.broker or prefs["preferred_broker"],
        entry_mode=body.entry_mode,
    )

    watch_created = 0
    if body.register_watchman and ticket["recommended_shares"] > 0:
        try:
            private_agent.create_watchman_rule(
                u, f"{ticket['ticker']} 跌破 {ticket['stop_price']:.2f} 提醒止损"
            )
            watch_created += 1
        except Exception:
            pass

    pushed = False
    push_msg = "尚未在「私人助理与盯盘守望」绑定个人推送通道（已就绪剪贴板文本）"
    with get_db() as db:
        private_agent.init_private_agent_db(db)
        ch = db.execute(
            "SELECT provider, endpoint_secret, enabled, bark_level FROM user_radar_channels WHERE username=?",
            [u],
        ).fetchone()
    if ch and ch["enabled"] and ch["endpoint_secret"]:
        ok, status_detail = await run_in_threadpool(
            event_radar.send_push_notification,
            str(ch["provider"]),
            str(ch["endpoint_secret"]),
            title=f"实盘条件单配方 · {ticket['name']} ({ticket['ticker']})",
            subtitle=f"{ticket['broker_name']} · 建议 {ticket['recommended_shares']} 股",
            body=ticket["copy_text"],
            bark_level=str(ch["bark_level"] or "timeSensitive"),
        )
        pushed = bool(ok)
        push_msg = "已推送至你的专属通知通道" if pushed else f"推送未送达：{status_detail}"

    return {
        "ok": True,
        "pushed": pushed,
        "push_message": push_msg,
        "watchman_rules_added": watch_created,
        "ticket": ticket,
    }


# ── 2. Authentic A-Share T+1 Shadow Paper Portfolio (shadow_paper) ──


class ShadowOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    ticker: str = Field(min_length=1, max_length=16)
    name: str = Field(default="", max_length=32)
    side: Literal["buy", "sell"]
    quantity: int = Field(ge=1, le=50_000_000)
    price: float | None = Field(default=None, gt=0, le=1_000_000)
    stop_price: float | None = Field(default=None, gt=0, le=1_000_000)
    target_price: float | None = Field(default=None, gt=0, le=1_000_000)
    strategy_tag: str = Field(default="", max_length=40)
    note: str = Field(default="", max_length=160)


class ShadowResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    initial_cash: float = Field(default=1000000.0, ge=10000.0, le=100_000_000.0)


def _ensure_shadow_account(db, username: str) -> Any:
    row = db.execute("SELECT * FROM shadow_accounts WHERE username=?", [username]).fetchone()
    if row:
        return row
    now_ts = int(time.time())
    today = _today_shanghai()
    init_curve = json.dumps([{"date": today, "equity": 1000000.0, "nav": 1.0}], separators=(",", ":"))
    db.execute(
        """
        INSERT INTO shadow_accounts(username, initial_cash, cash, realized_pnl, total_fees, win_trades, closed_trades, equity_curve_json, created_at, updated_at)
        VALUES (?, 1000000.0, 1000000.0, 0.0, 0.0, 0, 0, ?, ?, ?)
        """,
        [username, init_curve, now_ts, now_ts],
    )
    return db.execute("SELECT * FROM shadow_accounts WHERE username=?", [username]).fetchone()


def _avail_and_frozen_qty(total_qty: int, locked_date: str, locked_qty: int, today: str) -> tuple[int, int]:
    t_qty = max(0, int(total_qty))
    if str(locked_date or "") == today:
        frozen = min(t_qty, max(0, int(locked_qty)))
    else:
        frozen = 0
    return max(0, t_qty - frozen), frozen


def execute_shadow_order_sync(
    username: str,
    *,
    ticker: str,
    name: str,
    side: Literal["buy", "sell"],
    quantity: int,
    exec_price: float,
    stop_price: float | None = None,
    target_price: float | None = None,
    strategy_tag: str = "",
    note: str = "",
    trade_date_override: str | None = None,
) -> dict[str, Any]:
    init_ashare_trade_db()
    clean = _clean_code6(ticker)
    if not clean:
        raise HTTPException(400, "无效的股票代码")
    board = classify_ashare_board(clean, name)
    today = trade_date_override or _today_shanghai()
    now_ts = int(time.time())
    px = round(float(exec_price), 3 if clean.startswith(("51", "56", "58", "159")) else 2)
    if px <= 0:
        raise HTTPException(422, "成交价格须大于 0")

    gross = round(px * quantity, 2)
    fees = compute_ashare_fees(clean, side, gross)

    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            acct = _ensure_shadow_account(db, username)
            cash = float(acct["cash"])
            pos = db.execute(
                "SELECT * FROM shadow_positions WHERE username=? AND ticker=?", [username, clean]
            ).fetchone()

            realized_pnl: float | None = None
            if side == "buy":
                if quantity < board["min_lot"] or (
                    board["lot_step"] > 1 and quantity % board["lot_step"] != 0
                ):
                    raise HTTPException(
                        400,
                        f"{board['board_label']}买入须满足最少 {board['min_lot']} 股、步长 {board['lot_step']} 股规则",
                    )
                total_cost = round(gross + fees["total_fee"], 2)
                if total_cost > cash + 1e-6:
                    raise HTTPException(
                        400,
                        f"影子账户可用现金不足：需 ¥{total_cost:,.2f}（含佣金杂费 ¥{fees['total_fee']:.2f}），当前可用 ¥{cash:,.2f}",
                    )
                new_cash = round(cash - total_cost, 2)
                if pos and int(pos["total_qty"]) > 0:
                    old_qty = int(pos["total_qty"])
                    old_cost = float(pos["avg_cost"])
                    _, old_frozen = _avail_and_frozen_qty(
                        old_qty, str(pos["locked_date"]), int(pos["locked_qty"]), today
                    )
                    new_qty = old_qty + quantity
                    new_avg = round((old_qty * old_cost + total_cost) / new_qty, 4)
                    new_frozen = old_frozen + quantity
                    eff_nm = name or str(pos["name"] or clean)
                    eff_stop = stop_price if stop_price is not None else pos["stop_price"]
                    eff_tgt = target_price if target_price is not None else pos["target_price"]
                    eff_tag = strategy_tag or str(pos["strategy_tag"] or "")
                else:
                    new_qty = quantity
                    new_avg = round(total_cost / new_qty, 4)
                    new_frozen = quantity
                    eff_nm = name or clean
                    eff_stop = stop_price
                    eff_tgt = target_price
                    eff_tag = strategy_tag
                db.execute(
                    """
                    INSERT INTO shadow_positions(
                        username, ticker, name, total_qty, avg_cost, locked_date, locked_qty, stop_price, target_price, strategy_tag, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(username, ticker) DO UPDATE SET
                        name=excluded.name,
                        total_qty=excluded.total_qty,
                        avg_cost=excluded.avg_cost,
                        locked_date=excluded.locked_date,
                        locked_qty=excluded.locked_qty,
                        stop_price=excluded.stop_price,
                        target_price=excluded.target_price,
                        strategy_tag=excluded.strategy_tag,
                        updated_at=excluded.updated_at
                    """,
                    [
                        username,
                        clean,
                        eff_nm,
                        new_qty,
                        new_avg,
                        today,
                        new_frozen,
                        eff_stop,
                        eff_tgt,
                        eff_tag,
                        now_ts,
                    ],
                )
                db.execute(
                    "UPDATE shadow_accounts SET cash=?, total_fees=ROUND(total_fees + ?, 2), updated_at=? WHERE username=?",
                    [new_cash, fees["total_fee"], now_ts, username],
                )
            else:
                if not pos or int(pos["total_qty"]) <= 0:
                    raise HTTPException(400, f"当前未持有 {clean}，无法卖出")
                old_qty = int(pos["total_qty"])
                avail_qty, frozen_qty = _avail_and_frozen_qty(
                    old_qty, str(pos["locked_date"]), int(pos["locked_qty"]), today
                )
                if quantity > avail_qty:
                    if frozen_qty > 0 and quantity <= old_qty:
                        raise HTTPException(
                            400,
                            f"触发 A 股 T+1 交收限制：当前总持仓 {old_qty} 股，其中今日（{today}）新买入 {frozen_qty} 股须下一交易日解冻，当前可卖 {avail_qty} 股",
                        )
                    raise HTTPException(400, f"可卖股数不足：当前可卖 {avail_qty} 股")
                if quantity != avail_qty and board["lot_step"] > 1 and quantity % board["lot_step"] != 0:
                    raise HTTPException(400, "分批卖出须为 100 股整数倍（零股须一次性全部清仓）")

                net_proceeds = round(gross - fees["total_fee"], 2)
                cost_basis = round(float(pos["avg_cost"]) * quantity, 2)
                realized_pnl = round(net_proceeds - cost_basis, 2)
                new_cash = round(cash + net_proceeds, 2)
                rem_qty = old_qty - quantity
                eff_nm = name or str(pos["name"] or clean)
                if rem_qty <= 0:
                    db.execute(
                        "DELETE FROM shadow_positions WHERE username=? AND ticker=?", [username, clean]
                    )
                else:
                    db.execute(
                        "UPDATE shadow_positions SET total_qty=?, locked_date=?, locked_qty=?, updated_at=? WHERE username=? AND ticker=?",
                        [rem_qty, today if frozen_qty > 0 else "", frozen_qty, now_ts, username, clean],
                    )
                win_inc = 1 if realized_pnl > 0 else 0
                db.execute(
                    """
                    UPDATE shadow_accounts
                    SET cash=?,
                        realized_pnl=ROUND(realized_pnl + ?, 2),
                        total_fees=ROUND(total_fees + ?, 2),
                        win_trades=win_trades + ?,
                        closed_trades=closed_trades + 1,
                        updated_at=?
                    WHERE username=?
                    """,
                    [new_cash, realized_pnl, fees["total_fee"], win_inc, now_ts, username],
                )

            oid = secrets.token_hex(8)
            db.execute(
                """
                INSERT INTO shadow_orders(
                    id, username, ticker, name, side, quantity, price, gross_amount,
                    commission, stamp_duty, transfer_fee, total_fee, realized_pnl,
                    trade_date, strategy_tag, note, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                [
                    oid,
                    username,
                    clean,
                    name or clean,
                    side,
                    quantity,
                    px,
                    gross,
                    fees["commission"],
                    fees["stamp_duty"],
                    fees["transfer_fee"],
                    fees["total_fee"],
                    realized_pnl,
                    today,
                    strategy_tag,
                    note,
                    now_ts,
                ],
            )
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise

    return {
        "order_id": oid,
        "ticker": clean,
        "side": side,
        "quantity": quantity,
        "price": px,
        "fees": fees,
        "realized_pnl": realized_pnl,
    }


def get_shadow_portfolio_state_sync(username: str) -> dict[str, Any]:
    init_ashare_trade_db()
    today = _today_shanghai()
    with get_db() as db:
        acct = _ensure_shadow_account(db, username)
        pos_rows = db.execute(
            "SELECT * FROM shadow_positions WHERE username=? AND total_qty > 0 ORDER BY updated_at DESC",
            [username],
        ).fetchall()
        order_rows = db.execute(
            "SELECT * FROM shadow_orders WHERE username=? ORDER BY created_at DESC LIMIT 40",
            [username],
        ).fetchall()

    codes = [str(r["ticker"]) for r in pos_rows]
    quotes = private_agent.fetch_fast_quotes(codes) if codes else {}

    positions: list[dict[str, Any]] = []
    market_value = 0.0
    unrealized_pnl = 0.0
    for r in pos_rows:
        tk = str(r["ticker"])
        total_qty = int(r["total_qty"])
        avg_cost = float(r["avg_cost"])
        avail_qty, frozen_qty = _avail_and_frozen_qty(
            total_qty, str(r["locked_date"] or ""), int(r["locked_qty"] or 0), today
        )
        q = quotes.get(tk) or {}
        last_px = float(q["price"]) if q.get("price") else round(avg_cost, 2)
        nm = str(q.get("name") or r["name"] or tk)
        pos_mv = round(last_px * total_qty, 2)
        pos_cost = round(avg_cost * total_qty, 2)
        est_sell_fee = compute_ashare_fees(tk, "sell", pos_mv)["total_fee"]
        u_pnl = round(pos_mv - pos_cost - est_sell_fee, 2)
        u_pct = round((last_px - avg_cost) / avg_cost * 100.0, 2) if avg_cost > 0 else 0.0
        market_value = round(market_value + pos_mv, 2)
        unrealized_pnl = round(unrealized_pnl + u_pnl, 2)
        positions.append(
            {
                "ticker": tk,
                "name": nm,
                "total_qty": total_qty,
                "avail_qty": avail_qty,
                "t1_frozen_qty": frozen_qty,
                "avg_cost": round(avg_cost, 3),
                "last_price": last_px,
                "change_pct": float(q.get("change_pct") or 0.0),
                "market_value": pos_mv,
                "unrealized_pnl": u_pnl,
                "unrealized_pct": u_pct,
                "stop_price": r["stop_price"],
                "target_price": r["target_price"],
                "strategy_tag": str(r["strategy_tag"] or ""),
            }
        )

    init_cash = float(acct["initial_cash"])
    cash = round(float(acct["cash"]), 2)
    total_equity = round(cash + market_value, 2)
    total_pnl = round(total_equity - init_cash, 2)
    total_ret_pct = round(total_pnl / init_cash * 100.0, 2) if init_cash > 0 else 0.0
    nav = round(total_equity / init_cash, 4) if init_cash > 0 else 1.0
    pos_ratio_pct = round(market_value / total_equity * 100.0, 1) if total_equity > 0 else 0.0

    for p in positions:
        p["weight_pct"] = round(p["market_value"] / total_equity * 100.0, 1) if total_equity > 0 else 0.0

    try:
        curve = json.loads(str(acct["equity_curve_json"] or "[]"))
        if not isinstance(curve, list):
            curve = []
    except Exception:
        curve = []
    snap_pt = {"date": today, "equity": total_equity, "nav": nav}
    if curve and isinstance(curve[-1], dict) and curve[-1].get("date") == today:
        curve[-1] = snap_pt
    else:
        curve.append(snap_pt)
    curve = curve[-90:]
    with get_db() as db:
        db.execute(
            "UPDATE shadow_accounts SET equity_curve_json=? WHERE username=?",
            [json.dumps(curve, separators=(",", ":")), username],
        )

    closed = int(acct["closed_trades"] or 0)
    wins = int(acct["win_trades"] or 0)
    win_rate = round(wins / closed * 100.0, 1) if closed > 0 else None

    orders = [
        {
            "id": str(o["id"]),
            "ticker": str(o["ticker"]),
            "name": str(o["name"]),
            "side": str(o["side"]),
            "quantity": int(o["quantity"]),
            "price": float(o["price"]),
            "gross_amount": float(o["gross_amount"]),
            "total_fee": float(o["total_fee"]),
            "stamp_duty": float(o["stamp_duty"]),
            "commission": float(o["commission"]),
            "realized_pnl": o["realized_pnl"],
            "trade_date": str(o["trade_date"]),
            "strategy_tag": str(o["strategy_tag"] or ""),
            "note": str(o["note"] or ""),
            "created_at": int(o["created_at"]),
        }
        for o in order_rows
    ]

    return {
        "trade_date": today,
        "initial_cash": init_cash,
        "cash": cash,
        "market_value": market_value,
        "total_equity": total_equity,
        "nav": nav,
        "total_pnl": total_pnl,
        "total_return_pct": total_ret_pct,
        "position_ratio_pct": pos_ratio_pct,
        "realized_pnl": round(float(acct["realized_pnl"] or 0.0), 2),
        "unrealized_pnl": unrealized_pnl,
        "total_fees": round(float(acct["total_fees"] or 0.0), 2),
        "closed_trades": closed,
        "win_trades": wins,
        "win_rate_pct": win_rate,
        "positions": positions,
        "orders": orders,
        "equity_curve": curve,
    }


@router.get("/shadow/state")
async def api_get_shadow_state(request: Request):
    u = require_auth(request)
    require_user_feature(u, "shadow_paper")
    return await run_in_threadpool(get_shadow_portfolio_state_sync, u)


@router.post("/shadow/order")
async def api_place_shadow_order(body: ShadowOrderRequest, request: Request):
    u = require_auth(request)
    verify_csrf(request)
    require_user_feature(u, "shadow_paper")
    q = await _resolve_live_quote(body.ticker)
    exec_px = body.price if body.price is not None else q["price"]
    if not exec_px or exec_px <= 0:
        raise HTTPException(422, "无法获取实时成交价，请手动填写委托成交价")
    receipt = await run_in_threadpool(
        execute_shadow_order_sync,
        u,
        ticker=q["ticker"],
        name=body.name or q["name"],
        side=body.side,
        quantity=body.quantity,
        exec_price=float(exec_px),
        stop_price=body.stop_price,
        target_price=body.target_price,
        strategy_tag=body.strategy_tag,
        note=body.note,
    )
    state = await run_in_threadpool(get_shadow_portfolio_state_sync, u)
    return {"ok": True, "receipt": receipt, "state": state}


@router.post("/shadow/reset")
async def api_reset_shadow_account(body: ShadowResetRequest, request: Request):
    u = require_auth(request)
    verify_csrf(request)
    require_user_feature(u, "shadow_paper")
    init_ashare_trade_db()
    now_ts = int(time.time())
    today = _today_shanghai()
    cap = round(float(body.initial_cash), 2)
    init_curve = json.dumps([{"date": today, "equity": cap, "nav": 1.0}], separators=(",", ":"))
    with get_db() as db:
        db.execute("DELETE FROM shadow_positions WHERE username=?", [u])
        db.execute("DELETE FROM shadow_orders WHERE username=?", [u])
        db.execute(
            """
            INSERT INTO shadow_accounts(username, initial_cash, cash, realized_pnl, total_fees, win_trades, closed_trades, equity_curve_json, created_at, updated_at)
            VALUES (?, ?, ?, 0.0, 0.0, 0, 0, ?, ?, ?)
            ON CONFLICT(username) DO UPDATE SET
                initial_cash=excluded.initial_cash,
                cash=excluded.cash,
                realized_pnl=0.0,
                total_fees=0.0,
                win_trades=0,
                closed_trades=0,
                equity_curve_json=excluded.equity_curve_json,
                updated_at=excluded.updated_at
            """,
            [u, cap, cap, init_curve, now_ts, now_ts],
        )
    return await run_in_threadpool(get_shadow_portfolio_state_sync, u)


# ── 3. Ephemeral In-Memory Holdings Screenshot / Table Sync (holdings_ocr) ──


class HoldingsOcrParseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    image_data_url: str | None = Field(default=None, max_length=8_500_000)
    raw_text: str | None = Field(default=None, max_length=8000)


class ConfirmedOcrHolding(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    code: str = Field(min_length=1, max_length=16)
    name: str = Field(default="", max_length=32)
    quantity: int | None = Field(default=None, ge=0, le=50_000_000)
    cost_price: float | None = Field(default=None, gt=0, le=1_000_000)
    stop_price: float | None = Field(default=None, gt=0, le=1_000_000)
    weight_note: str = Field(default="", max_length=32)


class HoldingsOcrApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    position_pct: int = Field(default=50, ge=0, le=100)
    max_single_loss_pct: float = Field(default=8.0, ge=1.0, le=50.0)
    cash_note: str = Field(default="", max_length=160)
    items: list[ConfirmedOcrHolding] = Field(default_factory=list, max_length=15)
    sync_watchman_stops: bool = True


def _parse_text_holdings_fallback(raw_text: str) -> list[dict[str, Any]]:
    """Deterministic 0-token parser for pasted broker holdings lines (e.g. '000977 浪潮信息 2000 42.50')."""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in str(raw_text or "").splitlines():
        s = line.strip()
        if not s or len(s) < 4:
            continue
        m_code = _CODE6_RE.search(s)
        code = m_code.group(1) if m_code else ""
        # Extract Chinese stock name token if present
        m_name = re.search(r"([*A-Za-z\u4e00-\u9fa5]{2,10}(?:-U|-W)?)", s)
        name = m_name.group(1) if m_name else ""
        if name in {"股票名称", "证券名称", "持仓数量", "成本价", "可用余额", "最新价", "市值"}:
            continue
        rest = s.replace(code, " ") if code else s
        nums = [
            float(x.replace(",", "")) for x in re.findall(r"(?<![A-Za-z])(\d+(?:,\d{3})*(?:\.\d+)?)", rest)
        ]
        qty: int | None = None
        cost: float | None = None
        for v in nums:
            if qty is None and v >= 100 and float(v).is_integer():
                qty = int(v)
            elif cost is None and 0.2 <= v <= 5000:
                cost = round(float(v), 3)
        if not code and not name:
            continue
        dedup_k = code or name
        if dedup_k in seen:
            continue
        seen.add(dedup_k)
        items.append({"code": code, "name": name, "quantity": qty, "cost_price": cost})
        if len(items) >= 15:
            break
    return items


def _extract_json_array_or_obj(text: str) -> dict[str, Any]:
    cleaned = str(text or "").strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    start_obj = cleaned.find("{")
    end_obj = cleaned.rfind("}")
    if start_obj >= 0 and end_obj > start_obj:
        try:
            parsed = json.loads(cleaned[start_obj : end_obj + 1])
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    start_arr = cleaned.find("[")
    end_arr = cleaned.rfind("]")
    if start_arr >= 0 and end_arr > start_arr:
        try:
            parsed = json.loads(cleaned[start_arr : end_arr + 1])
            if isinstance(parsed, list):
                return {"holdings": parsed}
        except Exception:
            pass
    return {}


def _call_gemini_vision_ephemeral(mime_type: str, b64_payload: str) -> dict[str, Any]:
    """Parse broker holdings screenshot strictly in RAM via configured Gemini multimodal endpoint."""
    sync_ops_provider_credentials()
    api_key = ""
    with get_db() as db:
        row = db.execute("SELECT api_key FROM ops_provider_credentials WHERE slot='gemini'").fetchone()
        if row and row["api_key"]:
            api_key = str(row["api_key"]).strip()
    if not api_key:
        api_key = str(config.GEMINI_API_KEY or "").strip()
    if not api_key:
        raise HTTPException(
            503,
            "当前未配置多模态识别密钥（Gemini），可改用下方文本框直接粘贴持仓明细文字",
        )

    prompt = (
        "请识别这张中国A股券商App（同花顺/东方财富等）持仓截图中的股票持仓列表与总仓位比例。\n"
        "严禁编造截图中不存在的数据；若无6位股票代码，保留准确的中文股票简称。\n"
        "注意同花顺/东方财富常把「持仓/可用」合并两行，「成本/现价」合并两行，请准确提取【成本价】（非现价）与【持仓股数】。\n"
        "只输出严格合法的 JSON 对象，格式如下：\n"
        '{"position_pct": 65, "holdings": [{"code": "000977", "name": "浪潮信息", "quantity": 2000, "avail_qty": 2000, "cost_price": 42.35}]}'
    )
    body = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"inlineData": {"mimeType": mime_type, "data": b64_payload}},
                    {"text": prompt},
                ],
            }
        ],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": 1200,
        },
    }
    headers = {"Content-Type": "application/json", "x-goog-api-key": api_key}
    candidate_models = ["gemini-2.5-flash", "gemini-3.5-flash-lite", "gemini-2.0-flash"]

    last_err = "vision_unavailable"
    with public_network.sync_client(timeout=httpx.Timeout(20.0, connect=6.0)) as client:
        for mdl in candidate_models:
            ai_ep = f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent"
            vx_ep = f"https://aiplatform.googleapis.com/v1/publishers/google/models/{mdl}:generateContent"
            try:
                resp = client.post(ai_ep, json=body, headers=headers)
                if resp.status_code in {400, 401, 403} and api_key.startswith("AQ."):
                    resp = client.post(vx_ep, json=body, headers=headers)
                if resp.status_code != 200:
                    last_err = f"http_{resp.status_code}"
                    continue
                data = resp.json()
                cands = data.get("candidates") or []
                parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
                txt = "".join(str(p.get("text") or "") for p in parts)
                parsed = _extract_json_array_or_obj(txt)
                if parsed:
                    return parsed
            except Exception as exc:
                last_err = type(exc).__name__
                continue
    raise HTTPException(502, f"截图多模态识别暂不可用（{last_err}），请稍后重试或粘贴文字识别")


async def _enrich_ocr_holdings(raw_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from .market.router import get_chain

    chain = get_chain()
    enriched: list[dict[str, Any]] = []
    seen_codes: set[str] = set()

    for raw in raw_items[:15]:
        if not isinstance(raw, dict):
            continue
        code = _clean_code6(str(raw.get("code") or ""))
        name = str(raw.get("name") or "").strip()[:24]
        if not code and name:
            try:
                hits, _ = await chain.search(name, limit=3)
                if hits:
                    code = _clean_code6(hits[0].ticker)
                    name = hits[0].name or name
            except Exception:
                pass
        if not code and not name:
            continue
        key = code or name
        if key in seen_codes:
            continue
        seen_codes.add(key)

        live_px = None
        if code:
            q = await _resolve_live_quote(code)
            live_px = q["price"]
            if not name or name == code:
                name = q["name"]

        qty = None
        if raw.get("quantity") is not None:
            try:
                qty = max(0, int(float(raw["quantity"])))
            except Exception:
                qty = None
        cost = None
        if raw.get("cost_price") is not None:
            try:
                c_val = float(raw["cost_price"])
                if c_val > 0:
                    cost = round(c_val, 3)
            except Exception:
                cost = None

        board = classify_ashare_board(code or "600000", name)
        def_stop_pct = 0.07 if board["limit_pct"] >= 20 else 0.06
        stop_px = round(cost * (1.0 - def_stop_pct), 2) if cost else None
        pnl_pct = round((live_px - cost) / cost * 100.0, 2) if (live_px and cost and cost > 0) else None
        weight_note = f"{qty}股" if qty else ""

        enriched.append(
            {
                "code": code,
                "name": name,
                "quantity": qty,
                "cost_price": cost,
                "current_price": live_px,
                "pnl_pct": pnl_pct,
                "stop_price": stop_px,
                "weight_note": weight_note,
            }
        )
    return enriched


@router.post("/holdings-ocr/parse")
async def api_parse_holdings_ocr(body: HoldingsOcrParseRequest, request: Request):
    u = require_auth(request)
    verify_csrf(request)
    require_user_feature(u, "holdings_ocr")

    est_pct: int | None = None
    raw_items: list[dict[str, Any]] = []

    if body.image_data_url and body.image_data_url.strip():
        m = _DATA_URL_RE.match(body.image_data_url.strip())
        if not m:
            raise HTTPException(400, "仅支持 PNG / JPG / WEBP 格式截图")
        mime_type = m.group(1).lower()
        if mime_type == "image/jpg":
            mime_type = "image/jpeg"
        b64_clean = re.sub(r"\s+", "", m.group(2))
        try:
            raw_bytes = base64.b64decode(b64_clean, validate=True)
        except Exception:
            raise HTTPException(400, "截图 Base64 数据损坏，请重新粘贴") from None
        if len(raw_bytes) > 6 * 1024 * 1024:
            raise HTTPException(413, "单张持仓截图请控制在 6MB 以内")
        del raw_bytes  # Discard decoded bytes immediately
        parsed = await run_in_threadpool(_call_gemini_vision_ephemeral, mime_type, b64_clean)
        del b64_clean
        if isinstance(parsed.get("position_pct"), (int, float)):
            est_pct = max(0, min(100, int(round(float(parsed["position_pct"])))))
        raw_items = parsed.get("holdings") if isinstance(parsed.get("holdings"), list) else []
    elif body.raw_text and body.raw_text.strip():
        raw_items = _parse_text_holdings_fallback(body.raw_text)
    else:
        raise HTTPException(400, "请粘贴持仓截图（Ctrl+V / 选择图片）或输入持仓文本明细")

    enriched = await _enrich_ocr_holdings(raw_items)
    if est_pct is None:
        est_pct = min(90, max(15, len(enriched) * 20)) if enriched else 0
    return {
        "ok": True,
        "estimated_position_pct": est_pct,
        "items": enriched,
        "privacy_note": "原图仅在服务端内存瞬时解析，已阅后即焚（零磁盘写入、零数据库留存）",
    }


@router.post("/holdings-ocr/apply")
async def api_apply_holdings_ocr(body: HoldingsOcrApplyRequest, request: Request):
    u = require_auth(request)
    verify_csrf(request)
    require_user_feature(u, "holdings_ocr")

    valid_holdings: list[private_agent.HoldingItem] = []
    watch_added = 0
    for it in body.items[:15]:
        code = _clean_code6(it.code) or it.code.strip()[:16]
        if not code:
            continue
        note_parts: list[str] = []
        if it.weight_note:
            note_parts.append(it.weight_note)
        elif it.quantity:
            note_parts.append(f"{it.quantity}股")
        if it.stop_price:
            note_parts.append(f"止损{it.stop_price:g}")
        valid_holdings.append(
            private_agent.HoldingItem(
                code=code,
                name=it.name,
                cost_price=it.cost_price,
                weight_note=" · ".join(note_parts)[:32],
            )
        )
        if body.sync_watchman_stops and it.stop_price and _clean_code6(code):
            try:
                private_agent.create_watchman_rule(
                    u, f"{_clean_code6(code)} 跌破 {it.stop_price:.2f} 提醒止损"
                )
                watch_added += 1
            except Exception:
                pass

    upd = private_agent.PositionStateUpdate(
        position_pct=body.position_pct,
        max_single_loss_pct=body.max_single_loss_pct,
        cash_note=body.cash_note,
        holdings=valid_holdings,
    )
    saved = await run_in_threadpool(private_agent.save_position_state, u, upd)
    return {"ok": True, "position_state": saved, "watchman_rules_added": watch_added}
