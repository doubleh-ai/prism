"""Versioned purpose routes to existing direct HTTP providers; never return keys.

Reservations are durable before network I/O. Failed and unknown calls consume
their reservation; configuration changes do not reset the daily usage ledger.
Only routes consumed by this application are configurable. Historical unused
settings and reservations stay intact; private operations own their own routes.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, model_validator

from . import config
from .agent.provider import configuration_status
from .auth import require_admin, verify_csrf
from .background_monitor import record_streak_failure, record_streak_success
from .database import get_db
from .request_validation import ClosedModel, read_model_body

router = APIRouter(prefix="/api/admin/model-routes", tags=["admin"])
Purpose = Literal["research"]
PURPOSES = {"research": "投资研究"}


class RouteUpdate(ClosedModel):
    expected_version: int = Field(ge=0)
    model_id: str = Field(min_length=1, max_length=100)
    enabled: bool = True
    output_tokens_max: int = Field(default=8192, ge=128, le=16384)
    model_calls_max: int = Field(default=12, ge=1, le=20)
    wall_seconds_max: int = Field(default=480, ge=5, le=600)
    daily_calls_max: int = Field(default=200, ge=1, le=5000)

    @model_validator(mode="before")
    @classmethod
    def read_old_research_setting(cls, value):
        # Old deployment policies and cached admin pages included this disabled field.
        if isinstance(value, dict) and value.get("allow_private_work") is False:
            return {key: item for key, item in value.items() if key != "allow_private_work"}
        return value


_deployment_routes: dict[str, dict] | None = None


def validate_defaults(value):
    """Validate startup policy without opening or modifying any database.

    An explicit deployment policy closes unlisted purposes. Stored admin
    settings remain authoritative; reservations always use the durable ledger.
    """
    fields = set(RouteUpdate.model_fields) - {"expected_version"}
    # Existing deployment policies can still contain a retired Work setting.
    if type(value) is not dict or set(value) - (PURPOSES.keys() | {"work_planning"}):
        raise ValueError("model_route_defaults_invalid")
    result = {}
    for purpose, item in value.items():
        if purpose not in PURPOSES:
            continue
        if type(item) is not dict or fields != item.keys() - {"allow_private_work"}:
            raise ValueError("model_route_defaults_invalid")
        try:
            route = RouteUpdate.model_validate({"expected_version": 0, **item})
        except ValueError:
            raise ValueError("model_route_defaults_invalid") from None
        if route.model_id not in config.MODELS:
            raise ValueError("model_route_defaults_invalid")
        result[purpose] = route.model_dump(exclude={"expected_version"})
    return result


def defaults_installed():
    return _deployment_routes is not None


def install_defaults(value):
    """Attach one reviewed startup policy; never write an admin setting."""
    global _deployment_routes
    if defaults_installed():
        raise ValueError("model_route_defaults_already_installed")
    _deployment_routes = validate_defaults(value)


def init_model_routes_db():
    with get_db() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS model_routes (
            purpose TEXT PRIMARY KEY, version INTEGER NOT NULL, payload TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS model_request_reservations (
            request_id TEXT PRIMARY KEY, purpose TEXT NOT NULL, actor TEXT NOT NULL,
            route_version INTEGER NOT NULL, model_id TEXT NOT NULL, day TEXT NOT NULL,
            status TEXT NOT NULL, input_tokens INTEGER, output_tokens INTEGER,
            created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS model_purpose_usage ON model_request_reservations(purpose,day);
        CREATE INDEX IF NOT EXISTS model_actor_usage ON model_request_reservations(actor,day);
        CREATE TABLE IF NOT EXISTS model_request_budgets (
            request_id TEXT PRIMARY KEY REFERENCES model_request_reservations(request_id) ON DELETE CASCADE,
            input_bytes INTEGER, output_limit INTEGER, input_rate REAL, output_rate REAL,
            in_flight INTEGER NOT NULL CHECK (in_flight IN (0,1)),
            CHECK ((input_bytes IS NULL) = (output_limit IS NULL)),
            CHECK ((input_rate IS NULL) = (output_rate IS NULL))
        );
        """)


def _route(db, purpose):
    row = db.execute("SELECT payload FROM model_routes WHERE purpose=?", [purpose]).fetchone()
    if row:
        stored = json.loads(row[0])
        stored.pop("allow_private_work", None)
        return stored
    if _deployment_routes is not None:
        return {
            "purpose": purpose,
            "version": 0,
            "configured": True,
            "enabled": False,
            **_deployment_routes.get(purpose, {}),
        }
    return {"purpose": purpose, "version": 0, "configured": False}


def inspect_routes_health(*, sync_diagnostics: bool = True) -> dict[str, Any]:
    """Inspect effective routes using local configuration only."""
    init_model_routes_db()
    routes = []
    broken_purposes = []
    with get_db() as db:
        for purpose in PURPOSES:
            route = _route(db, purpose)
            configured = bool(route.get("configured"))
            enabled = not configured or bool(route["enabled"])
            model_id = route.get("model_id") or config.DEFAULT_MODEL
            # Stored IDs normally come from the registered choices. Keep a removed
            # slot identifiable while suppressing malformed persisted values.
            safe_id = isinstance(model_id, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", model_id)
            model_ready = bool(
                configuration_status(config.MODELS.get(model_id) if safe_id else None)["configured"]
            )
            status = "disabled" if not enabled else "ok" if model_ready else "misconfigured"
            if status == "misconfigured":
                broken_purposes.append(purpose)
            routes.append(
                {
                    "purpose": purpose,
                    "configured": configured,
                    "enabled": enabled,
                    "model_id": model_id if safe_id else "",
                    "model_ready": model_ready,
                    "status": status,
                }
            )
        if sync_diagnostics and not broken_purposes:
            record_streak_success("model_routes")
            db.execute(
                "UPDATE diagnostic_events SET resolved_at=? WHERE kind='server_model_route_invalid' "
                "AND resolved_at IS NULL",
                [int(time.time())],
            )
    if sync_diagnostics and broken_purposes:
        record_streak_failure(
            "model_routes",
            threshold=1,
            cooldown_seconds=1800,
            kind="server_model_route_invalid",
            severity="error",
            component="model_routes",
            page="/api/admin/model-routes",
            message=f"Model routes point to unready models: {', '.join(broken_purposes)}",
            context={"route": "/api/admin/model-routes"},
        )
    return {
        "status": "degraded" if broken_purposes else "ok",
        "broken_purposes": broken_purposes,
        "routes": routes,
    }


def _choices():
    return [
        {
            "id": key,
            "name": value.get("name", key),
            **{
                k: v
                for k, v in configuration_status(value).items()
                if k in {"configured", "protocol", "endpoint_host"}
            },
        }
        for key, value in config.MODELS.items()
    ]


def _require_purpose(purpose):
    if not isinstance(purpose, str) or purpose not in PURPOSES:
        raise HTTPException(422, "模型用途无效")


def _read_user_quota_in_tx(db, actor: str) -> dict:
    try:
        row = db.execute(
            "SELECT unlimited_quota, daily_calls_limit, monthly_budget_usd FROM user_model_settings WHERE username=?",
            [actor],
        ).fetchone()
    except sqlite3.Error as exc:
        raise HTTPException(503, "暂时无法核对模型额度。") from exc
    if not row:
        return {"unlimited_quota": False, "daily_calls_limit": None, "monthly_budget_usd": None}
    return {
        "unlimited_quota": bool(row[0]),
        "daily_calls_limit": int(row[1]) if row[1] is not None else None,
        "monthly_budget_usd": float(row[2]) if row[2] is not None else None,
    }


def request_input_bytes(messages, system, tools):
    """Size the actual JSON input in memory. No text or model credentials enter the ledger."""
    payload = {"messages": messages, "system": system, "tools": tools}
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode())


def _check_monthly_budget(db, actor, now_sh, rates, budget, input_bytes, output_limit):
    from .billing_ops import _account_usage_in_tx, _monthly_hold, _reserve_micros

    usage = _account_usage_in_tx(db, actor, now_sh, include_prior=False)
    hold = _monthly_hold(usage, budget)
    if hold["monthly_hold_reason"] == "rate_unavailable" or rates is None:
        raise HTTPException(503, "模型费率待核，暂时无法核对月预算。")
    spent = round((usage["month"]["cost_usd"] or 0) * 1_000_000)
    remaining = round(budget * 1_000_000) - spent - round(hold["monthly_held_usd"] * 1_000_000)
    if spent >= round(budget * 1_000_000):
        raise HTTPException(429, f"您本月模型开销已达预算上限（${budget:g}），请联系管理员调整")
    if input_bytes is None:
        # Legacy unsized callers cannot share a balance with another active hold.
        if hold["monthly_held_calls"]:
            raise HTTPException(429, "本月还有未核清的模型用量，剩余预算已预留。")
    elif _reserve_micros(rates, input_bytes, output_limit) > remaining:
        raise HTTPException(429, "扣除待核用量后，月预算不足以覆盖本次模型请求。")


def resolve(purpose, *, explicit_model=None):
    _require_purpose(purpose)
    init_model_routes_db()
    with get_db() as db:
        route = _route(db, purpose)
    if route.get("configured") and not route["enabled"]:
        raise HTTPException(503, "该用途的模型调用已停用")
    model_id = explicit_model or route.get("model_id") or config.DEFAULT_MODEL
    model = config.MODELS.get(model_id)
    if not configuration_status(model)["configured"]:
        raise HTTPException(503, "该用途尚未配置可用模型")
    return model_id, {**model, "_model_purpose": purpose}, route


def route_daily_limit(route):
    return route.get("daily_calls_max", 1000)


def reserve(
    purpose,
    actor,
    request_id,
    model_id,
    *,
    expected_route_version,
    minimum_available=1,
    input_bytes=None,
    output_limit=None,
):
    _require_purpose(purpose)
    if type(minimum_available) is not int or minimum_available not in {1, 2}:
        raise HTTPException(422, "模型预留范围无效")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", request_id):
        raise HTTPException(422, "模型请求编号无效")
    if (input_bytes, output_limit) != (None, None) and any(
        type(n) is not int or not 0 < n < 2**31 for n in (input_bytes, output_limit)
    ):
        raise HTTPException(422, "模型预留用量无效")
    from .billing_ops import _budget_rate_card, init_billing_ops_db

    init_model_routes_db()
    init_billing_ops_db()
    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            now_sh = datetime.now(ZoneInfo("Asia/Shanghai"))
            day = now_sh.date().isoformat()
            route = _route(db, purpose)
            if route["version"] != expected_route_version or (
                route.get("configured") and not route["enabled"]
            ):
                raise HTTPException(409, "模型路由已更新，请重新核对")
            old = db.execute(
                "SELECT 1 FROM model_request_reservations WHERE request_id=?", [request_id]
            ).fetchone()
            if old:
                raise HTTPException(409, "该模型请求已经预留，不会自动再次发送")
            count = db.execute(
                "SELECT COUNT(*) FROM model_request_reservations WHERE purpose=? AND day=?", [purpose, day]
            ).fetchone()[0]
            rates = _budget_rate_card(model_id)
            user_quota = _read_user_quota_in_tx(db, actor)
            if not user_quota["unlimited_quota"]:
                if count + minimum_available > route_daily_limit(route):
                    raise HTTPException(429, "该用途已达到每日模型请求上限")
                u_daily = user_quota["daily_calls_limit"]
                if u_daily is not None:
                    u_count = db.execute(
                        "SELECT COUNT(*) FROM model_request_reservations WHERE actor=? AND day=?",
                        [actor, day],
                    ).fetchone()[0]
                    if u_count + minimum_available > u_daily:
                        raise HTTPException(
                            429, f"您今日模型调用已达专属上限（{u_daily} 次），请联系管理员调整"
                        )
                u_budget = user_quota["monthly_budget_usd"]
                if u_budget is not None:
                    _check_monthly_budget(db, actor, now_sh, rates, u_budget, input_bytes, output_limit)
            db.execute(
                "INSERT INTO model_request_reservations VALUES(?,?,?,?,?,?,'unknown',NULL,NULL,?)",
                [request_id, purpose, actor, expected_route_version, model_id, day, int(time.time())],
            )
            # Keep historical request rows and their ten-column format intact.
            # Freeze the quote for sized calls even before a monthly cap is assigned.
            rates = rates if input_bytes is not None and rates else {}
            db.execute(
                "INSERT INTO model_request_budgets VALUES (?,?,?,?,?,1)",
                (
                    request_id,
                    input_bytes,
                    output_limit,
                    rates.get("input_usd_per_1m"),
                    rates.get("output_usd_per_1m"),
                ),
            )
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise


def finish(request_id, *, input_tokens=None, output_tokens=None, complete=False):
    # Missing values stay NULL. They are never fabricated from estimates.
    if any(v is not None and (type(v) is not int or v < 0) for v in (input_tokens, output_tokens)):
        raise ValueError("invalid model usage")
    if type(complete) is not bool:
        raise ValueError("invalid model completion flag")
    final = complete and input_tokens is not None and output_tokens is not None
    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            # Only a complete receipt can replace partial observations and release
            # the hold. Older rows marked complete with a missing count still qualify.
            db.execute(
                """
                UPDATE model_request_reservations
                SET status = CASE WHEN :final THEN 'complete' ELSE 'unknown' END,
                    input_tokens = CASE WHEN :final OR input_tokens IS NULL OR :inp > input_tokens
                                        THEN :inp ELSE input_tokens END,
                    output_tokens = CASE WHEN :final OR output_tokens IS NULL OR :out > output_tokens
                                         THEN :out ELSE output_tokens END
                WHERE request_id = :request AND
                      (status='unknown' OR input_tokens IS NULL OR output_tokens IS NULL)
                """,
                {"final": final, "inp": input_tokens, "out": output_tokens, "request": request_id},
            )
            db.execute("UPDATE model_request_budgets SET in_flight = 0 WHERE request_id=?", [request_id])
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise


def snapshot():
    init_model_routes_db()
    day = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    with get_db() as db:
        routes = []
        for purpose, label in PURPOSES.items():
            route = _route(db, purpose)
            usage = db.execute(
                "SELECT COUNT(*) AS calls,SUM(status!='complete' OR input_tokens IS NULL OR output_tokens IS NULL) AS unknown_calls,"
                "SUM(input_tokens) AS input_tokens,SUM(output_tokens) AS output_tokens "
                "FROM model_request_reservations WHERE purpose=? AND day=?",
                [purpose, day],
            ).fetchone()
            routes.append({**route, "label": label, "usage": dict(usage)})
        return {
            "routes": routes,
            "models": _choices(),
            "usage_day": day,
            "notice": "请求配额按真实预留计数；未知用量保留。套餐覆盖和金额未验证时不展示精确费用。",
        }


@router.get("")
async def list_routes(request: Request):
    require_admin(request)
    return snapshot()


@router.put("/{purpose}")
async def save_route(purpose: Purpose, request: Request):
    admin = require_admin(request)
    verify_csrf(request)
    _require_purpose(purpose)
    body = await read_model_body(request, RouteUpdate)
    if require_admin(request) != admin:
        raise HTTPException(401, "请重新登录")
    if body.model_id not in config.MODELS:
        raise HTTPException(422, "只能选择已登记的模型，凭证由私有配置管理")
    init_model_routes_db()
    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            current = _route(db, purpose)
            if current["version"] != body.expected_version:
                raise HTTPException(409, "模型设置已在其他页面更新，请重新读取")
            value = {
                **body.model_dump(exclude={"expected_version"}),
                "purpose": purpose,
                "configured": True,
                "version": current["version"] + 1,
                "updated_at": int(time.time()),
            }
            db.execute(
                "INSERT INTO model_routes VALUES(?,?,?) ON CONFLICT(purpose) DO UPDATE SET "
                "version=excluded.version,payload=excluded.payload",
                [purpose, value["version"], json.dumps(value)],
            )
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    return {"route": value}
