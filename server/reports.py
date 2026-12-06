"""Saved report library endpoints and persistence helpers."""

from __future__ import annotations

import json
import secrets
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from .auth import require_account_context, require_active_account, require_auth
from .database import get_db
from .models import (
    SavedReportArchiveRequest,
    SavedReportCreateRequest,
    SavedReportSaveRequest,
    validation_error_message,
)
from .source_urls import source_display_payload

router = APIRouter(prefix="/api")


def _text_from_value(value: Any) -> str:
    """Extract readable text from Claude/content blocks without stringifying objects."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.replace("[object Object]", "").strip()
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, list):
        return "\n".join(x for x in (_text_from_value(item) for item in value) if x).strip()
    if isinstance(value, dict):
        if value.get("type") == "tool_use":
            return ""
        if value.get("type") == "text" and "text" in value:
            return _text_from_value(value.get("text"))
        if value.get("type") == "thinking" and "thinking" in value:
            return _text_from_value(value.get("thinking"))
        if value.get("type") == "tool_result" and "content" in value:
            return _text_from_value(value.get("content"))
        message = value.get("message")
        if isinstance(message, dict) and "content" in message:
            return _text_from_value(message.get("content"))
        for key in (
            "markdown",
            "text",
            "content",
            "summary",
            "thesis",
            "verdict_summary",
            "final_decision",
            "rationale",
            "decision",
            "plan",
            "output",
            "description",
        ):
            if key in value:
                text = _text_from_value(value.get(key))
                if text:
                    return text
        parts: list[str] = []
        for key, child in value.items():
            if key in {"id", "type", "role", "name", "source_id", "conv_id", "created_at", "updated_at"}:
                continue
            text = _text_from_value(child)
            if text:
                parts.append(text)
        return "\n".join(parts).strip()
    return str(value).replace("[object Object]", "").strip()


_REPORT_TEXT_KEYS = {
    "markdown",
    "text",
    "content",
    "summary",
    "thesis",
    "verdict_summary",
    "final_decision",
    "final_trade_decision",
    "trader_plan",
    "trade_plan",
    "decision",
    "rationale",
    "reason",
    "plan",
    "output",
    "description",
    "question",
}


def _sanitize_report_value(value: Any, *, force_text: bool = False) -> Any:
    """Clean report JSON before storing/returning it.

    Older chat snapshots can contain Claude content blocks or browser-stringified
    object artifacts. Report details should never render raw objects, but we also
    keep structured metric dictionaries intact when they are useful data.
    """
    if force_text:
        return _text_from_value(value)
    if value is None:
        return None
    if isinstance(value, str):
        return value.replace("[object Object]", "").strip()
    if isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, list):
        out = []
        for item in value:
            cleaned = _sanitize_report_value(item)
            if cleaned in ("", [], {}):
                continue
            out.append(cleaned)
        return out
    if isinstance(value, dict):
        typ = value.get("type")
        if typ == "tool_use":
            return ""
        if typ in {"text", "thinking", "tool_result"}:
            return _text_from_value(value)
        out = {}
        for key, child in value.items():
            cleaned = _sanitize_report_value(child, force_text=key in _REPORT_TEXT_KEYS)
            if cleaned in ("", [], {}):
                continue
            out[str(key)] = cleaned
        return out
    return str(value).replace("[object Object]", "").strip()


def _sanitize_report_payload(report: Any) -> dict:
    if not isinstance(report, dict):
        text = _text_from_value(report)
        return {"final_decision": text} if text else {}
    cleaned = _sanitize_report_value(report)
    return cleaned if isinstance(cleaned, dict) else {}


def _compact_summary(report: Any) -> str:
    if not isinstance(report, dict):
        return ""
    structured = report.get("structured") if isinstance(report.get("structured"), dict) else {}
    for value in (
        structured.get("thesis"),
        structured.get("verdict_summary"),
        report.get("summary"),
        report.get("question"),
        report.get("final_decision"),
        report.get("trader_plan"),
    ):
        text = _text_from_value(value)
        if text:
            return " ".join(text.split())[:240]
    return ""


def _signal_from(report: Any, fallback: str = "") -> str:
    if isinstance(report, dict):
        structured = report.get("structured") if isinstance(report.get("structured"), dict) else {}
        for value in (structured.get("signal"), report.get("signal"), fallback):
            text = _text_from_value(value)
            if text:
                return text.splitlines()[0].strip()[:32]
    return _text_from_value(fallback)[:32]


def save_report_snapshot(username: str, payload: dict) -> dict:
    """Save one immutable source revision; repeat saves return the same snapshot."""
    report = _sanitize_report_payload(payload.get("report") or {})
    now = int(time.time())
    source = (payload.get("source") or "manual").strip()[:32]
    source_id = (payload.get("source_id") or "").strip()[:128] or None
    ticker = (payload.get("ticker") or "").strip()[:32]
    name = (payload.get("name") or "").strip()[:80]
    signal = _signal_from(report, payload.get("signal") or "")
    summary = (_text_from_value(payload.get("summary")) or _compact_summary(report)).strip()[:500]
    title = _text_from_value(payload.get("title") or "").strip()
    if not title:
        title = " ".join(x for x in [ticker, name, signal] if x) or "Untitled Report"
    title = title[:160]
    report_json = json.dumps(report, ensure_ascii=False, separators=(",", ":"))

    with get_db() as db:
        if (
            payload.get("conv_id")
            and not db.execute(
                "SELECT id FROM conversations WHERE id=? AND username=? AND deleted_at IS NULL",
                [payload["conv_id"], username],
            ).fetchone()
        ):
            raise HTTPException(404, "会话不存在或不可访问")
        existing = None
        if source_id:
            existing = db.execute(
                "SELECT id FROM saved_reports WHERE username=? AND source=? AND source_id=?",
                [username, source, source_id],
            ).fetchone()
        if existing:
            rid = existing["id"]
            # A follow-up must use its new run/attempt ID. Repeated reads and
            # saves cannot rewrite the previous report, timestamps or evidence.
        else:
            rid = secrets.token_hex(12)
            db.execute(
                """
                INSERT INTO saved_reports
                    (id, username, source, source_id, conv_id, ticker, name, title,
                     signal, summary, report_json, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                [
                    rid,
                    username,
                    source,
                    source_id,
                    payload.get("conv_id"),
                    ticker,
                    name,
                    title,
                    signal,
                    summary,
                    report_json,
                    now,
                    now,
                ],
            )
    saved = get_saved_report(username, rid)
    if not saved:
        raise HTTPException(500, "saved report missing after write")
    return saved


def list_saved_reports(username: str, limit: int = 50) -> list[dict]:
    limit = max(1, min(int(limit or 50), 200))
    with get_db() as db:
        rows = db.execute(
            """
            SELECT id, source, source_id, conv_id, ticker, name, title, signal,
                   summary, created_at, updated_at
            FROM saved_reports
            WHERE username=?
            ORDER BY updated_at DESC, created_at DESC
            LIMIT ?
            """,
            [username, limit],
        ).fetchall()
    return [dict(row) for row in rows]


def list_saved_reports_for_conv(username: str, conv_id: str, limit: int = 50) -> list[dict]:
    limit = max(1, min(int(limit or 50), 200))
    with get_db() as db:
        rows = db.execute(
            """
            SELECT id, source, source_id, conv_id, ticker, name, title, signal,
                   summary, created_at, updated_at
            FROM saved_reports
            WHERE username=? AND conv_id=?
            ORDER BY updated_at DESC, created_at DESC
            LIMIT ?
            """,
            [username, conv_id, limit],
        ).fetchall()
    return [dict(row) for row in rows]


def get_saved_report(username: str, report_id: str) -> dict | None:
    with get_db() as db:
        row = db.execute(
            "SELECT * FROM saved_reports WHERE id=? AND username=?",
            [report_id, username],
        ).fetchone()
    if not row:
        return None
    out = dict(row)
    try:
        out["report"] = _sanitize_report_payload(json.loads(out.pop("report_json") or "{}"))
    except json.JSONDecodeError:
        out["report"] = {}
    return out


def delete_saved_report(username: str, report_id: str) -> bool:
    with get_db() as db:
        cur = db.execute(
            "DELETE FROM saved_reports WHERE id=? AND username=?",
            [report_id, username],
        )
    return cur.rowcount > 0


def _archive_message(username: str, run_id: str) -> dict:
    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            require_active_account(db, username)
            row = db.execute(
                """
                SELECT n.conv_id, n.question, n.model_id, m.content
                FROM native_agent_dialogues d
                JOIN native_agent_runs n ON n.run_id=d.run_id
                    AND n.username=d.username AND n.conv_id=d.conv_id
                JOIN conversations c ON c.id=d.conv_id AND c.username=d.username
                JOIN messages m ON m.id=d.assistant_message_id AND m.conv_id=d.conv_id
                WHERE d.run_id=? AND d.username=? AND c.deleted_at IS NULL AND m.role='assistant'
                """,
                [run_id, username],
            ).fetchone()
            if not row:
                raise HTTPException(404, "回复不存在或不可访问")
            revision = db.execute(
                """
                SELECT v.revision_id, json_extract(v.payload, '$.acceptance_status') AS status
                FROM research_revisions v JOIN research_runs r ON r.run_id=v.run_id
                WHERE v.run_id=? AND r.username=? AND r.conv_id=?
                """,
                [run_id, username, row["conv_id"]],
            ).fetchone()
            message = json.loads(row["content"])
            agent = message.get("native_agent") or {}
            text = _text_from_value(message.get("text"))
            # A normal reply can finish with evidence gaps in its research revision.
            if (
                not text
                or agent.get("status") != "completed"
                or not revision
                or revision["status"] not in {"completed", "partial"}
            ):
                raise HTTPException(409, "该回复尚未完成或无法归档")
            saved = save_report_snapshot(
                username,
                source_display_payload(
                    {
                        "source": "native-agent",
                        "source_id": run_id,
                        "conv_id": row["conv_id"],
                        "title": row["question"][:100],
                        "summary": text[:240],
                        "report": {
                            "question": row["question"],
                            "final_decision": text,
                            "status": revision["status"],
                            "run_id": run_id,
                            "model": row["model_id"],
                            "research": message.get("research"),
                            "references": message.get("refs"),
                            "research_revision_id": revision["revision_id"],
                        },
                    }
                ),
            )
            db.execute("COMMIT")
            return saved
        except BaseException:
            db.execute("ROLLBACK")
            raise


@router.post("/reports/archive-message")
async def api_archive_message(request: Request):
    username = require_auth(request)
    require_account_context(request, username)
    try:
        req = SavedReportArchiveRequest.model_validate(await request.json())
    except Exception as exc:
        raise HTTPException(422, validation_error_message(exc)) from None
    return {"ok": True, "report": _archive_message(username, req.run_id)}


@router.get("/reports/library")
async def api_list_saved_reports(request: Request, limit: int = 50):
    username = require_auth(request)
    return {"reports": list_saved_reports(username, limit=limit)}


@router.post("/reports/library")
async def api_create_saved_report(request: Request):
    username = require_auth(request)
    try:
        body = await request.json()
        req = SavedReportCreateRequest(**(body or {}))
    except Exception as exc:
        raise HTTPException(422, validation_error_message(exc))
    # Only trusted, owner-scoped producers can reserve a server research ID.
    # Otherwise a client could preempt Chat's immutable run snapshot.
    if req.source != "manual":
        raise HTTPException(422, "研究来源由服务端保存；此接口仅接受手动笔记")
    payload = req.model_dump()
    payload["report"] = _manual_report(payload["report"])
    payload["report"]["evidence_status"] = "user_supplied_unverified"
    saved = save_report_snapshot(username, payload)
    return {"ok": True, "report": saved}


def _manual_report(value):
    """User notes cannot mint server evidence IDs, receipts or verification state."""
    reserved = {
        "research",
        "_analysis_meta",
        "research_run_id",
        "research_revision_id",
        "run_id",
        "claim_id",
        "passage_id",
        "document_id",
        "tool_call_id",
        "citation_status",
        "semantic_status",
        "evidence_status",
        "verification_status",
        "source_kind",
        "source_id",
    }
    if isinstance(value, dict):
        return {key: _manual_report(child) for key, child in value.items() if key not in reserved}
    if isinstance(value, list):
        return [_manual_report(child) for child in value]
    return value


@router.get("/reports/library/{report_id}")
async def api_get_saved_report(report_id: str, request: Request):
    username = require_auth(request)
    saved = get_saved_report(username, report_id)
    if not saved:
        raise HTTPException(404, "report not found")
    return saved


@router.delete("/reports/library/{report_id}")
async def api_delete_saved_report(report_id: str, request: Request):
    username = require_auth(request)
    if not delete_saved_report(username, report_id):
        raise HTTPException(404, "report not found")
    return {"ok": True}


@router.post("/analysis/{analysis_id}/save-report")
async def api_save_analysis_report(analysis_id: str, request: Request):
    username = require_auth(request)
    try:
        body = await request.json()
        req = SavedReportSaveRequest(**(body or {}))
    except Exception as exc:
        raise HTTPException(422, validation_error_message(exc))

    saved = save_completed_analysis(username, analysis_id, title=req.title or "", summary=req.summary or "")
    return {"ok": True, "report": saved}


def save_completed_analysis(
    username: str, analysis_id: str, *, title: str = "", summary: str = "", conv_id: str | None = None
) -> dict:
    """Read through the durable owner-scoped service, including after restart."""
    from .analysis_engine import get_analysis_record

    entry = get_analysis_record(analysis_id, username)
    if not entry:
        raise HTTPException(404, "analysis not found")
    if entry.get("status") != "done" or not entry.get("report"):
        raise HTTPException(409, "analysis report is not ready")
    report = entry["report"]
    return save_report_snapshot(
        username,
        {
            "source": "analysis",
            "source_id": analysis_id,
            "conv_id": conv_id,
            "ticker": entry.get("ticker") or "",
            "name": entry.get("name") or "",
            "title": title,
            "signal": entry.get("signal") or report.get("signal") or "",
            "summary": summary,
            "report": report,
        },
    )
