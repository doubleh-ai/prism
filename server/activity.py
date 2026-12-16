"""User activity tracking for admin analytics.

The tracker records coarse product events only. It intentionally avoids
request bodies so prompts, passwords, API keys, and report contents never land
in the activity table.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import ClientDisconnect

from . import config
from .database import get_db, record_activity, username_from_request_token
from .release import APP_VERSION, client_asset_version
from .work_adapters import maintenance_hold_response
from .work_lifecycle import LifecycleError

log = logging.getLogger("prism.activity")

_SLIDING_POLL_ACTIONS = frozenset(
    {
        ("radar", "feed"),
        ("intel", "feed"),
        ("watchlist", "list"),
        ("market", "batch_quote"),
        ("market", "etf_flows"),
        ("futures", "universe"),
        ("futures", "global_quotes"),
        ("private_agent", "open_hub"),
        ("lhb", "ashare_summary"),
        ("lhb", "futures_summary"),
    }
)
_SLIDING_POLL_WINDOW_SECONDS = 300.0
_recent_poll_hits: dict[tuple[str, str, str, str], float] = {}


def _should_suppress_sliding_poll(username: str, feature: str, action: str) -> bool:
    """Suppress repetitive sub-5-minute GET polling (including unrefreshed legacy tabs without ?bg=1)."""
    if not username or (feature, action) not in _SLIDING_POLL_ACTIONS:
        return False
    now_ts = time.time()
    key = (str(config.DATA_DIR), username, feature, action)
    prev_ts = _recent_poll_hits.get(key)
    if prev_ts is None:
        try:
            with get_db() as db:
                row = db.execute(
                    "SELECT MAX(created_at) AS ts FROM activity_events "
                    "WHERE username=? AND feature=? AND action=? AND status='success'",
                    [username, feature, action],
                ).fetchone()
            if row and row["ts"]:
                prev_ts = float(row["ts"])
        except Exception:
            prev_ts = None
    _recent_poll_hits[key] = now_ts
    return prev_ts is not None and (now_ts - prev_ts) < _SLIDING_POLL_WINDOW_SECONDS


@dataclass
class ActivityEventSpec:
    feature: str
    action: str
    target_type: str = ""
    target_id: str = ""
    target_label: str = ""
    meta: dict = field(default_factory=dict)


_SKIP_PREFIXES = (
    "/static/",
    "/api/admin/analytics",
    "/api/admin/diagnostics",
    "/api/diagnostics/",
    "/api/internal/",
)

_SKIP_PATHS = {
    "/api/activity",
    "/api/me",
    "/api/ops/me",
    "/api/models",
    "/api/skills",
    "/api/admin/stats",
    "/api/admin/health",
    "/api/admin/futures-ops",
    "/api/admin/mcp-ops",
}


_WEB_PUSH_ACTIONS = {
    ("POST", "/api/web-push/subscribe"): "web_push_subscribe",
    ("POST", "/api/web-push/unsubscribe"): "web_push_unsubscribe",
    ("PUT", "/api/web-push/preferences"): "web_push_preferences",
    ("POST", "/api/web-push/test"): "web_push_test",
}


def _part(path: str, idx: int) -> str:
    parts = [p for p in path.split("/") if p]
    return parts[idx] if idx < len(parts) else ""


def classify_activity(request: Request) -> ActivityEventSpec | None:
    """Map an HTTP request to a product-level activity event."""
    path = request.url.path
    method = request.method.upper()
    if not path.startswith("/api/"):
        return None
    if path in _SKIP_PATHS or any(path.startswith(p) for p in _SKIP_PREFIXES):
        return None
    if path == "/api/login":
        return None  # login success/failure is recorded inside auth.login()

    q = request.query_params
    if method in ("GET", "HEAD") and (
        q.get("bg") in ("1", "true") or request.headers.get("x-prism-background") == "1"
    ):
        return None

    if path == "/api/logout":
        return None  # logout is recorded inside auth.logout() before the session is deleted
    if path == "/api/releases":
        return ActivityEventSpec("release", "open_changelog")

    if path == "/api/admin/users-batch/quota" and method == "PUT":
        return ActivityEventSpec("admin", "batch_user_quota")
    if path.startswith("/api/admin/users"):
        username = _part(path, 3)
        if path == "/api/admin/users" and method == "GET":
            return None
        if path == "/api/admin/users" and method == "POST":
            return ActivityEventSpec("admin", "create_user")
        if path.endswith("/quota"):
            return ActivityEventSpec("admin", "update_user_quota", "user", username)
        if path.endswith("/password"):
            return ActivityEventSpec("admin", "reset_password", "user", username)
        if path.endswith("/status"):
            return ActivityEventSpec("admin", "set_user_status", "user", username)
        if method == "DELETE":
            return ActivityEventSpec("admin", "delete_user", "user", username)
        return ActivityEventSpec("admin", method.lower())

    if path == "/api/convs":
        return ActivityEventSpec("conversation", "create" if method == "POST" else "list")
    if path == "/api/trash":
        return ActivityEventSpec("conversation", "open_trash")
    if path == "/api/convs/batch-delete":
        return ActivityEventSpec("conversation", "batch_delete")
    if path.startswith("/api/convs/"):
        conv_id = _part(path, 2)
        if path.endswith("/restore"):
            return ActivityEventSpec("conversation", "restore", "conversation", conv_id)
        if path.endswith("/permanent"):
            return ActivityEventSpec("conversation", "delete_permanent", "conversation", conv_id)
        if path.endswith("/skill"):
            return ActivityEventSpec("conversation", "set_skill", "conversation", conv_id)
        if path.endswith("/reports"):
            return ActivityEventSpec("report", "list_conversation_reports", "conversation", conv_id)
        if path.endswith("/graph"):
            return ActivityEventSpec("graph", "open_conversation_graph", "conversation", conv_id)
        if method == "DELETE":
            return ActivityEventSpec("conversation", "delete", "conversation", conv_id)
        return ActivityEventSpec("conversation", "open", "conversation", conv_id)

    if path.startswith("/api/chat/"):
        return ActivityEventSpec("chat", _part(path, 2) or method.lower())
    if path == "/api/explain-term":
        return ActivityEventSpec("chat", "explain_term")

    if path == "/api/search":
        term = (q.get("q") or "")[:64]
        return ActivityEventSpec("market", "search", "query", term, term)
    if path == "/api/quotes":
        tickers = (q.get("tickers") or "")[:128]
        return ActivityEventSpec("market", "batch_quote", "ticker", tickers)
    if path.startswith("/api/quote/"):
        ticker = _part(path, 2)
        if path.endswith("/kline"):
            return ActivityEventSpec(
                "market", "kline", "ticker", ticker, meta={"period": q.get("period") or "1d"}
            )
        return ActivityEventSpec("market", "quote", "ticker", ticker)
    if path.startswith("/api/fundamentals/"):
        ticker = _part(path, 2)
        return ActivityEventSpec("market", "fundamentals", "ticker", ticker)
    if path in {"/api/market/calendar", "/api/valuation-percentiles"} or path.startswith(
        "/api/valuation-percentiles/"
    ):
        ticker = _part(path, 2) if path.startswith("/api/valuation-percentiles/") else q.get("symbols", "")
        tickers = ticker if re.fullmatch(r"[0-9]{6}(,[0-9]{6}){0,29}", ticker) else ""
        action = "calendar" if path == "/api/market/calendar" else "valuation_percentiles"
        return ActivityEventSpec("market", action, "ticker", tickers)
    if path == "/api/market/etf-flows":
        return ActivityEventSpec("market", "etf_flows")
    if path == "/api/market/thermometer":
        return ActivityEventSpec("market", "thermometer")
    if path == "/api/data-providers":
        return ActivityEventSpec("market", "provider_health")

    if path == "/api/indicators/scan-jobs":
        return ActivityEventSpec("screener", "list_scan_jobs")
    if match := re.fullmatch(r"/api/indicators/scan-jobs/([^/]+)(/cancel)?", path):
        job_id = match[1]
        if match[2]:
            return ActivityEventSpec("screener", "cancel_scan_job", "scan_job", job_id)
        if method == "DELETE":
            return ActivityEventSpec("screener", "delete_scan_job", "scan_job", job_id)
        return ActivityEventSpec("screener", "open_scan_job", "scan_job", job_id)
    if method == "POST" and (match := re.fullmatch(r"/api/indicators/([^/]+)/scan-jobs", path)):
        return ActivityEventSpec("screener", "start_scan_job", "indicator", match[1])

    if path.startswith("/api/indicators"):
        parts = [p for p in path.split("/") if p]
        ind_id = parts[2] if len(parts) > 2 else ""
        if path.endswith("/translate"):
            return ActivityEventSpec("indicator", "translate")
        if path.endswith("/eval"):
            return ActivityEventSpec("indicator", "eval", "indicator", ind_id)
        if path.endswith("/scan"):
            return ActivityEventSpec("indicator", "scan", "indicator", ind_id)
        if method == "POST":
            return ActivityEventSpec("indicator", "create")
        if method == "PUT":
            return ActivityEventSpec("indicator", "update", "indicator", ind_id)
        if method == "DELETE":
            return ActivityEventSpec("indicator", "delete", "indicator", ind_id)
        return ActivityEventSpec("indicator", "list")

    if path == "/api/analysis/start":
        return ActivityEventSpec("analysis", "start")
    if path.startswith("/api/analysis/"):
        analysis_id = _part(path, 2)
        if path.endswith("/stream"):
            return ActivityEventSpec("analysis", "stream", "analysis", analysis_id)
        if path.endswith("/report"):
            return ActivityEventSpec("analysis", "open_report", "analysis", analysis_id)
        if path.endswith("/save-report"):
            return ActivityEventSpec("report", "save_analysis_report", "analysis", analysis_id)
        return ActivityEventSpec("analysis", "open", "analysis", analysis_id)

    if path == "/api/reports/archive-message" and method == "POST":
        return ActivityEventSpec("report", "archive_message")
    if path == "/api/reports/library":
        return ActivityEventSpec("report", "create" if method == "POST" else "list_library")
    if path.startswith("/api/reports/library/"):
        report_id = _part(path, 3)
        return ActivityEventSpec(
            "report", "delete" if method == "DELETE" else "open_saved", "report", report_id
        )
    if path.startswith("/api/reports/"):
        return ActivityEventSpec("report", "open_file")

    if path.startswith("/api/industry/stock-radar/"):
        ticker = _part(path, 3)
        if path.endswith("/deep-mine"):
            return ActivityEventSpec("industry", "deep_mine", "ticker", ticker)
        return ActivityEventSpec("industry", "stock_radar", "ticker", ticker)
    if path.startswith("/api/industry/"):
        action = _part(path, 2) or "open"
        return ActivityEventSpec("industry", action)

    if path == "/api/agent/chat/stream":
        return ActivityEventSpec("copilot", "stream")
    if path.startswith("/api/agent/"):
        return ActivityEventSpec("copilot", _part(path, 2) or method.lower())
    if path.startswith("/api/capabilities") or path.startswith("/api/capability-calls"):
        return ActivityEventSpec("copilot", "capabilities")

    if path.startswith("/api/knowledge"):
        return ActivityEventSpec("research", "knowledge_review" if method != "GET" else "knowledge")

    if path == "/api/radar/feed":
        return ActivityEventSpec("radar", "feed")
    if path == "/api/radar/refresh":
        return ActivityEventSpec("radar", "refresh")
    if path.startswith("/api/radar/briefing"):
        return ActivityEventSpec("radar", "briefing")
    if path.startswith("/api/radar/events/"):
        return ActivityEventSpec("radar", "enrich")
    if path.startswith("/api/radar"):
        return ActivityEventSpec("radar", _part(path, 2) or "open")

    if path == "/api/intel/feed":
        return ActivityEventSpec("intel", "feed")
    if path == "/api/intel" and method == "POST":
        return ActivityEventSpec("intel", "submit")
    if path == "/api/intel/wechat-config":
        return ActivityEventSpec("intel", "save_wechat_config" if method != "GET" else "open_wechat_config")
    if path == "/api/intel/wechat-config/rotate":
        return ActivityEventSpec("intel", "rotate_wechat_key")
    if path == "/api/intel/ingest/wecom":
        return ActivityEventSpec("intel", "ingest_wecom")
    if path.startswith("/api/intel/ingest/"):
        return ActivityEventSpec("intel", "ingest_webhook")
    if path.startswith("/api/intel/"):
        if path.endswith("/endorse"):
            return ActivityEventSpec("intel", "endorse")
        if path.endswith("/reconcile"):
            return ActivityEventSpec("intel", "reconcile")
        if method == "DELETE":
            return ActivityEventSpec("intel", "delete")
        return ActivityEventSpec("intel", method.lower())

    if path == "/api/private-agent/hub":
        return ActivityEventSpec("private_agent", "open_hub")
    if path == "/api/private-agent/state":
        return ActivityEventSpec("private_agent", "save_position" if method != "GET" else "open_hub")
    if path.startswith("/api/private-agent/watchman"):
        return ActivityEventSpec("private_agent", "watchman")
    if path.startswith("/api/private-agent"):
        return ActivityEventSpec("private_agent", _part(path, 2) or method.lower())

    if path.startswith("/api/web-push/"):
        action = _WEB_PUSH_ACTIONS.get((method, path))
        if method == "DELETE" and re.fullmatch(r"/api/web-push/subscriptions/[0-9]+", path):
            action = "web_push_delete_device"
        return ActivityEventSpec("private_agent", action) if action else None

    if path.startswith("/api/futures"):
        # Only the instrument and operation belong in telemetry, never a question or record id.
        route = path.strip("/").split("/")
        if len(route) >= 4 and route[3] in {"research", "judgments"}:
            action = {
                ("POST", "research", 4): "research",
                ("POST", "judgments", 4): "save_judgment",
                ("GET", "judgments", 4): "list_judgments",
                ("DELETE", "judgments", 5): "remove_judgment",
                ("GET", "judgments", 6): "review_judgment",
            }.get((method, route[3], len(route)))
            if action and (len(route) != 6 or route[-1] == "review"):
                symbol = route[2].upper()[:16]
                return ActivityEventSpec("futures", action, "futures", symbol, symbol)
        if path == "/api/futures/global/quotes":
            return ActivityEventSpec("futures", "global_quotes")
        if path.startswith("/api/futures/global/") and path.endswith("/card"):
            gcode = _part(path, 3).upper()[:16]
            return ActivityEventSpec("futures", "global_card", "futures", gcode, gcode)
        if path.endswith("/fundamental-research"):
            fsym = _part(path, 2).upper()[:16]
            return ActivityEventSpec("futures", "fundamental_research", "futures", fsym, fsym)
        if path.endswith("/warm-chain"):
            fsym = _part(path, 2).upper()[:16]
            return ActivityEventSpec("futures", "warm_chain", "futures", fsym, fsym)
        if path.endswith("/interpret"):
            fsym = _part(path, 2).upper()[:16]
            return ActivityEventSpec("futures", "interpret", "futures", fsym, fsym)
        if path.endswith("/card"):
            fsym = _part(path, 2).upper()[:16]
            return ActivityEventSpec("futures", "card", "futures", fsym, fsym)
        sym = (q.get("symbol") or "").upper()[:16]
        act = _part(path, 2) or "overview"
        if sym:
            return ActivityEventSpec("futures", act, "futures", sym, sym)
        return ActivityEventSpec("futures", act)

    if path.startswith("/api/preferences"):
        return ActivityEventSpec("preferences", _part(path, 2) or ("persona" if method != "GET" else "open"))

    if path.startswith("/api/journal"):
        return ActivityEventSpec("journal", _part(path, 2) or ("update" if method != "GET" else "open"))

    if path.startswith("/api/research"):
        return ActivityEventSpec("research", _part(path, 2) or method.lower())

    if path.startswith("/api/watchlist"):
        return ActivityEventSpec("watchlist", "update" if method != "GET" else "list")

    if path == "/api/user/model-settings" or path.startswith("/api/user/model-preference"):
        return ActivityEventSpec("model", "set" if method == "PUT" else "get")

    if path.startswith("/api/scans") or path.startswith("/api/screener"):
        return ActivityEventSpec("screener", _part(path, 2) or method.lower())

    if path.startswith("/api/feedback"):
        if path.endswith("/attachment") and method == "POST":
            return ActivityEventSpec("feedback", "upload_screenshot")
        return ActivityEventSpec("feedback", "submit_feedback" if method == "POST" else "list")

    if path.startswith("/api/lhb/"):
        if path == "/api/lhb/futures":
            return ActivityEventSpec("lhb", "futures_summary")
        if path.endswith("/seats"):
            tk = _part(path, 3)[:16]
            return ActivityEventSpec("lhb", "stock_seats", "ticker", tk, tk)
        return ActivityEventSpec("lhb", "ashare_summary")

    if path == "/api/admin/wecom-callback":
        return ActivityEventSpec("admin", "save_wecom_callback") if method != "GET" else None
    if path.startswith("/api/admin/radar-ops"):
        if method == "GET":
            return None
        if path.endswith("/ai/test"):
            return ActivityEventSpec("admin", "test_radar_ai")
        if path.endswith("/ai/discover-models"):
            return ActivityEventSpec("admin", "discover_radar_models")
        if path.endswith("/ai"):
            return ActivityEventSpec("admin", "save_radar_ai")
        return None
    if path.startswith("/api/admin/billing-ops"):
        if method == "GET":
            return None
        if path.endswith("/probe"):
            return ActivityEventSpec("admin", "probe_providers")
        if "/providers/" in path:
            return ActivityEventSpec("admin", "save_provider_key", "provider", _part(path, 4))
        return ActivityEventSpec("admin", "billing-ops")
    if path.startswith("/api/admin/model-routes"):
        if method == "GET":
            return None
        return ActivityEventSpec("admin", "update_model_route", "route", _part(path, 3))
    if path.startswith("/api/admin/"):
        if method == "GET":
            return None
        return ActivityEventSpec("admin", _part(path, 2) or method.lower())

    return ActivityEventSpec("api", method.lower(), "path", path)


def _resolve_request_actor(request: Request) -> str:
    """Resolve authenticated actor from session cookie or loopback Ops 2FA gateway."""
    cookie_user = username_from_request_token(request.cookies.get("token") or "")
    if cookie_user:
        return cookie_user
    state_user = getattr(request.state, "authenticated_user", "")
    if state_user:
        return str(state_user)
    if request.headers.get("X-Prism-Ops-Token"):
        try:
            from .auth import ops_gateway_identity

            gw = ops_gateway_identity(request)
            if gw and gw.get("user"):
                return str(gw["user"])
        except Exception:
            pass
    return ""


class ActivityMiddleware(BaseHTTPMiddleware):
    """Persist coarse authenticated API usage for the admin console."""

    async def dispatch(self, request: Request, call_next):
        spec = classify_activity(request)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except LifecycleError:
            return maintenance_hold_response()
        except Exception as exc:
            if isinstance(exc, ClientDisconnect) or type(exc).__name__ in {"ClientDisconnect", "EndOfStream"}:
                raise
            try:
                from .diagnostics import record_diagnostic

                record_diagnostic(
                    username=_resolve_request_actor(request),
                    kind="server_exception",
                    severity="critical",
                    component="api",
                    page=request.url.path,
                    message=f"{exc.__class__.__name__}: {exc}",
                    context={
                        "route": request.url.path,
                        "method": request.method.upper(),
                        "request_id": getattr(request.state, "request_id", ""),
                    },
                )
            except Exception:
                log.debug("server exception diagnostic failed", exc_info=True)
            raise
        expected_policy_rejection = (
            response.status_code == 503
            and response.headers.get("X-Prism-Execution-Policy") == "native-only-analysis-disabled"
            and request.url.path in {"/api/analysis/start", "/api/internal/capabilities/call"}
        )
        diagnostic_recorded = False
        if response.status_code >= 500 and not expected_policy_rejection:
            try:
                from .diagnostics import record_diagnostic

                record_diagnostic(
                    username=_resolve_request_actor(request),
                    kind="server_http_5xx",
                    severity="error",
                    component="api",
                    page=request.url.path,
                    message=f"HTTP {response.status_code} from {request.method.upper()} {request.url.path}",
                    context={
                        "route": request.url.path,
                        "method": request.method.upper(),
                        "status": response.status_code,
                        "request_id": response.headers.get("X-Request-ID", ""),
                    },
                )
                diagnostic_recorded = True
            except Exception:
                log.debug("HTTP diagnostic record failed", exc_info=True)
        if request.url.path.startswith("/api/"):
            asset_ver = client_asset_version()
            if asset_ver:
                response.headers["X-Prism-Asset-Version"] = asset_ver
        if request.url.path.startswith("/api/internal/mcp/") and getattr(
            request.state, "mcp_authenticated", False
        ):
            duration_ms = int((time.perf_counter() - started) * 1000)
            method = request.method.upper()
            status_code = response.status_code
            if method == "GET" and request.url.path == "/api/internal/mcp/rpc" and status_code == 405:
                return response
            mcp_error = str(getattr(request.state, "mcp_error_code", "") or "")
            mcp_tool = str(getattr(request.state, "mcp_tool_name", "") or "")
            directory = request.url.path == "/api/internal/mcp/symbols"
            if (status_code >= 400 and status_code != 405) or mcp_error or duration_ms >= 3000:
                try:
                    record_activity(
                        username="mcp",
                        feature="mcp",
                        action=_part(request.url.path, 3) or "request",
                        target_type="mcp_catalog" if directory else "mcp_tool" if mcp_tool else "",
                        target_id="symbols" if directory else mcp_tool,
                        status="failed" if status_code >= 400 or mcp_error else "slow",
                        duration_ms=duration_ms,
                        meta={
                            "method": method,
                            "status_code": status_code,
                            "app_version": APP_VERSION,
                            **({"error_code": mcp_error} if mcp_error else {}),
                            **({"diagnostic_recorded": True} if diagnostic_recorded else {}),
                        },
                        request=request,
                    )
                except Exception:
                    log.debug("activity record failed for %s", request.url.path, exc_info=True)
        if not spec:
            return response
        try:
            username = _resolve_request_actor(request)
            if not username and response.status_code in (401, 403, 404, 405):
                return response
            if (
                request.method.upper() == "GET"
                and response.status_code < 400
                and _should_suppress_sliding_poll(username, spec.feature, spec.action)
            ):
                return response
            status = "success" if response.status_code < 400 else "failed"
            meta = {
                **spec.meta,
                "method": request.method.upper(),
                "status_code": response.status_code,
                "app_version": APP_VERSION,
            }
            if diagnostic_recorded:
                meta["diagnostic_recorded"] = True
            if expected_policy_rejection or (
                response.status_code == 403 and getattr(request.state, "feature_access_denied", False) is True
            ):
                meta["policy_rejection"] = True
            ops_principal = getattr(request.state, "ops_principal", "")
            if ops_principal:
                meta["via"] = f"ops_sso:{ops_principal}"
            record_activity(
                username=username,
                feature=spec.feature,
                action=spec.action,
                target_type=spec.target_type,
                target_id=spec.target_id,
                target_label=spec.target_label,
                status=status,
                duration_ms=int((time.perf_counter() - started) * 1000),
                meta=meta,
                request=request,
            )
        except Exception:
            log.debug("activity record failed for %s", request.url.path, exc_info=True)
        return response
