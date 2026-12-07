"""Privacy-aware anomaly collection and admin diagnostic bundles."""

from __future__ import annotations

import hashlib
import json
import re
import time
from contextlib import nullcontext
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from .agent.provider import _ERROR_CODES as _PROVIDER_ERROR_CODES
from .auth import require_admin, require_auth
from .database import check_rate_limit, get_db
from .iteration_digest import acked_activity_id
from .iteration_digest import build_iteration_digest as _build_iteration_digest
from .models import DiagnosticEventRequest, validation_error_message
from .release import APP_VERSION, _read_deployed_revision, release_payload
from .repair_scopes import normalize_scope, scope_from_api_route
from .request_validation import ClosedModel, read_model_body

router = APIRouter()

_ALLOWED_CONTEXT_KEYS = {
    "mode",
    "route",
    "method",
    "status",
    "selector",
    "resource",
    "request_id",
    "source",
    "line",
    "column",
    "viewport",
    "client_asset_version",
    "server_revision",
    "workflow",
    "response_mode",
    "tool_count",
    "gap_code",
    "tool_name",
    "error_code",
}
_FRICTION_SIGNALS = frozenset(
    {
        "dsml_tool_recovered",
        "tool_budget_capped",
        "concluding_tool_redirected",
        "tool_data_insufficient",
        "tool_call_conflict",
    }
)
_FRICTION_CONTEXT_KEYS = ("workflow", "response_mode", "tool_count", "gap_code", "tool_name", "error_code")
_TOKEN_RE = re.compile(
    r"(?i)(?:bearer\s+)?(?:sk-[A-Za-z0-9_-]{8,}|(?:api[_-]?key|token|password|secret)\s*[:=]\s*[^\s,;]+)"
)
_URL_QUERY_RE = re.compile(r"(https?://[^\s?#]+)[?#][^\s]+", re.I)


def _redact(value: Any, limit: int) -> str:
    text = str(value or "").replace("[object Object]", "[rendered-object]")
    text = _URL_QUERY_RE.sub(r"\1?[redacted]", text)
    text = _TOKEN_RE.sub("[redacted]", text)
    return text[:limit]


def _safe_context(context: dict | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in (context or {}).items():
        if key not in _ALLOWED_CONTEXT_KEYS:
            continue
        if key in _FRICTION_CONTEXT_KEYS:
            value = _safe_friction_value(key, value)
            if value is not None:
                out[key] = value
        elif isinstance(value, str):
            out[key] = _redact(value, 240)
        elif isinstance(value, (int, float, bool)) or value is None:
            out[key] = value
    scope = scope_from_api_route(out.get("route"))
    if scope == "unknown":
        scope = normalize_scope((context or {}).get("repair_scope"))
    if scope != "unknown":
        out["repair_scope"] = scope
    return out


def _safe_friction_value(key: str, value: Any) -> str | int | None:
    if key == "tool_count":
        return value if type(value) is int and 0 <= value <= 10000 else None
    if type(value) is not str or not value:
        return None
    if key == "gap_code":
        return value if value in _FRICTION_SIGNALS else None
    if key == "response_mode":
        return value if value in {"deep", "compact"} else None
    if key == "workflow":
        from .agent.prompts import WORKFLOWS

        return value if value in WORKFLOWS else None
    from .agent.tools import _CUSTOM, _ERRORS, PLATFORM_TOOLS

    if key == "tool_name":
        return value if value in PLATFORM_TOOLS or value in _CUSTOM else None
    return value if value in _ERRORS else None


def record_diagnostic(
    *,
    username: str = "",
    kind: str,
    severity: str = "error",
    component: str = "",
    page: str = "",
    message: str,
    stack: str = "",
    version: str = "",
    context: dict | None = None,
    _connection=None,
    _occurred_at: float | None = None,
    _origin: str = "server",
) -> int:
    now = int(time.time() if _occurred_at is None else _occurred_at)
    if kind.startswith("server_") and not version:
        version = APP_VERSION
    clean_message = _redact(message, 2000) or "Unknown anomaly"
    clean_stack = _redact(stack, 8000)
    clean_context = _safe_context(context)
    if _origin == "server" and kind in {"agent_quality_friction", "server_native_evidence_blocked"}:
        clean_context["repair_scope"] = "agent"
    recorded_revision = _read_deployed_revision()
    origin_revision = ""
    if re.fullmatch(r"[0-9a-f]{40}", recorded_revision or ""):
        clean_context["recorded_revision"] = recorded_revision
        # A receiving server is not proof that an old browser or delayed run
        # originated at this commit. Client identity remains an untrusted hint;
        # it can select a bounded reproduction, never authorize a repair.
        if version == APP_VERSION and (
            (_origin == "server" and _occurred_at is None)
            or (
                _origin == "client"
                and clean_context.get("server_revision") in (recorded_revision, recorded_revision[:12])
            )
        ):
            origin_revision = recorded_revision
    signature = "\n".join(
        [
            kind,
            component,
            page,
            clean_message[:600],
            clean_stack.splitlines()[0] if clean_stack else "",
            version,
        ]
    )
    if clean_context.get("repair_scope"):
        signature += "\n" + clean_context["repair_scope"]
    if kind == "agent_quality_friction":
        signature += "\n" + "\n".join(
            clean_context.get(key, "") for key in _FRICTION_CONTEXT_KEYS if key != "tool_count"
        )
    if clean_context.get("recorded_revision"):
        signature += "\n" + clean_context["recorded_revision"]
        signature += "\n" + (origin_revision or "unattributed_origin")
    fingerprint = hashlib.sha256(signature.encode("utf-8", errors="replace")).hexdigest()[:24]
    with get_db() if _connection is None else nullcontext(_connection) as db:
        row = db.execute(
            """SELECT id, occurrences, first_seen, last_seen, severity, context_json FROM diagnostic_events
               WHERE fingerprint=? AND version=? AND username=? AND resolved_at IS NULL
               ORDER BY last_seen DESC LIMIT 1""",
            [fingerprint, version, username],
        ).fetchone()
        if row:
            db.execute(
                """UPDATE diagnostic_events
                   SET occurrences=?, first_seen=?, last_seen=?, severity=?, context_json=?
                   WHERE id=?""",
                [
                    int(row["occurrences"] or 0) + 1,
                    min(int(row["first_seen"]), now),
                    max(int(row["last_seen"]), now),
                    severity if now >= row["last_seen"] else row["severity"],
                    json.dumps(clean_context, ensure_ascii=False)
                    if now >= row["last_seen"]
                    else row["context_json"],
                    row["id"],
                ],
            )
            return int(row["id"])
        cur = db.execute(
            """INSERT INTO diagnostic_events
               (username, kind, severity, component, page, message, stack,
                fingerprint, version, context_json, first_seen, last_seen, repair_scope, recorded_revision,
                origin_revision)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            [
                username,
                kind,
                severity,
                _redact(component, 120),
                _redact(page, 240),
                clean_message,
                clean_stack,
                fingerprint,
                _redact(version, 40),
                json.dumps(clean_context, ensure_ascii=False),
                now,
                now,
                clean_context.get("repair_scope", "unknown"),
                clean_context.get("recorded_revision", ""),
                origin_revision,
            ],
        )
        return int(cur.lastrowid)


_NATIVE_ERROR_CODES = _PROVIDER_ERROR_CODES | frozenset(
    {
        "budget_exceeded",
        "output_incomplete",
        "research_unavailable",
        "execution_interrupted_unknown",
        "original_required",
    }
)


def native_outcome_fields(status: str, error_code: str | None) -> dict | None:
    if status in {"completed", "blocked"} and error_code == "original_required":
        return {
            "kind": "server_native_evidence_blocked",
            "severity": "warning",
            "component": "prism-native",
            "message": "Native outcome: original_required",
            "context": {"mode": status, "source": "prism-native", "repair_scope": "agent"},
        }
    if error_code == "interrupted_execution_unknown":
        error_code = "execution_interrupted_unknown"
    interrupted = status == "cancelled" and error_code == "execution_interrupted_unknown"
    if status not in {"failed", "partial"} and not interrupted:
        return None
    code = error_code if error_code in _NATIVE_ERROR_CODES else "research_unavailable"
    incomplete = status != "failed" or code == "budget_exceeded"
    return {
        "kind": "server_native_run_incomplete" if incomplete else "server_native_run_failed",
        "severity": "warning" if incomplete else "error",
        "component": "prism-native",
        "message": "Native outcome: " + code,
        "context": {"mode": status, "source": "prism-native"},
    }


def record_native_outcome(username: str, status: str, error_code: str | None, *, run_id=None) -> None:
    """Record terminal execution failure, even when the delivery HTTP succeeded.

    Never ingest questions, answers, tool payloads or raw provider error text.
    Ordinary completion and user cancellation produce no incident.
    """
    if run_id is not None:
        from .agent.diagnostic_delivery import deliver_pending

        deliver_pending(run_id=run_id, username=username, limit=1)
        return
    fields = native_outcome_fields(status, error_code)
    if fields is not None:
        record_diagnostic(username=username, **fields)


def record_agent_friction(
    *,
    username: str,
    signal: str,
    workflow: str = "",
    response_mode: str = "",
    tool_count: int = 0,
    tool_name: str = "",
    error_code: str = "",
) -> None:
    """Record only known runtime signals and allowlisted structural context."""
    if _safe_friction_value("gap_code", signal) is None:
        return
    record_diagnostic(
        username=username,
        kind="agent_quality_friction",
        severity="warning",
        component="prism-native",
        message="Agent friction: " + signal,
        version=APP_VERSION,
        context={
            "source": "prism-native",
            "gap_code": signal,
            "workflow": workflow,
            "response_mode": response_mode,
            "tool_count": tool_count,
            "tool_name": tool_name,
            "error_code": error_code,
        },
    )


def _diagnostic_rows(status: str = "open", limit: int = 100) -> list[dict[str, Any]]:
    where = "resolved_at IS NULL" if status != "resolved" else "resolved_at IS NOT NULL"
    with get_db() as db:
        rows = db.execute(
            f"""SELECT * FROM diagnostic_events WHERE {where}
                ORDER BY last_seen DESC LIMIT ?""",
            [max(1, min(500, limit))],
        ).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        try:
            item["context"] = json.loads(item.pop("context_json") or "{}")
        except (TypeError, ValueError):
            item["context"] = {}
            item.pop("context_json", None)
        out.append(item)
    return out


def _release_identity() -> dict[str, str]:
    release = release_payload()
    return {
        "version": release["version"],
        "deployed_revision": release["deployed_revision"],
    }


def _version_scope(event: dict, current_version: str) -> str:
    if not event.get("version"):
        return "unattributed"
    return "current_version" if event["version"] == current_version else "historical_version"


def _request_classification(item: dict) -> str:
    status = item.get("meta", {}).get("status_code")
    if status in (401, 403) and not item.get("username"):
        return "anonymous_access_denied"
    if status == 404 and not item.get("username"):
        return "anonymous_not_found"
    if isinstance(status, int) and status >= 500:
        return "server_failure"
    return "needs_review"


def build_iteration_digest(*, include_historical: bool = False, limit: int = 200) -> dict:
    with get_db() as db:
        return _build_iteration_digest(connection=db, include_historical=include_historical, limit=limit)


class _IterationDigestQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    include_historical: bool = False
    limit: int = Field(default=200, ge=1, le=500)


class _ResolveBatchRequest(ClosedModel):
    ids: list[Annotated[int, Field(gt=0, le=2**63 - 1)]] = Field(min_length=1, max_length=500)


class _AcknowledgeRequest(ClosedModel):
    include_historical: bool = True
    advance_activity_watermark: bool = True


@router.post("/api/diagnostics/client")
async def capture_client_diagnostic(request: Request):
    username = require_auth(request)
    if not check_rate_limit(f"diagnostics:{username}", 60, 60):
        raise HTTPException(429, "diagnostic rate limit exceeded")
    try:
        payload = DiagnosticEventRequest(**((await request.json()) or {}))
    except Exception as exc:
        raise HTTPException(422, validation_error_message(exc))
    if payload.kind not in {
        "js_error",
        "promise_rejection",
        "render_object_artifact",
        "chart_blank",
        "blank_panel",
        "api_network_error",
        "api_http_5xx",
    }:
        raise HTTPException(422, "client diagnostic kind invalid")
    event_id = record_diagnostic(
        username=username,
        kind=payload.kind,
        severity=payload.severity,
        component=payload.component or "",
        page=payload.page or "",
        message=payload.message,
        stack=payload.stack or "",
        version=payload.version or "",
        context=payload.context,
        _origin="client",
    )
    return {"ok": True, "id": event_id}


@router.get("/api/admin/diagnostics")
async def list_diagnostics(request: Request, status: str = "open", limit: int = 100):
    require_admin(request)
    rows = _diagnostic_rows(status, limit)
    identity = _release_identity()
    for row in rows:
        row["version_scope"] = _version_scope(row, identity["version"])
    stats = {"critical": 0, "error": 0, "warning": 0, "occurrences": 0}
    for row in rows:
        severity = row.get("severity") or "error"
        if severity in stats:
            stats[severity] += 1
        stats["occurrences"] += int(row.get("occurrences") or 1)
    return {"status": status, "events": rows, "stats": stats, "release": identity}


@router.post("/api/admin/diagnostics/{event_id}/resolve")
async def resolve_diagnostic(event_id: int, request: Request):
    require_admin(request)
    with get_db() as db:
        cur = db.execute(
            "UPDATE diagnostic_events SET resolved_at=? WHERE id=? AND resolved_at IS NULL",
            [int(time.time()), event_id],
        )
    if not cur.rowcount:
        raise HTTPException(404, "diagnostic event not found")
    return {"ok": True}


@router.get("/api/admin/diagnostics/iteration-digest")
async def iteration_digest(request: Request, query: Annotated[_IterationDigestQuery, Query()]):
    require_admin(request)
    return build_iteration_digest(include_historical=query.include_historical, limit=query.limit)


@router.post("/api/admin/diagnostics/resolve-batch")
async def resolve_diagnostics_batch(request: Request):
    require_admin(request)
    payload = await read_model_body(request, _ResolveBatchRequest)
    placeholders = ",".join("?" for _ in payload.ids)
    with get_db() as db:
        cur = db.execute(
            f"UPDATE diagnostic_events SET resolved_at=? WHERE id IN ({placeholders}) AND resolved_at IS NULL",
            [int(time.time()), *payload.ids],
        )
    return {"ok": True, "resolved": cur.rowcount}


@router.post("/api/admin/diagnostics/acknowledge")
async def acknowledge_diagnostics(request: Request):
    username = require_admin(request)
    actor = getattr(request.state, "ops_principal", username)
    payload = await read_model_body(request, _AcknowledgeRequest, allow_empty=True)
    now = int(time.time())
    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        with db:
            resolved = db.execute(
                """UPDATE diagnostic_events SET resolved_at=?
                   WHERE resolved_at IS NULL AND (? OR version=?)""",
                [now, payload.include_historical, APP_VERSION],
            ).rowcount
            if payload.advance_activity_watermark:
                db.execute(
                    """INSERT INTO diagnostics_digest_state (scope, acked_activity_id, acked_at, acked_by)
                       VALUES ('global', (SELECT COALESCE(MAX(id), 0) FROM activity_events), ?, ?)
                       ON CONFLICT(scope) DO UPDATE SET acked_activity_id=excluded.acked_activity_id,
                           acked_at=excluded.acked_at, acked_by=excluded.acked_by""",
                    [now, actor],
                )
            watermark = acked_activity_id(db)
            digest = _build_iteration_digest(connection=db, include_historical=payload.include_historical)
    return {"ok": True, "resolved": resolved, "acked_activity_id": watermark, "iteration_digest": digest}


@router.get("/api/admin/diagnostics/bundle")
async def diagnostic_bundle(request: Request, limit: int = 100):
    require_admin(request)
    with get_db() as db:
        failed = db.execute(
            """SELECT created_at, username, feature, action, target_type, target_id,
                      duration_ms, request_id, meta_json
               FROM activity_events WHERE status='failed'
               ORDER BY created_at DESC LIMIT 80"""
        ).fetchall()
    failed_requests = []
    for row in failed:
        item = dict(row)
        try:
            item["meta"] = json.loads(item.pop("meta_json") or "{}")
        except (TypeError, ValueError):
            item["meta"] = {}
            item.pop("meta_json", None)
        if not isinstance(item["meta"], dict):
            item["meta"] = {}
        item["classification"] = _request_classification(item)
        failed_requests.append(item)
    identity = _release_identity()
    anomalies = _diagnostic_rows("open", limit)
    scopes = {"current_version": 0, "historical_version": 0, "unattributed": 0}
    request_counts: dict[str, int] = {}
    for item in anomalies:
        item["version_scope"] = _version_scope(item, identity["version"])
        scopes[item["version_scope"]] += 1
    for item in failed_requests:
        label = item["classification"]
        request_counts[label] = request_counts.get(label, 0) + 1
    return {
        "schema": "prism-codex-diagnostics-v1",
        "generated_at": int(time.time()),
        "release": identity,
        "privacy": "No prompts, passwords, API keys, cookies, or request bodies are collected.",
        "triage": {
            "anomaly_version_counts": scopes,
            "recent_request_counts": request_counts,
            "request_sample_limit": 80,
            "notes": [
                "Anonymous 401/403 are access denials; anonymous 404 need context, not automatic bug fixes.",
                "Historical or unattributed anomalies require retesting; absence of recurrence is not a verified fix.",
                "Version scope compares version labels, not exact revision identity.",
            ],
        },
        "open_anomalies": anomalies,
        "recent_failed_requests": failed_requests,
        "iteration_digest": build_iteration_digest(),
    }
