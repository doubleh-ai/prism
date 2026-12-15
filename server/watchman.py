"""Layer-1 Private Position State & Proactive Personal Watchman Sentinel."""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import background_monitor, web_push
from .auth import verify_csrf
from .circle_intel import (
    _FUTURES_NAME_MAP,
    _INDEX_ALIASES,
    Owner,
    _has_table,
    _jdump,
    _jload,
    fetch_fast_quotes,
    init_private_agent_db,
    resolve_facade_attr,
)
from .database import get_db
from .work_lifecycle import LifecycleError, Manager

log = logging.getLogger("stock-app")

private_router = APIRouter(prefix="/api/private-agent", tags=["private-agent"])

WatchRuleKind = Literal[
    "price_above",
    "price_below",
    "change_pct_above",
    "change_pct_below",
    "keyword_hit",
]


# ── Layer-1 Private Position State (Strictly Owner-Only) ──


class HoldingItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    code: str = Field(min_length=1, max_length=16)
    name: str = Field(default="", max_length=32)
    cost_price: float | None = Field(default=None, gt=0, le=1_000_000)
    weight_note: str = Field(default="", max_length=32)


class PositionStateUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    position_pct: int = Field(ge=0, le=100)
    max_single_loss_pct: float = Field(default=8.0, ge=1.0, le=50.0)
    cash_note: str = Field(default="", max_length=160)
    holdings: list[HoldingItem] = Field(default_factory=list, max_length=15)


def get_position_state_in_tx(db, owner: str) -> dict[str, Any]:
    row = (
        db.execute("SELECT * FROM user_position_state WHERE username=?", [owner]).fetchone()
        if _has_table(db, "user_position_state")
        else None
    )
    if not row:
        return {
            "configured": False,
            "position_pct": 0,
            "tier_label": "未设置底牌",
            "max_single_loss_pct": 8.0,
            "cash_note": "",
            "holdings": [],
            "updated_at": None,
        }
    pct = int(row["position_pct"])
    tier = (
        "空仓观望 (0%)"
        if pct == 0
        else "轻仓试错 (≤30%)"
        if pct <= 30
        else "中等底仓 (31%~65%)"
        if pct <= 65
        else "重仓博弈 (66%~85%)"
        if pct <= 85
        else "极高满仓 (>85%)"
    )
    return {
        "configured": True,
        "position_pct": pct,
        "tier_label": tier,
        "max_single_loss_pct": float(row["max_single_loss_pct"]),
        "cash_note": str(row["cash_note"] or ""),
        "holdings": _jload(row["holdings_json"], []),
        "updated_at": int(row["updated_at"]),
    }


def save_position_state(owner: str, body: PositionStateUpdate) -> dict[str, Any]:
    init_private_agent_db()
    now_ts = int(time.time())
    holdings = [h.model_dump() for h in body.holdings]
    with get_db() as db:
        db.execute(
            """
            INSERT INTO user_position_state(username, position_pct, max_single_loss_pct, cash_note, holdings_json, updated_at)
            VALUES (?,?,?,?,?,?)
            ON CONFLICT(username) DO UPDATE SET
                position_pct=excluded.position_pct,
                max_single_loss_pct=excluded.max_single_loss_pct,
                cash_note=excluded.cash_note,
                holdings_json=excluded.holdings_json,
                updated_at=excluded.updated_at
            """,
            [
                owner,
                body.position_pct,
                round(body.max_single_loss_pct, 1),
                body.cash_note,
                _jdump(holdings),
                now_ts,
            ],
        )
        return get_position_state_in_tx(db, owner)


# ── Proactive Personal Watchman (0-Token Natural Language Sentinel + Personal Push) ──


def compile_watchman_sentence(raw_text: str) -> dict[str, Any]:
    """Compile a plain-Chinese watch instruction into a deterministic 0-token rule."""
    text = re.sub(r"\s+", " ", str(raw_text or "")).strip()
    if len(text) < 3 or len(text) > 240:
        raise ValueError("请输入清晰的盯盘条件，例如：600519 跌破 1480 提醒我")

    target_code = ""
    target_name = ""
    for alias, (icode, iname) in _INDEX_ALIASES.items():
        if alias in text:
            target_code, target_name = icode, iname
            break
    if not target_code:
        m_eq = re.search(r"(?<!\d)([036]\d{5}|5[168]\d{4}|159\d{3}|8\d{5}|688\d{3})(?!\d)", text)
        if m_eq:
            target_code = m_eq.group(1)
            target_name = target_code
    if not target_code:
        for kw, (fcode, fname) in _FUTURES_NAME_MAP.items():
            if kw in text:
                target_code, target_name = fcode, fname
                break
    if not target_code:
        m_fut = re.search(r"\b([A-Za-z]{1,2})\b", text)
        if m_fut and m_fut.group(1).upper() in {v[0] for v in _FUTURES_NAME_MAP.values()}:
            target_code = m_fut.group(1).upper()
            target_name = target_code

    m_pct = re.search(r"(涨|拉升|跌|回撤|下杀)[^0-9\-+]{0,6}([+-]?\d+(?:\.\d+)?)\s*%", text)
    if m_pct and target_code:
        is_up = m_pct.group(1) in {"涨", "拉升"}
        val = abs(float(m_pct.group(2)))
        return {
            "rule_kind": "change_pct_above" if is_up else "change_pct_below",
            "target_code": target_code,
            "target_name": target_name,
            "threshold": val if is_up else -val,
            "keyword": "",
        }

    m_px = re.search(
        r"(跌破|低于|下破|回踩到|回调到|不破|突破|站上|高于|上穿|涨到|触及)\s*([0-9]+(?:\.[0-9]+)?)",
        text,
    )
    if m_px and target_code:
        verb = m_px.group(1)
        px = float(m_px.group(2))
        if px <= 0:
            raise ValueError("目标价格须大于 0")
        is_below = verb in {"跌破", "低于", "下破", "回踩到", "回调到"}
        return {
            "rule_kind": "price_below" if is_below else "price_above",
            "target_code": target_code,
            "target_name": target_name,
            "threshold": px,
            "keyword": "",
        }

    kw_clean = re.sub(
        r"^(帮我盯着|帮我关注|盯着|关注|当|如果|一旦|风向雷达|风向|圈内情报|消息|命中|出现|有关)\s*[：:]*",
        "",
        text,
    )
    kw_clean = re.sub(r"(的时候)?(请)?(发微信|推送|通知|提醒|叫)我.*$", "", kw_clean).strip(" ，。！？“”\"'")
    if len(kw_clean) < 2:
        kw_clean = target_name or text[:24]
    return {
        "rule_kind": "keyword_hit",
        "target_code": target_code or "RADAR",
        "target_name": f"关键词「{kw_clean[:20]}」",
        "threshold": 0.0,
        "keyword": kw_clean[:32],
    }


def _describe_watch_rule(r) -> str:
    kind = r["rule_kind"]
    name = r["target_name"] or r["target_code"]
    th = float(r["threshold"] or 0.0)
    if kind == "price_above":
        return f"{name} ({r['target_code']}) 价格 ≥ {th:g}"
    if kind == "price_below":
        return f"{name} ({r['target_code']}) 价格 ≤ {th:g}"
    if kind == "change_pct_above":
        return f"{name} ({r['target_code']}) 当日涨幅 ≥ +{abs(th):g}%"
    if kind == "change_pct_below":
        return f"{name} ({r['target_code']}) 当日跌幅 ≤ -{abs(th):g}%"
    return f"风向雷达 / 圈内情报命中「{r['keyword']}」"


def create_watchman_rule(owner: str, raw_text: str) -> dict[str, Any]:
    init_private_agent_db()
    spec = compile_watchman_sentence(raw_text)
    now_ts = int(time.time())
    rid = secrets.token_hex(10)
    with get_db() as db:
        cnt = db.execute(
            "SELECT COUNT(*) FROM user_watchman_rules WHERE username=? AND enabled=1", [owner]
        ).fetchone()[0]
        if int(cnt or 0) >= 25:
            raise ValueError("同时启用的盯盘守望规则最多 25 条，请先清理旧规则")
        db.execute(
            """
            INSERT INTO user_watchman_rules(
                id, username, raw_text, rule_kind, target_code, target_name, threshold, keyword, enabled, created_at
            ) VALUES (?,?,?,?,?,?,?,?,1,?)
            """,
            [
                rid,
                owner,
                str(raw_text).strip()[:240],
                spec["rule_kind"],
                spec["target_code"],
                spec["target_name"],
                spec["threshold"],
                spec["keyword"],
                now_ts,
            ],
        )
        row = db.execute("SELECT * FROM user_watchman_rules WHERE id=?", [rid]).fetchone()
    return _serialize_watch_row(row)


def _serialize_watch_row(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "raw_text": row["raw_text"],
        "rule_kind": row["rule_kind"],
        "description": _describe_watch_rule(row),
        "target_code": row["target_code"],
        "target_name": row["target_name"],
        "threshold": float(row["threshold"] or 0.0),
        "keyword": row["keyword"],
        "enabled": bool(row["enabled"]),
        "created_at": int(row["created_at"]),
        "last_checked_at": row["last_checked_at"],
        "last_observed": row["last_observed"] or "",
        "triggered_at": row["triggered_at"],
        "trigger_summary": row["trigger_summary"] or "",
        "push_delivered": bool(row["push_delivered"]),
    }


def list_watchman_rules(owner: str) -> list[dict[str, Any]]:
    init_private_agent_db()
    with get_db() as db:
        rows = db.execute(
            "SELECT * FROM user_watchman_rules WHERE username=? ORDER BY enabled DESC, created_at DESC LIMIT 50",
            [owner],
        ).fetchall()
    return [_serialize_watch_row(r) for r in rows]


def _deliver_private_watch_alert(owner: str, rule_desc: str, summary: str) -> bool | None:
    """Return the owner's delivery outcome, or None when no push was attempted."""
    with get_db() as db:
        pos = get_position_state_in_tx(db, owner)
    pos_hint = (
        f"\n你的当前仓位底牌：{pos['position_pct']}%（{pos['tier_label']}）" if pos.get("configured") else ""
    )
    return web_push.deliver_user_watchman_alert(
        owner,
        title=f"Prism 私人盯盘触发 · {rule_desc[:36]}",
        subtitle="个人守望条件已达成",
        body=f"{summary}{pos_hint}",
        url="/prism?mode=intel",
    )


def evaluate_watchman_once(owner_filter: str | None = None) -> dict[str, int]:
    """0-token sweep across active watchman rules (owner-scoped when triggered by a user)."""
    init_private_agent_db()
    now_ts = int(time.time())
    with get_db() as db:
        if owner_filter:
            active_rows = db.execute(
                "SELECT * FROM user_watchman_rules WHERE username=? AND enabled=1 AND triggered_at IS NULL LIMIT 50",
                [owner_filter],
            ).fetchall()
        else:
            active_rows = db.execute(
                "SELECT * FROM user_watchman_rules WHERE enabled=1 AND triggered_at IS NULL LIMIT 200"
            ).fetchall()
    if not active_rows:
        return {"checked": 0, "triggered": 0}

    price_codes = list(
        {str(r["target_code"]) for r in active_rows if r["rule_kind"] != "keyword_hit" and r["target_code"]}
    )
    quotes = resolve_facade_attr("fetch_fast_quotes", fetch_fast_quotes)(price_codes) if price_codes else {}

    triggered_cnt = 0
    deliver_fn = resolve_facade_attr("_deliver_private_watch_alert", _deliver_private_watch_alert)
    for r in active_rows:
        kind = r["rule_kind"]
        owner = str(r["username"])
        rid = str(r["id"])
        hit = False
        observed = ""
        summary = ""

        if kind in {"price_above", "price_below", "change_pct_above", "change_pct_below"}:
            q = quotes.get(str(r["target_code"]))
            if not q:
                continue
            px = float(q["price"])
            chg = float(q["change_pct"])
            nm = str(q.get("name") or r["target_name"] or r["target_code"])
            observed = f"{nm} 现价 {px} ({chg:+.2f}%)"
            th = float(r["threshold"])
            if kind == "price_above" and px >= th:
                hit = True
                summary = f"{nm} 最新价 {px}（当日 {chg:+.2f}%）已突破/站上设定阈值 {th:g}。"
            elif kind == "price_below" and px <= th:
                hit = True
                summary = f"{nm} 最新价 {px}（当日 {chg:+.2f}%）已触及/跌破设定阈值 {th:g}。"
            elif kind == "change_pct_above" and chg >= abs(th):
                hit = True
                summary = f"{nm} 当日涨幅达 {chg:+.2f}%（现价 {px}），超过设定阈值 +{abs(th):g}%。"
            elif kind == "change_pct_below" and chg <= -abs(th):
                hit = True
                summary = f"{nm} 当日跌幅达 {chg:+.2f}%（现价 {px}），触及设定阈值 -{abs(th):g}%。"
        elif kind == "keyword_hit":
            kw = str(r["keyword"] or "").strip()
            created_since = int(r["created_at"])
            if kw:
                with get_db() as db:
                    rad = db.execute(
                        "SELECT title, tier FROM radar_events WHERE created_at>=? AND (title LIKE ? OR body LIKE ?) ORDER BY created_at DESC LIMIT 1",
                        [created_since, f"%{kw}%", f"%{kw}%"],
                    ).fetchone()
                    intel = db.execute(
                        "SELECT headline FROM circle_intel_items WHERE created_at>=? AND (visibility='circle' OR author=?) AND raw_text LIKE ? ORDER BY created_at DESC LIMIT 1",
                        [created_since, owner, f"%{kw}%"],
                    ).fetchone()
                if rad:
                    hit = True
                    observed = f"风向[{rad['tier']}] {rad['title'][:32]}"
                    summary = f"风向雷达新快讯命中「{kw}」：[{rad['tier']}] {rad['title']}"
                elif intel:
                    hit = True
                    observed = f"圈内情报：{intel['headline'][:32]}"
                    summary = f"圈内新增情报命中「{kw}」：{intel['headline']}"
                else:
                    observed = "持续监听中"

        with get_db() as db:
            if not hit:
                db.execute(
                    """
                    UPDATE user_watchman_rules SET last_checked_at=?, last_observed=?
                    WHERE id=? AND enabled=1 AND triggered_at IS NULL
                    """,
                    [now_ts, observed, rid],
                )
                continue
            claimed = db.execute(
                """
                UPDATE user_watchman_rules
                SET enabled=0, last_checked_at=?, last_observed=?, triggered_at=?, trigger_summary=?
                WHERE id=? AND enabled=1 AND triggered_at IS NULL
                """,
                [now_ts, observed, now_ts, summary, rid],
            ).rowcount
        if not claimed:
            continue
        triggered_cnt += 1
        if deliver_fn(owner, _describe_watch_rule(r), summary):
            with get_db() as db:
                db.execute("UPDATE user_watchman_rules SET push_delivered=1 WHERE id=?", [rid])
    return {"checked": len(active_rows), "triggered": triggered_cnt}


async def run_personal_watchman_loop(manager: Manager) -> None:
    """Cooperative 45-second 0-token personal sentinel loop."""
    cadence = 45
    init_private_agent_db()
    eval_fn = resolve_facade_attr("evaluate_watchman_once", evaluate_watchman_once)
    aio = resolve_facade_attr("asyncio", asyncio)
    await aio.sleep(8)
    while True:
        try:
            lease = manager.admit("auxiliary", persist_required=False)
        except LifecycleError:
            await aio.sleep(5)
            continue
        try:
            with lease:
                result = await manager.run_blocking("auxiliary", eval_fn)
        except aio.CancelledError:
            raise
        except Exception as exc:
            log.warning("personal_watchman_loop_err: %s", type(exc).__name__)
            background_monitor.record_loop_failure(
                "personal_watchman",
                cadence_seconds=cadence,
                error=type(exc).__name__,
                page="/api/private-agent/state",
            )
        else:
            background_monitor.record_loop_success("personal_watchman", cadence_seconds=cadence, meta=result)
        await aio.sleep(cadence)


# ── HTTP Endpoints: Private Personal Agent (`/api/private-agent/*`) ──


class WatchmanCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    raw_text: str = Field(min_length=3, max_length=240)


@private_router.get("/hub")
async def api_get_private_agent_hub(owner: Owner):
    """Return strictly owner-scoped position state, watchman rules, and personal push settings."""

    def _load():
        init_private_agent_db()
        with get_db() as db:
            pos = get_position_state_in_tx(db, owner)
        rules = list_watchman_rules(owner)
        return {
            "position_state": pos,
            "watchman_rules": rules,
            "web_push": web_push.get_user_web_push_status(owner),
        }

    return await run_in_threadpool(_load)


@private_router.put("/state")
async def api_save_position_state(body: PositionStateUpdate, owner: Owner, request: Request):
    verify_csrf(request)
    state = await run_in_threadpool(save_position_state, owner, body)
    return {"ok": True, "position_state": state}


@private_router.post("/watchman")
async def api_create_watchman(body: WatchmanCreateRequest, owner: Owner, request: Request):
    verify_csrf(request)
    try:
        rule = await run_in_threadpool(create_watchman_rule, owner, body.raw_text)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"ok": True, "rule": rule, "rules": await run_in_threadpool(list_watchman_rules, owner)}


@private_router.post("/watchman/check-now")
async def api_check_watchman_now(owner: Owner, request: Request):
    verify_csrf(request)
    summary = await run_in_threadpool(evaluate_watchman_once, owner)
    return {"ok": True, "summary": summary, "rules": await run_in_threadpool(list_watchman_rules, owner)}


@private_router.delete("/watchman/{rule_id}")
async def api_delete_watchman(rule_id: str, owner: Owner, request: Request):
    verify_csrf(request)
    init_private_agent_db()
    with get_db() as db:
        cur = db.execute("DELETE FROM user_watchman_rules WHERE id=? AND username=?", [rule_id, owner])
    if not cur.rowcount:
        raise HTTPException(404, "盯盘规则不存在")
    return {"ok": True}
