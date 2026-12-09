"""HTTP API routes for Prism Global Event Radar (user read/action plane + Ops-only admin control plane)."""

from __future__ import annotations

import time
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import event_radar
from .auth import require_admin, require_auth, verify_csrf
from .database import get_db

router = APIRouter(prefix="/api/radar", tags=["radar"])
admin_router = APIRouter(prefix="/api/admin/radar-ops", tags=["admin"])


class RadarAiConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: str | None = Field(default=None, max_length=2048)
    model: str = Field(default="gemini-2.5-flash", min_length=3, max_length=80)
    enabled: bool = True
    use_google_search: bool = True
    auto_enrich: bool = True
    auto_tier: Literal["T0_ONLY", "T0_WATCH", "T0_T1"] = "T0_WATCH"
    auto_briefing: bool = True
    daily_limit: int = Field(default=20, ge=1, le=200)
    monthly_credit_usd: float = Field(default=40.0, ge=0.0, le=5000.0)
    prior_spend_usd: float = Field(default=0.0, ge=0.0, le=5000.0)
    monthly_cap_usd: float = Field(default=38.0, ge=0.0, le=5000.0)


# ── User Plane: Pure Read / Refresh / Consume Platform Intelligence (Zero Credentials/Config) ──


@router.get("/feed")
async def get_radar_feed(request: Request, limit: int = 50, tier: str = "all"):
    user = require_auth(request)
    if tier not in {"all", "T0", "T1", "T2"}:
        raise HTTPException(422, "信号等级过滤无效")
    return await run_in_threadpool(event_radar.list_radar_feed, user, limit=limit, tier=tier)


@router.post("/refresh")
async def refresh_radar_now(request: Request):
    user = require_auth(request)
    verify_csrf(request)
    now = time.monotonic()
    if now - event_radar._last_manual_refresh_at >= 6.0:
        event_radar._last_manual_refresh_at = now
        await run_in_threadpool(event_radar.poll_once)
    return await run_in_threadpool(event_radar.list_radar_feed, user, limit=50, tier="all")


@router.post("/events/{event_id}/enrich")
async def enrich_single_event(event_id: str, request: Request):
    require_auth(request)
    verify_csrf(request)
    if len(event_id) > 64:
        raise HTTPException(422, "事件 ID 无效")
    try:
        enrichment = await run_in_threadpool(
            event_radar.enrich_event_with_gemini,
            event_id,
            username=event_radar.SYSTEM_OWNER,
            ignore_enabled_flag=False,
        )
    except ValueError as exc:
        code = str(exc)
        if code == "event_not_found":
            raise HTTPException(404, "未找到该风向快讯") from None
        if code in {"gemini_key_missing", "gemini_disabled"}:
            raise HTTPException(503, "平台尚未在 Ops 运维中心启用全球溯源引擎") from None
        if code == "gemini_daily_limit_reached":
            raise HTTPException(429, "今日平台全球溯源配额已达熔断上限") from None
        raise HTTPException(502, f"全球检索推演未完成（{code}）") from None
    return {"ok": True, "enrichment": enrichment}


@router.post("/briefing/generate")
async def generate_briefing_now(request: Request):
    require_auth(request)
    verify_csrf(request)
    brief = await run_in_threadpool(
        event_radar.generate_global_briefing,
        username=event_radar.SYSTEM_OWNER,
        slot="manual",
        force=True,
    )
    return {"ok": True, "briefing": brief}


# ── Ops Control Plane Only (`/api/admin/radar-ops/*` via Loopback Ops Gateway) ──


@admin_router.get("")
async def ops_get_radar_summary(request: Request):
    require_admin(request)
    return await run_in_threadpool(event_radar.get_radar_ops_summary)


@admin_router.put("/ai")
async def ops_save_ai_config(body: RadarAiConfigRequest, request: Request):
    require_admin(request)
    verify_csrf(request)
    try:
        return event_radar.save_user_ai_config(
            event_radar.SYSTEM_OWNER,
            api_key=body.api_key,
            model=body.model,
            enabled=body.enabled,
            use_google_search=body.use_google_search,
            auto_enrich=body.auto_enrich,
            auto_tier=body.auto_tier,
            auto_briefing=body.auto_briefing,
            daily_limit=body.daily_limit,
            monthly_credit_usd=body.monthly_credit_usd,
            prior_spend_usd=body.prior_spend_usd,
            monthly_cap_usd=body.monthly_cap_usd,
        )
    except ValueError as exc:
        code = str(exc)
        if code == "masked_gemini_api_key":
            raise HTTPException(
                422,
                "检测到粘贴内容含省略号（...）或掩码，这是 AI Studio 列表的缩略显示；请点击密钥行右侧的「Copy API key」复制图标后再粘贴（可点输入框右侧图标核对明文）",
            ) from None
        if code == "invalid_gemini_api_key":
            raise HTTPException(
                422,
                "Gemini API Key 格式无效（要求至少 16 位可见 ASCII 字符且不含空格，可点输入框右侧图标核对粘贴内容）",
            ) from None
        raise HTTPException(422, "Gemini 引擎配置参数无效") from None


@admin_router.post("/ai/discover-models")
async def ops_discover_gemini_models(request: Request):
    require_admin(request)
    verify_csrf(request)
    try:
        models = await run_in_threadpool(event_radar.discover_gemini_models, event_radar.SYSTEM_OWNER)
    except ValueError as exc:
        code = str(exc)
        if code == "gemini_key_missing":
            raise HTTPException(422, "请先保存 Gemini API Key，再拉取 Google 最新模型列表") from None
        raise HTTPException(502, f"拉取 Google 模型列表失败（{code}）") from None
    return {"ok": True, "models": models, "ai": event_radar.get_user_ai_config(event_radar.SYSTEM_OWNER)}


class RadarAiTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str | None = Field(default=None, max_length=80)
    api_key: str | None = Field(default=None, max_length=2048)
    use_google_search: bool | None = None


@admin_router.post("/ai/test")
async def ops_test_gemini_connection(request: Request, body: RadarAiTestRequest | None = None):
    require_admin(request)
    verify_csrf(request)
    owner = event_radar.SYSTEM_OWNER
    event_radar.init_event_radar_db()
    with get_db() as db:
        row = db.execute("SELECT * FROM user_radar_ai_config WHERE username=?", [owner]).fetchone()
    test_key = ""
    if body and body.api_key and body.api_key.strip():
        try:
            test_key = event_radar.normalize_gemini_api_key(body.api_key)
        except ValueError as exc:
            raise HTTPException(422, f"API Key 格式无效（{exc}）") from None
    elif row and row["api_key"]:
        test_key = str(row["api_key"])
    if not test_key:
        raise HTTPException(422, "请先保存或填入 Google AI Studio / Cloud API Key")

    test_model = (
        body.model.strip()
        if (body and body.model and body.model.strip())
        else (str(row["model"]) if row and row["model"] else "gemini-2.5-flash")
    )
    daily_lim = int(row["daily_limit"] or 20) if row else 20
    if not event_radar._reserve_daily_gemini_call(owner, daily_lim):
        raise HTTPException(429, "已达今日自动推演熔断上限，可在上方调高每日上限后再试")

    use_gs = (
        body.use_google_search
        if (body and body.use_google_search is not None)
        else (bool(row["use_google_search"]) if row else True)
    )
    ok, text_out, sources = await run_in_threadpool(
        event_radar.call_gemini_grounded,
        api_key=test_key,
        model=test_model,
        prompt="请用一句话简述今天全球金融市场最受关注的一条宏观或科技动态（35字内简体中文）。",
        use_google_search=use_gs,
        timeout=12.0,
        call_kind="test",
    )
    if not ok:
        # Refund daily circuit-breaker slot on HTTP config/model/timeout failure so testing models doesn't lock out
        with get_db() as db:
            db.execute(
                "UPDATE radar_ai_daily_usage SET calls_used = MAX(0, calls_used - 1) WHERE day=? AND username=?",
                [event_radar._today_shanghai(), owner],
            )
    event_radar._record_ai_status(
        owner, text_out[:80] if not ok else f"test_ok ({test_model}, sources={len(sources)})"
    )
    if not ok:
        if text_out.startswith("gemini_timeout:"):
            raise HTTPException(
                504,
                f"请求 Google Gemini ({test_model}) 超过 12 秒未响应（{text_out}）：可能是当前服务器直连 Google 接口受阻，或 Search 联网检索繁忙；可先取消勾选「Google Search 实时联网」重测，或点「↻ 拉取 Google 最新模型」核对可用模型。",
            )
        if "model_not_found" in text_out:
            raise HTTPException(
                502,
                f"当前密钥下未找到模型 {test_model}（{text_out}）。请先点击「↻ 拉取 Google 最新模型」同步您密钥真实支持的模型列表后再选。",
            )
        raise HTTPException(
            502,
            f"模型 {test_model} 连通未通过（{text_out}）。建议点击「↻ 拉取 Google 最新模型」选择该 Key 支持的 Flash 模型重试。",
        )
    return {
        "ok": True,
        "model": test_model,
        "grounded": bool(sources),
        "sample": text_out[:180],
        "sources": sources,
        "ai": event_radar.get_user_ai_config(owner),
    }
