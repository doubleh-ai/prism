"""Prism — FastAPI 主入口"""

import asyncio
import json
import os
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from lru import LRU
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import StreamingResponse

from . import feedback_monitor, feedback_progress, feedback_review, web_push
from .activity import ActivityMiddleware
from .agent.api import cancel as native_chat_cancel
from .agent.api import chat_stream as native_chat_stream
from .agent.api import router as native_agent_router
from .agent.runtime import init_runtime_db
from .analysis_engine import _sse as _analysis_sse
from .analysis_engine import get_analysis_record, require_analysis_execution
from .analysis_graph import router as graph_router
from .auth import (
    hash_password,
    is_admin_user,
    ops_gateway_identity,
    require_admin,
    require_auth,
    verify_csrf,
)
from .auth import login as auth_login
from .auth import logout as auth_logout
from .background_monitor import background_loops_health
from .billing_ops import (
    USER_FEATURE_DEFS,
    AdminBatchUserQuotaUpdateRequest,
    AdminUserQuotaUpdateRequest,
    _resolve_user_features,
    all_users_quota_and_spend_map,
    get_user_features,
    has_user_feature,
    resolve_user_team_entitlement,
    save_admin_batch_user_quota,
    save_admin_user_quota,
    sync_ops_provider_credentials,
)
from .billing_ops import router as billing_ops_router
from .billing_ops import user_router as user_model_router
from .capabilities import router as capabilities_router
from .config import (
    CORS_ALLOW_CREDENTIALS,
    CORS_ORIGINS,
    LOG_FILE,
    RATE_EXPLAIN_PER_MIN,
    STATIC_DIR,
    TEMPLATE_DIR,
)
from .conversations import (
    batch_delete_convs,
    create_conv,
    delete_conv,
    get_conv,
    list_convs,
    list_trash,
    permanent_delete_conv,
    restore_conv,
    update_skill,
)
from .database import (
    admin_activity_events,
    admin_activity_insights,
    admin_activity_overview,
    admin_activity_users,
    admin_usage_stats,
    check_rate_limit,
    create_user,
    delete_user_account,
    get_db,
    init_db,
    is_username_retired,
    list_users,
    record_activity,
    set_user_disabled,
    set_user_password,
    user_exists,
)
from .diagnostics import router as diagnostics_router
from .dragon_tiger import init_dragon_tiger_db
from .dragon_tiger import router as dragon_tiger_router
from .event_radar import init_event_radar_db, run_radar_collector_loop
from .event_radar_router import admin_router as event_radar_admin_router
from .event_radar_router import router as event_radar_router
from .feedback import init_feedback_db, is_worker_update_path
from .feedback import router as feedback_router
from .futures import router as futures_router
from .futures_generic_research import presets as futures_journal_presets
from .futures_journal import REPLAY_WINDOWS
from .futures_journal import router as futures_journal_router
from .futures_panel import router as futures_panel_router
from .futures_workspace import normalize_symbol as futures_symbol
from .futures_workspace import refresh_overview_periodically
from .futures_workspace import router as futures_workspace_router
from .futures_workspace import universe as futures_universe
from .health import admin_health_payload, readiness_payload
from .indicators.router import router as indicators_router
from .industry_router import router as industry_router
from .journal_hub import init_journal_hub_db
from .journal_hub import router as journal_hub_router
from .market.router import router as market_router
from .market.swr_cache import cancel_all_swr_refreshes
from .mcp_provider import get_mcp_ops_summary, run_mcp_sensor_warmer_loop
from .mcp_provider import router as mcp_router
from .middleware import configure_logging, install_error_handlers, install_request_id_middleware
from .model_routes import init_model_routes_db, inspect_routes_health
from .model_routes import router as model_routes_router
from .operations import router as operations_router
from .portfolio import init_portfolio_db
from .portfolio import router as portfolio_router
from .preferences import init_preferences_db
from .preferences import router as preferences_router
from .private_agent import (
    init_private_agent_db,
    intel_router,
    is_wechat_ingest_path,
    private_admin_router,
    private_router,
    run_personal_watchman_loop,
)
from .release import APP_VERSION, release_payload
from .report_files import REPORT_CSP, list_report_files, read_report_file
from .reports import list_saved_reports_for_conv
from .reports import router as reports_router
from .research import init_research_db, recover_interrupted_runs
from .research import router as research_router
from .research.knowledge import init_knowledge_db
from .research.knowledge import router as knowledge_router
from .watchlist import router as watchlist_router
from .work_adapters import WorkAdmissionMiddleware
from .work_lifecycle import KINDS, bind_manager
from .work_runtime import open_runtime

# ── Logging ──
LOG_PATH = Path(LOG_FILE)
LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
# Log level can be overridden via env, e.g. PRISM_LOG_LEVEL=DEBUG
log_level = os.environ.get("PRISM_LOG_LEVEL", "INFO")

log = configure_logging(str(LOG_PATH), level=log_level)

# ── Init ──
init_db()
init_research_db()
init_knowledge_db()
init_runtime_db()
init_feedback_db()
feedback_review.init_review_db()
feedback_progress.init_progress_db()
init_preferences_db()
init_portfolio_db()
init_journal_hub_db()
init_private_agent_db()
init_model_routes_db()
init_event_radar_db()
web_push.init_web_push_db()
init_dragon_tiger_db()
sync_ops_provider_credentials()
if os.environ.get("PRISM_SINGLE_WORKER") == "1":
    from .capabilities import recover_interrupted_calls

    recover_interrupted_calls()
    recover_interrupted_runs()


def ensure_configured_admin_user() -> None:
    """Create the configured admin user on first boot when credentials exist."""
    admin_user = os.environ.get("ADMIN_USER", "admin").strip()
    admin_pass = os.environ.get("ADMIN_PASS", "")
    if not admin_user or not admin_pass or user_exists(admin_user):
        return
    if is_username_retired(admin_user):
        log.warning("Configured admin account is retired; automatic recreation is disabled")
        return
    try:
        create_user(admin_user, hash_password(admin_pass))
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        log.warning("Configured admin creation was restricted; no existing account was replaced")
        return
    log.info("Configured admin user created: %s", admin_user)


ensure_configured_admin_user()


# ── FastAPI app ──
@asynccontextmanager
async def lifespan(application):
    from .agent.diagnostic_delivery import DiagnosticDelivery

    runtime = await open_runtime(producers=dict.fromkeys(KINDS, True))
    diagnostic_delivery = DiagnosticDelivery(runtime.manager)
    futures_overview = None
    radar_collector = None
    personal_watchman = None
    mcp_warmer = None
    try:
        bind_manager(application, runtime.manager)
        application.state.work_runtime = runtime
        application.state.native_diagnostic_delivery = diagnostic_delivery
        if runtime.controlled and os.environ.get("PRISM_SINGLE_WORKER") == "1":
            from .agent.store import recover_interrupted_runs as recover_native_runs

            # The private control listener has been exclusively acquired before
            # classifying old runs; ordinary reads never replay/recover execution.
            recover_native_runs(exclusive_startup=True)
        diagnostic_delivery.start()
        futures_overview = asyncio.create_task(refresh_overview_periodically(runtime.manager))
        radar_collector = asyncio.create_task(run_radar_collector_loop(runtime.manager))
        personal_watchman = asyncio.create_task(run_personal_watchman_loop(runtime.manager))
        mcp_warmer = asyncio.create_task(run_mcp_sensor_warmer_loop(runtime.manager))
        yield
    finally:
        # Stop idle producers before the first shutdown await.
        if diagnostic_delivery.task is not None:
            diagnostic_delivery.task.cancel()
        if mcp_warmer is not None:
            mcp_warmer.cancel()
        if futures_overview is not None:
            futures_overview.cancel()
            await asyncio.gather(futures_overview, return_exceptions=True)
        if radar_collector is not None:
            radar_collector.cancel()
            await asyncio.gather(radar_collector, return_exceptions=True)
        if personal_watchman is not None:
            personal_watchman.cancel()
            await asyncio.gather(personal_watchman, return_exceptions=True)
        if mcp_warmer is not None:
            await asyncio.gather(mcp_warmer, return_exceptions=True)
        await cancel_all_swr_refreshes(runtime.manager)
        await diagnostic_delivery.close()
        await runtime.aclose()


app = FastAPI(title="Prism", lifespan=lifespan)

# Install request-ID + global error handlers early so all routes benefit
install_request_id_middleware(app)
install_error_handlers(app)

# ── CORS (only when explicitly configured) ──
if CORS_ORIGINS:
    from fastapi.middleware.cors import CORSMiddleware

    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_credentials=CORS_ALLOW_CREDENTIALS,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-Requested-With", "X-Request-ID"],
        max_age=600,
    )

# ── Security headers middleware ──
# Defense-in-depth headers. The frontend's inline viewer iframe needs
# 'unsafe-inline' for its own assets; for non-HTML responses we still send
# the header — the browser only enforces CSP that matches the document type.
_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "  # app.js + inline onclick handlers
    "style-src 'self' 'unsafe-inline'; "  # inline <style> + dynamic styles
    "img-src 'self' data: https:; "  # data: URIs for SVG icons
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "manifest-src 'self'; "
    "worker-src 'self'; "
    "frame-src 'self'; "  # report viewer iframe
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "object-src 'none';"
)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach defensive HTTP headers to every response."""

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path.startswith("/api/reports/") and path.endswith((".html", ".htm")):
            # A response-level sandbox protects new windows and direct access too.
            response.headers["Content-Security-Policy"] = REPORT_CSP
            response.headers["Cache-Control"] = "no-store"
        else:
            response.headers.setdefault("Content-Security-Policy", _CSP)
            response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
        # HSTS — only meaningful when served over HTTPS. Harmless on HTTP.
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return response


class StaticCacheControlMiddleware(BaseHTTPMiddleware):
    """Attach Cache-Control: immutable to /static/* responses.

    Static assets are versioned via ``?v=N`` query strings, so the URL
    is the cache key. max-age=31536000 + immutable lets the browser
    skip revalidation for a year. Dynamic routes (/api/*) are unaffected
    so auth-gated responses don't get immortal-cached.
    """

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        if request.url.path == "/static/sw.js":
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Service-Worker-Allowed"] = "/"
        elif request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


class CSRFMiddleware(BaseHTTPMiddleware):
    """Enforce CSRF defense for all state-changing requests.

    Defense layers (any one is sufficient):
    1. ``X-Requested-With: XMLHttpRequest`` — browsers won't add custom
       headers to cross-site form submissions.
    2. ``ALLOWED_ORIGINS`` env-var — strict Origin pinning (optional).
    3. ``SameSite=strict`` cookie attribute — browser won't send the
       session cookie on cross-site requests.
    """

    # Login creates a session. MCP POSTs perform bearer-authenticated reads.
    _EXEMPT_PATHS = frozenset({"/api/login", "/api/internal/mcp/call", "/api/internal/mcp/rpc"})

    async def dispatch(self, request: Request, call_next):
        if (
            request.method.upper() in ("POST", "PUT", "DELETE", "PATCH")
            and request.url.path not in self._EXEMPT_PATHS
            and not (
                request.method.upper() == "POST"
                and (is_worker_update_path(request.url.path) or is_wechat_ingest_path(request.url.path))
            )
        ):
            try:
                verify_csrf(request)
            except HTTPException as e:
                from fastapi.responses import JSONResponse

                return JSONResponse({"detail": e.detail}, status_code=e.status_code)
        return await call_next(request)


app.add_middleware(GZipMiddleware, minimum_size=512)
app.add_middleware(StaticCacheControlMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(CSRFMiddleware)
app.add_middleware(ActivityMiddleware)
# Observe the entire inner response and Activity's final database writes.
app.add_middleware(WorkAdmissionMiddleware)

# Static files (proper caching via StaticFiles)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ── Template helpers ──
def render_template(name: str) -> str:
    """Read and return a template file."""
    path = TEMPLATE_DIR / name
    if path.exists():
        markup = path.read_text(encoding="utf-8").replace("__APP_VERSION__", APP_VERSION)
        for marker, fragment in (
            ("__AGENT_SETTINGS__", "partials/agent-settings.html"),
            ("__RESEARCH_KNOWLEDGE__", "partials/research-knowledge.html"),
            ("__RESEARCH_PREFERENCES__", "partials/research-preferences.html"),
        ):
            if marker in markup:
                markup = markup.replace(marker, (TEMPLATE_DIR / fragment).read_text(encoding="utf-8"))
        return markup
    return ""


# ── Pages ──
def _legacy_futures_redirect(request: Request):
    raw = request.query_params.get("symbol") or request.query_params.get("futures") or ""
    symbol = futures_symbol(raw)
    location = "/futures?" + urlencode({"symbol": symbol}) if symbol else "/futures"
    return RedirectResponse(location, headers={"Cache-Control": "no-store"})


def _has_legacy_futures_link(request: Request) -> bool:
    params = request.query_params
    return params.get("mode") == "futures" or ("futures" in params and "mode" not in params)


@app.get("/manifest.webmanifest")
async def pwa_manifest():
    return FileResponse(
        STATIC_DIR / "manifest.webmanifest",
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/login", response_class=HTMLResponse)
async def login_page():
    return HTMLResponse(render_template("login.html"), headers={"Cache-Control": "no-store"})


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    u = require_auth(request, optional=True)
    if not u:
        return RedirectResponse("/login")
    if _has_legacy_futures_link(request):
        return _legacy_futures_redirect(request)
    query = [
        (key, value)
        for key, value in request.query_params.multi_items()
        if key in {"conv", "mode", "run_id", "futures", "ticker", "copilot", "tab", "radar"}
    ]
    location = "/prism?" + urlencode(query) if query else "/prism"
    return RedirectResponse(location, headers={"Cache-Control": "no-store"})


@app.get("/prism", response_class=HTMLResponse)
async def prism_page(request: Request):
    u = require_auth(request, optional=True)
    if not u:
        return RedirectResponse("/login")
    if _has_legacy_futures_link(request):
        return _legacy_futures_redirect(request)
    req_mode = request.query_params.get("mode")
    if req_mode in {"admin", "analysis", "industry", "chat"}:
        target_mode = "reports" if req_mode == "analysis" else "market"
        return RedirectResponse(f"/prism?mode={target_mode}", headers={"Cache-Control": "no-store"})
    if req_mode == "screener" and not has_user_feature(u, "quant_screener"):
        return RedirectResponse("/prism?mode=market", headers={"Cache-Control": "no-store"})
    if req_mode == "indicators" and not has_user_feature(u, "indicator_lab"):
        return RedirectResponse("/prism?mode=market", headers={"Cache-Control": "no-store"})
    return HTMLResponse(render_template("app.html"), headers={"Cache-Control": "no-store"})


@app.get("/preferences", response_class=HTMLResponse)
async def preferences_page(request: Request):
    if not require_auth(request, optional=True):
        return RedirectResponse("/login")
    return RedirectResponse("/prism?copilot=persona", headers={"Cache-Control": "no-store"})


@app.get("/knowledge", response_class=HTMLResponse)
async def knowledge_page(request: Request):
    if not require_auth(request, optional=True):
        return RedirectResponse("/login")
    return RedirectResponse("/prism?mode=reports&tab=journal", headers={"Cache-Control": "no-store"})


@app.get("/futures", response_class=HTMLResponse)
async def futures_page(request: Request):
    owner = require_auth(request, optional=True)
    if not owner:
        return RedirectResponse("/login")
    page = render_template("futures.html")
    raw_symbol = (request.query_params.get("symbol") or "").strip()
    symbol = futures_symbol(raw_symbol)
    journal = ""
    bootstrap = ""
    raw_global = (request.query_params.get("global") or "").strip()
    if symbol:
        replay_option = ""
        if symbol in REPLAY_WINDOWS:
            start, _ = REPLAY_WINDOWS[symbol]
            replay_day = start.date().isoformat()
            replay_option = f'<option value="{replay_day}">历史回放 · {replay_day}</option>'
        journal = (
            render_template("partials/futures-journal.html")
            .replace("__JOURNAL_SYMBOL__", symbol)
            .replace(
                "__JOURNAL_PRESETS__",
                escape(
                    json.dumps(
                        futures_journal_presets(symbol) if symbol not in REPLAY_WINDOWS else [],
                        ensure_ascii=False,
                    ),
                    quote=True,
                ),
            )
            .replace("__JOURNAL_REPLAY_OPTION__", replay_option)
        )
    elif not raw_symbol and not raw_global:
        raw_json = (
            json.dumps(futures_universe(), ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            .replace("<", "\\u003c")
            .replace(">", "\\u003e")
            .replace("&", "\\u0026")
        )
        bootstrap = f'<script id="futures-bootstrap" type="application/json">{raw_json}</script>'
    page = (
        page.replace("__FUTURES_BOOTSTRAP__", bootstrap)
        .replace("__FUTURES_JOURNAL__", journal)
        .replace("__FUTURES_ACCOUNT__", escape(owner, quote=True))
    )
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


# ── Auth ──
@app.get("/health/ready")
async def api_readiness():
    payload = readiness_payload()
    return JSONResponse(
        payload,
        status_code=200 if payload["status"] == "ready" else 503,
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/login")
async def api_login(request: Request):
    return await auth_login(request)


@app.post("/api/logout")
async def api_logout(request: Request):
    return auth_logout(request)


@app.get("/api/me")
async def api_me(request: Request):
    u = require_auth(request, optional=True)
    if not u:
        raise HTTPException(401)
    return {
        "user": u,
        "is_admin": False,
        "features": get_user_features(u),
        "team_entitlement": resolve_user_team_entitlement(u),
    }


@app.get("/api/releases")
async def api_releases(request: Request):
    require_auth(request)
    return release_payload()


_UI_ACTIVITY_RULES = {
    "chat": {"open"},
    "copilot": {"open"},
    "market": {"open", "watchlist_add", "watchlist_remove", "screener_start"},
    "futures": {"open"},
    "preferences": {"open"},
    "journal": {"open"},
    "analysis": {"open"},
    "report": {"open"},
    "radar": {"open"},
    "intel": {"open"},
    "private_agent": {"open"},
    "industry": {"open"},
    "lhb": {"open"},
}


@app.post("/api/activity")
async def api_track_activity(request: Request):
    """Record allowlisted UI-only events without storing prompts or page contents."""
    username = require_auth(request)
    from .models import ActivityTrackRequest, validation_error_message

    try:
        payload = ActivityTrackRequest(**((await request.json()) or {}))
    except Exception as exc:
        raise HTTPException(422, validation_error_message(exc))
    allowed = _UI_ACTIVITY_RULES.get(payload.feature, set())
    if payload.action not in allowed:
        raise HTTPException(422, detail="activity event is not allowed")
    target_type = payload.target_type or ""
    target_id = payload.target_id or ""
    target_label = payload.target_label or ""
    if payload.action == "open":
        target_type = target_id = target_label = ""
    record_activity(
        username=username,
        feature=payload.feature,
        action=payload.action,
        target_type=target_type,
        target_id=target_id,
        target_label=target_label,
        meta={"source": "ui"},
        request=request,
    )
    return {"ok": True}


# ── Admin: account management & unified ops gateway ──
@app.get("/api/ops/me")
async def api_ops_me(request: Request):
    current = require_admin(request)
    gw = ops_gateway_identity(request)
    rel = release_payload()
    return {
        "user": current,
        "principal": gw["principal"] if gw else current,
        "auth_mode": gw["via"] if gw else "session",
        "is_admin": True,
        "version": rel["version"],
        "deployed_revision": rel["deployed_revision"],
    }


@app.get("/api/admin/futures-ops")
async def api_admin_futures_ops(request: Request):
    require_admin(request)
    from datetime import datetime as _dt

    from . import futures, futures_auto_engine, futures_quant_provider, futures_workspace

    def _safe_scalar(db, sql: str, default=0):
        try:
            row = db.execute(sql).fetchone()
            return row[0] if row and row[0] is not None else default
        except Exception:
            return default

    def _to_unix_ts(val) -> int | None:
        if val is None:
            return None
        if isinstance(val, (int, float)):
            return int(val)
        try:
            return int(_dt.fromisoformat(str(val)).timestamp())
        except Exception:
            return None

    histories = {s: futures.series_history(s) for s in futures_workspace.UNIVERSE}
    bars_symbols = 0
    bar_dates: list[str] = []
    for sym in futures_workspace.UNIVERSE:
        bars = histories.get(sym)
        if bars:
            bars_symbols += 1
            if bars[-1].get("date"):
                bar_dates.append(str(bars[-1]["date"]))
        else:
            ov_mkt = (futures_workspace._overview.get(sym) or {}).get("market") or {}
            if ov_mkt.get("status") == "collected":
                bars_symbols += 1
                if ov_mkt.get("data_as_of"):
                    bar_dates.append(str(ov_mkt["data_as_of"]))

    latest_bar_date = max(bar_dates) if bar_dates else None
    basis_dates = dict(futures_workspace._overview_basis_dates or {})
    spot_symbols = len(basis_dates)
    latest_spot_date = max(basis_dates.values()) if basis_dates else None
    inv_symbols = len(futures_workspace._overview_inventory_symbols or set())

    with get_db() as db:
        interp_total = _safe_scalar(db, "SELECT COUNT(*) FROM futures_auto_interpretations", 0)
        interp_ready = _safe_scalar(db, "SELECT COUNT(DISTINCT symbol) FROM futures_auto_interpretations", 0)
        latest_interp_raw = _safe_scalar(db, "SELECT MAX(created_at) FROM futures_auto_interpretations", None)
        fut_j_total = _safe_scalar(
            db, "SELECT COUNT(*) FROM futures_research_journal WHERE saved_at IS NOT NULL", 0
        )
        jm_j_total = _safe_scalar(
            db, "SELECT COUNT(*) FROM jm_research_journal WHERE saved_at IS NOT NULL", 0
        )
        fut_j_rec = _safe_scalar(
            db,
            "SELECT COUNT(*) FROM futures_research_journal WHERE saved_at IS NOT NULL AND review_json IS NOT NULL",
            0,
        )
        jm_j_rec = _safe_scalar(
            db,
            "SELECT COUNT(*) FROM jm_research_journal WHERE saved_at IS NOT NULL AND review_json IS NOT NULL",
            0,
        )

    journal_total = int(fut_j_total or 0) + int(jm_j_total or 0)
    journal_reconciled = int(fut_j_rec or 0) + int(jm_j_rec or 0)

    return {
        "universe_size": len(futures_workspace.UNIVERSE),
        "bars_symbols": bars_symbols,
        "latest_bar_date": latest_bar_date,
        "spot_symbols": spot_symbols,
        "latest_spot_date": latest_spot_date,
        "inventory_symbols": inv_symbols,
        "auto_interpretations": {
            "total": int(interp_total or 0),
            "ready": int(interp_ready or 0),
            "running": futures_auto_engine.active_preinterpret_count(),
            "latest_updated_at": _to_unix_ts(latest_interp_raw),
        },
        "journal_tracking": {
            "total": journal_total,
            "reconciled": journal_reconciled,
            "pending": max(0, journal_total - journal_reconciled),
        },
        "quant_provider_configured": bool(futures_quant_provider.configured()),
        "refreshing": bool(futures_workspace._refreshing),
        "schedule_note": "后台每 30 分钟巡检行情异动、预热解读并自动对账到期情景",
    }


@app.get("/api/admin/stats")
async def api_admin_stats(request: Request):
    require_admin(request)
    return admin_usage_stats()


@app.get("/api/admin/mcp-ops")
async def api_admin_mcp_ops(request: Request):
    require_admin(request)
    return get_mcp_ops_summary()


@app.get("/api/admin/health")
async def api_admin_health(request: Request):
    require_admin(request)
    result = admin_health_payload()
    delivery = getattr(request.app.state, "native_diagnostic_delivery", None)
    result["background"] = {
        "native_diagnostics": delivery.health() if delivery is not None else {"status": "not_started"},
        **background_loops_health(),
    }
    try:
        result["model_routes"] = inspect_routes_health()
    except Exception:
        result["model_routes"] = {"status": "unavailable"}
    if result["model_routes"].get("status") == "degraded":
        result["ok"] = False
    manager = getattr(request.app.state, "work_manager", None)
    if manager is not None:
        try:
            result["work"] = manager.observe()
        except Exception:
            # Health stays available even when a stale/incomplete manager cannot answer.
            result["work"] = {"status": "unavailable"}
    return result


@app.get("/api/admin/analytics/overview")
async def api_admin_analytics_overview(request: Request, range: str = "7d"):
    require_admin(request)
    return admin_activity_overview(range)


@app.get("/api/admin/analytics/insights")
async def api_admin_analytics_insights(request: Request, range: str = "7d"):
    require_admin(request)
    return admin_activity_insights(range)


@app.get("/api/admin/analytics/events")
async def api_admin_analytics_events(
    request: Request,
    range: str = "7d",
    username: str = "",
    feature: str = "",
    action: str = "",
    status: str = "",
    query: str = "",
    limit: int = 80,
    offset: int = 0,
):
    require_admin(request)
    return admin_activity_events(
        range_key=range,
        username=username.strip(),
        feature=feature.strip(),
        action=action.strip(),
        status=status.strip(),
        query=query.strip(),
        limit=limit,
        offset=offset,
    )


@app.get("/api/admin/analytics/users")
async def api_admin_analytics_users(request: Request, range: str = "7d"):
    require_admin(request)
    return admin_activity_users(range)


@app.get("/api/admin/users")
async def api_admin_list_users(request: Request):
    current = require_admin(request)
    quota_map = all_users_quota_and_spend_map()
    users = []
    for row in list_users():
        uname = row["username"]
        q = quota_map.get(uname) or {}
        u_feats = _resolve_user_features(uname, q.get("feature_flags_raw"))
        u_tier = str(q.get("team_tier") or "auto")
        users.append(
            {
                "username": uname,
                "created_at": row["created_at"],
                "disabled_at": row["disabled_at"],
                "active_sessions": row["active_sessions"],
                "conversation_count": row["conversation_count"],
                "is_admin": is_admin_user(uname),
                "is_current": uname == current,
                "preferred_model": q.get("preferred_model", ""),
                "unlimited_quota": bool(q.get("unlimited_quota", False)),
                "daily_calls_limit": q.get("daily_calls_limit"),
                "monthly_budget_usd": q.get("monthly_budget_usd"),
                "features": u_feats,
                "team_tier": u_tier,
                "team_entitlement": resolve_user_team_entitlement(
                    uname,
                    {"features": u_feats, "team_tier": u_tier},
                ),
                "today_calls": int(q.get("today_calls", 0)),
                "month_calls": int(q.get("month_calls", 0)),
                "month_cost_usd": float(q.get("month_cost_usd", 0.0)),
            }
        )
    return {"users": users, "current_user": current, "feature_catalog": list(USER_FEATURE_DEFS)}


@app.put("/api/admin/users/{username}/quota")
async def api_admin_set_user_quota(username: str, body: AdminUserQuotaUpdateRequest, request: Request):
    require_admin(request)
    verify_csrf(request)
    if not user_exists(username):
        raise HTTPException(status_code=404, detail="user not found")
    try:
        quota = save_admin_user_quota(
            username,
            unlimited_quota=body.unlimited_quota,
            daily_calls_limit=body.daily_calls_limit,
            monthly_budget_usd=body.monthly_budget_usd,
            preferred_model=body.preferred_model,
            feature_flags=body.feature_flags,
            team_tier=body.team_tier,
        )
    except ValueError as exc:
        if str(exc) == "model_not_available":
            raise HTTPException(status_code=422, detail="所选模型尚未配置凭证或不可用") from None
        if str(exc) == "unknown_feature_flag":
            raise HTTPException(status_code=422, detail="包含未知的功能权限标识") from None
        if str(exc) == "invalid_team_tier":
            raise HTTPException(status_code=422, detail="团队权限层级参数无效") from None
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return {"ok": True, "username": username, "quota": quota}


@app.put("/api/admin/users-batch/quota")
async def api_admin_batch_set_user_quota(body: AdminBatchUserQuotaUpdateRequest, request: Request):
    require_admin(request)
    verify_csrf(request)
    try:
        res = save_admin_batch_user_quota(
            body.usernames,
            quota_mode=body.quota_mode,
            unlimited_quota=body.unlimited_quota,
            daily_calls_limit=body.daily_calls_limit,
            monthly_budget_usd=body.monthly_budget_usd,
            preferred_model_mode=body.preferred_model_mode,
            preferred_model=body.preferred_model,
            feature_modes=body.feature_modes,
            team_tier_mode=body.team_tier_mode,
            team_tier=body.team_tier,
        )
    except ValueError as exc:
        code = str(exc)
        if code == "model_not_available":
            raise HTTPException(status_code=422, detail="所选模型尚未配置凭证或不可用") from None
        if code in {"unknown_feature_flag", "invalid_feature_mode", "invalid_team_tier"}:
            raise HTTPException(status_code=422, detail="批量功能权限参数无效") from None
        if code in {"no_users_selected", "no_valid_users"}:
            raise HTTPException(status_code=404, detail="未匹配到有效账号") from None
        raise HTTPException(status_code=422, detail=code) from None
    return {"ok": True, **res}


@app.post("/api/admin/users")
async def api_admin_create_user(request: Request):
    require_admin(request)
    from .models import AdminUserCreateRequest, validation_error_message

    body = await request.json()
    try:
        req = AdminUserCreateRequest(**(body or {}))
    except Exception as e:
        raise HTTPException(422, validation_error_message(e))
    username = req.username.strip()
    if user_exists(username):
        raise HTTPException(status_code=409, detail="user already exists")
    create_user(username, hash_password(req.password))
    return {"ok": True, "user": username}


@app.put("/api/admin/users/{username}/password")
async def api_admin_reset_password(username: str, request: Request):
    require_admin(request)
    from .models import AdminPasswordResetRequest, validation_error_message

    body = await request.json()
    try:
        req = AdminPasswordResetRequest(**(body or {}))
    except Exception as e:
        raise HTTPException(422, validation_error_message(e))
    if not set_user_password(username, hash_password(req.password)):
        raise HTTPException(status_code=404, detail="user not found")
    return {"ok": True}


@app.put("/api/admin/users/{username}/status")
async def api_admin_set_user_status(username: str, request: Request):
    current = require_admin(request)
    from .models import AdminUserStatusRequest, validation_error_message

    body = await request.json()
    try:
        req = AdminUserStatusRequest(**(body or {}))
    except Exception as e:
        raise HTTPException(422, validation_error_message(e))
    if username == current and req.disabled:
        raise HTTPException(status_code=400, detail="cannot disable current user")
    if not set_user_disabled(username, req.disabled):
        raise HTTPException(status_code=404, detail="user not found")
    return {"ok": True}


@app.delete("/api/admin/users/{username}")
async def api_admin_delete_user(username: str, request: Request):
    current = require_admin(request)
    if username == current:
        raise HTTPException(status_code=400, detail="cannot delete current user")
    if not delete_user_account(username):
        raise HTTPException(status_code=404, detail="user not found")
    return {"ok": True}


# ── Conversations ──


@app.get("/api/convs")
async def api_list_convs(request: Request):
    return list_convs(request)


@app.post("/api/convs")
async def api_create_conv(request: Request):
    return await create_conv(request)


@app.get("/api/convs/{cid}")
async def api_get_conv(cid: str, request: Request):
    return get_conv(cid, request)


@app.delete("/api/convs/{cid}")
async def api_delete_conv(cid: str, request: Request):
    return delete_conv(cid, request)


@app.post("/api/convs/{cid}/restore")
async def api_restore_conv(cid: str, request: Request):
    return restore_conv(cid, request)


@app.delete("/api/convs/{cid}/permanent")
async def api_permanent_delete_conv(cid: str, request: Request):
    return permanent_delete_conv(cid, request)


@app.put("/api/convs/{cid}/skill")
async def api_update_skill(cid: str, request: Request):
    return await update_skill(cid, request)


@app.get("/api/trash")
async def api_list_trash(request: Request):
    return list_trash(request)


@app.post("/api/convs/batch-delete")
async def api_batch_delete_convs(request: Request):
    return await batch_delete_convs(request)


# ── Chat ──


@app.get("/api/models")
async def api_models(request: Request):
    from . import config
    from .agent.provider import configuration_status
    from .billing_ops import get_user_quota_config, sync_ops_provider_credentials

    sync_ops_provider_credentials()
    default_mid = config.DEFAULT_MODEL
    try:
        user = require_auth(request, optional=True)
    except Exception:
        user = None
    if user:
        pref = get_user_quota_config(user).get("preferred_model") or ""
        if pref and pref in config.MODELS and configuration_status(config.MODELS[pref])["configured"]:
            default_mid = pref

    return [
        {
            "id": key,
            "name": model["name"],
            "configured": configuration_status(model)["configured"],
            "default": key == default_mid,
        }
        for key, model in config.MODELS.items()
    ]


@app.get("/api/skills")
async def api_skills():
    from .agent.prompts import workflow_catalog

    return workflow_catalog()


@app.post("/api/chat/stream")
async def api_chat_stream(request: Request):
    return await native_chat_stream(request)


@app.post("/api/chat/respond")
async def api_chat_respond(request: Request):
    require_auth(request)
    return JSONResponse({"error": "请在当前对话中发送补充信息，继续本次研究"}, status_code=409)


@app.post("/api/chat/cancel")
async def api_chat_cancel(request: Request):
    return await native_chat_cancel(request)


# ── Market data (v0.6) ──

app.include_router(market_router)
app.include_router(dragon_tiger_router)
app.include_router(intel_router)
app.include_router(private_router)
app.include_router(private_admin_router)
app.include_router(native_agent_router)
app.include_router(capabilities_router)
app.include_router(mcp_router)
app.include_router(feedback_monitor.router)
app.include_router(feedback_review.router)
app.include_router(feedback_progress.router)
app.include_router(graph_router)
app.include_router(industry_router)
app.include_router(indicators_router)
app.include_router(reports_router)
app.include_router(watchlist_router)
app.include_router(research_router)
app.include_router(knowledge_router)
app.include_router(diagnostics_router)
app.include_router(feedback_router)
app.include_router(futures_router)
app.include_router(futures_panel_router)
app.include_router(futures_workspace_router)
app.include_router(futures_journal_router)
app.include_router(preferences_router)
app.include_router(portfolio_router)
app.include_router(journal_hub_router)
app.include_router(model_routes_router)
app.include_router(event_radar_router)
app.include_router(event_radar_admin_router)
app.include_router(web_push.router)
app.include_router(billing_ops_router)
app.include_router(user_model_router)
app.include_router(operations_router)


# ── Report viewer ──
_REPORT_KIND = {".html": "html", ".htm": "html", ".pdf": "pdf", ".csv": "csv", ".md": "md", ".json": "json"}


@app.get("/api/convs/{conv_id}/reports")
async def api_list_reports(conv_id: str, request: Request):
    """List only artifacts explicitly assigned to this user and conversation."""
    u = require_auth(request)
    try:
        out = list_report_files(u, conv_id)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        return {"reports": []}
    for artifact in out:
        artifact["kind"] = _REPORT_KIND.get(Path(artifact["filename"]).suffix.lower(), "file")

    for rep in list_saved_reports_for_conv(u, conv_id, limit=50):
        out.append(
            {
                "filename": rep.get("title") or "Saved report",
                "title": rep.get("title") or "Saved report",
                "size": 0,
                "mtime": rep.get("updated_at") or rep.get("created_at") or 0,
                "kind": "saved",
                "report_id": rep["id"],
                "summary": rep.get("summary") or "",
            }
        )
    return {"reports": out}


# ── Term explanation cache ──

# 256-entry LRU cap so long-running processes don't grow unbounded.
# lru-dict is thread-safe; O(1) get/set.

_term_cache: LRU = LRU(256)


@app.post("/api/explain-term")
async def api_explain_term(request: Request):
    """Generate a brief AI explanation for a financial/professional term."""
    from .models import ExplainTermRequest, validation_error_message

    u = require_auth(request)
    # Rate limit: 10 req/min per user to protect the 15s subprocess timeout.
    if not check_rate_limit(f"explain:{u}", RATE_EXPLAIN_PER_MIN, 60):
        return JSONResponse(
            {"error": "请求太频繁，请稍后再试"}, status_code=429, headers={"Retry-After": "60"}
        )
    body = await request.json()
    try:
        req = ExplainTermRequest(**(body or {}))
    except Exception as e:
        raise HTTPException(422, validation_error_message(e))
    term = (req.term or "").strip()
    context = (req.context or "").strip()[:200]
    if not term or len(term) > 80:
        raise HTTPException(400, "无效术语")

    # Context can be private. A shared term must never return another account's
    # context-derived answer, and different contexts are different requests.
    cache_key = (u, term, context)
    if cache_key in _term_cache:
        return {"term": term, "explanation": _term_cache[cache_key], "cached": True}

    prompt = f'请用1-2句中文简练解释金融/商业术语"{term}"。'
    if context:
        prompt += f"上下文：{context}。请结合上下文解释。"
    prompt += "只返回解释内容，不加任何前缀。"

    try:
        from .services.auxiliary_model import run_text_async

        explanation = await run_text_async(prompt, timeout=15, owner=u)
        # Remove optional conversational prefixes from the direct model response
        for prefix in ["好的", "以下是", "这是", "解释：", "答案："]:
            if explanation.startswith(prefix):
                explanation = explanation[len(prefix) :].strip()
        if explanation:
            _term_cache[cache_key] = explanation
            return {"term": term, "explanation": explanation, "cached": False}
    except HTTPException:
        raise
    except TimeoutError:
        pass
    except Exception:
        pass

    # Fallback: return a generic explanation hint
    return {"term": term, "explanation": f"暂无可用的AI解释，建议搜索「{term}」了解更多。", "cached": False}


# ── Saved legacy analysis compatibility ──


@app.post("/api/analysis/start")
async def api_analysis_start(request: Request):
    """The retired automatic-analysis endpoint always rejects authenticated starts."""
    require_auth(request)
    require_analysis_execution()


@app.get("/api/analysis/{analysis_id}/stream")
async def api_analysis_stream(analysis_id: str, request: Request):
    """Replay one owned saved result; no worker is started or resumed."""
    record = get_analysis_record(analysis_id, require_auth(request))
    if not record:
        event = {"type": "error", "message": "分析不存在或无权访问"}
    elif record["status"] == "done":
        event = {"type": "done", **record}
    else:
        event = {"type": "error", "message": record.get("error") or "研究已结束"}
    return StreamingResponse(
        iter([_analysis_sse(event)]),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/analysis/{analysis_id}/report")
async def api_analysis_report(analysis_id: str, request: Request):
    """Return the final structured analysis report."""
    u = require_auth(request)
    report = get_analysis_record(analysis_id, u)
    if not report:
        return JSONResponse({"error": "分析不存在或无权访问"}, status_code=404)
    if report["status"] in {"starting", "running"}:
        return JSONResponse(report, status_code=202)
    return report


@app.get("/api/reports/{conv_id}/{filename:path}")
async def api_view_report(conv_id: str, filename: str, request: Request):
    """Serve immutable, explicitly owned artifacts; shared skills grant no access."""
    u = require_auth(request, optional=True)
    if not u:
        return RedirectResponse("/login")
    metadata, content = read_report_file(u, conv_id, filename)
    ext = Path(filename).suffix.lower()
    mime = {
        ".html": "text/html",
        ".htm": "text/html",
        ".pdf": "application/pdf",
        ".csv": "text/csv",
        ".md": "text/markdown",
        ".json": "application/json",
    }.get(ext, "application/octet-stream")
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if ext in {".html", ".htm"}:
        headers["Content-Security-Policy"] = REPORT_CSP
    else:
        # Never let browsers interpret markdown/CSV/JSON as application HTML.
        headers["Content-Disposition"] = f'attachment; filename="{metadata["filename"]}"'
    return Response(content, media_type=mime, headers=headers)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("server.main:app", host="127.0.0.1", port=8088, reload=True)
