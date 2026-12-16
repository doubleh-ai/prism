"""Optional federated multi-seat advisory engine client (HMAC-authenticated SSE)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timedelta
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import config
from .agent import store
from .agent.public_text import public_answer_text
from .agent.runtime import Active, Outcome, _save_assistant_message
from .database import get_db
from .source_urls import redact_source_text

log = logging.getLogger(__name__)

_USD_CNY_REF = 7.24
_DIGEST_CACHE: dict[str, Any] = {"url": "", "ts": 0.0, "data": None}
_CUSTOM_TRANSPORT: Any = None


def team_engine_configured() -> bool:
    """Return True when an external multi-seat advisory engine URL & secret are set."""
    url = str(getattr(config, "TEAM_ENGINE_URL", "") or "").strip().rstrip("/")
    secret = str(getattr(config, "TEAM_ENGINE_SECRET", "") or "").strip()
    return bool(url.startswith(("http://", "https://")) and len(secret) >= 32)


def sign_team_engine_headers(
    *,
    method: str,
    path: str,
    body_bytes: bytes = b"",
    timestamp: str | None = None,
) -> dict[str, str]:
    """Generate HMAC-SHA256 anti-replay headers for the federated team bridge."""
    secret = str(getattr(config, "TEAM_ENGINE_SECRET", "") or "").strip()
    ts = str(timestamp or int(time.time()))
    body_hash = hashlib.sha256(body_bytes).hexdigest()
    canonical = f"{ts}.{method.upper()}.{path}.{body_hash}".encode()
    signature = hmac.new(secret.encode(), canonical, hashlib.sha256).hexdigest()
    return {
        "X-Team-Timestamp": ts,
        "X-Team-Body-Sha256": body_hash,
        "X-Team-Signature": signature,
    }


class _UsageMonth(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    month: str = Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")
    today_turns: int = Field(ge=0)
    turns: int = Field(ge=0)
    legacy_turns: int = Field(ge=0)
    calls: int = Field(ge=0)
    pending_calls: int = Field(ge=0)
    estimated_calls: int = Field(ge=0)
    confirmed_cny: float = Field(ge=0)
    held_cny: float = Field(ge=0)


class _ClientUsage(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    client_id: str
    access_tier: str
    as_of: str
    current: _UsageMonth
    prior_holds: list[_UsageMonth]


def _team_budget_cny(monthly_usd):
    return round(float(monthly_usd) * _USD_CNY_REF, 2) if monthly_usd is not None else None


async def fetch_client_usage(username: str, entitlement: dict, quota: dict) -> dict:
    """Read the authenticated customer's statement without using the shared routing cache."""
    if not entitlement["authorized"]:
        return {"status": "disabled"}
    unavailable = {"status": "unavailable"}
    if not entitlement["enabled"] or not team_engine_configured():
        return unavailable
    path = "/api/bridge/client-usage"
    tier = entitlement["tier"]
    raw = json.dumps({"client_id": username, "access_tier": tier}, ensure_ascii=False).encode()
    headers = sign_team_engine_headers(method="POST", path=path, body_bytes=raw)
    try:
        async with (
            asyncio.timeout(2),
            httpx.AsyncClient(transport=_CUSTOM_TRANSPORT, timeout=1.5, trust_env=False) as client,
        ):
            response = await client.post(
                str(config.TEAM_ENGINE_URL).strip().rstrip("/") + path,
                content=raw,
                headers={**headers, "Content-Type": "application/json"},
            )
        if response.status_code != 200:
            return unavailable
        data = _ClientUsage.model_validate_json(response.content)
        stamp = datetime.fromisoformat(data.as_of)
        months = [row.month for row in data.prior_holds]
        if (
            data.client_id != username
            or data.access_tier != tier
            or stamp.utcoffset() != timedelta(hours=8)
            or data.current.month != stamp.strftime("%Y-%m")
            or len(set(months)) != len(months)
            or any(m >= data.current.month for m in months)
            or any(
                row.today_turns > row.turns
                or row.legacy_turns > row.turns
                or not row.estimated_calls <= row.pending_calls <= row.calls
                for row in [data.current, *data.prior_holds]
            )
        ):
            return unavailable
    except (httpx.HTTPError, TimeoutError, ValueError, OSError, httpx.InvalidURL):
        return unavailable
    return {
        "status": "available",
        "daily_turns_limit": quota["daily_calls_limit"],
        "monthly_budget_cny": _team_budget_cny(quota["monthly_budget_usd"]),
        **data.model_dump(exclude={"client_id", "access_tier"}),
    }


def _sanitize_ui_value(value: Any, depth: int = 0) -> Any:
    if depth > 6:
        return None
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, list):
        return [_sanitize_ui_value(item, depth + 1) for item in value[:32]]
    if isinstance(value, dict):
        clean: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            normalized = "".join(ch for ch in key_str.lower() if ch.isalnum())
            if normalized in store._PRIVATE_KEYS or key_str.startswith("_"):
                continue
            clean[key_str] = _sanitize_ui_value(v, depth + 1)
        return clean
    return str(value)


async def fetch_team_routing_digest(*, transport: Any = None) -> dict[str, Any] | None:
    """Fetch a compact 15-seat routing & budget digest when the team engine is configured."""
    if not team_engine_configured():
        return None
    url = str(config.TEAM_ENGINE_URL).strip().rstrip("/")
    eff_transport = transport if transport is not None else _CUSTOM_TRANSPORT
    now = time.monotonic()
    if (
        eff_transport is None
        and _DIGEST_CACHE["url"] == url
        and _DIGEST_CACHE["data"] is not None
        and now - float(_DIGEST_CACHE["ts"]) < 30.0
    ):
        return _DIGEST_CACHE["data"]
    path = "/api/bridge/routing-digest"
    headers = sign_team_engine_headers(method="GET", path=path, body_bytes=b"")
    try:
        async with httpx.AsyncClient(timeout=5.0, transport=eff_transport) as client:
            resp = await client.get(f"{url}{path}", headers=headers)
        if resp.status_code != 200:
            return None
        data = resp.json()
        if isinstance(data, dict) and eff_transport is None:
            _DIGEST_CACHE.update({"url": url, "ts": now, "data": data})
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _seat_card_from_seat(seat: dict[str, Any]) -> dict[str, Any]:
    speaker = str(seat.get("speaker_name_cn") or seat.get("name") or seat.get("seat_id") or "")
    seat_title = str(seat.get("seat_title_cn") or "").strip()
    if not seat_title and "·" in speaker:
        seat_title, speaker = [part.strip() for part in speaker.split("·", 1)]
    content = str(seat.get("summary_cn") or seat.get("content_cn") or "").strip()
    first_line = next((line.strip() for line in content.splitlines() if line.strip()), "")
    return {
        "seat_id": str(seat.get("seat_id") or ""),
        "speaker_name_cn": speaker or str(seat.get("seat_id") or "投研席位"),
        "seat_title_cn": seat_title,
        "animal_id": str(seat.get("animal_id") or ""),
        "stance": str(seat.get("stance") or "neutral"),
        "stance_cn": str(seat.get("stance_cn") or ""),
        "source": str(seat.get("source") or ""),
        "model_id": str(seat.get("model_id") or ""),
        "summary_cn": first_line[:220],
    }


def _build_team_meta(
    *,
    triage_level: str,
    reason_cn: str,
    seats: list[dict[str, Any]] | None = None,
    summary: Any = None,
    triage_label_cn: str = "",
) -> dict[str, Any]:
    meta: dict[str, Any] = dict(summary) if isinstance(summary, dict) else {}
    if triage_level and not meta.get("triage_level"):
        meta["triage_level"] = triage_level
    if triage_label_cn and not meta.get("triage_label_cn"):
        meta["triage_label_cn"] = triage_label_cn
    if reason_cn and not meta.get("reason_cn"):
        meta["reason_cn"] = reason_cn
    if seats and not meta.get("seats"):
        meta["seats"] = [
            str(item.get("seat_id") or "") for item in seats if isinstance(item, dict) and item.get("seat_id")
        ]
    return meta


def _advisory_context(user: str, run: dict) -> list[dict[str, str]]:
    """Only forward the last two completed advisory exchanges in this owned dialogue."""
    with get_db() as db:
        rows = db.execute(
            """SELECT q.content, json_extract(a.content,'$.text')
               FROM native_agent_dialogues d
               JOIN conversations c ON c.id=d.conv_id AND c.username=d.username
               JOIN users u ON u.username=d.username
               JOIN native_agent_runs r ON r.run_id=d.run_id AND r.username=d.username
               JOIN messages q ON q.id=d.user_message_id AND q.conv_id=d.conv_id
               JOIN messages a ON a.id=d.assistant_message_id AND a.conv_id=d.conv_id
               WHERE d.username=? AND d.conv_id=? AND c.deleted_at IS NULL AND u.disabled_at IS NULL
                 AND r.status='completed' AND q.role='user' AND a.role='assistant'
                 AND a.id < (SELECT user_message_id FROM native_agent_dialogues
                             WHERE run_id=? AND username=d.username AND conv_id=d.conv_id)
                 AND CASE WHEN json_valid(a.content) THEN
                     json_extract(a.content,'$.native_agent.engine')='team-advisory' ELSE 0 END
               ORDER BY a.id DESC LIMIT 2""",
            (user, run["conv_id"], run["run_id"]),
        ).fetchall()
    history = []
    for question, reply in reversed(rows):
        if not isinstance(reply, str) or "附图瞬时识别摘要" in question or "data:image/" in question:
            continue
        pair = [
            redact_source_text(public_answer_text(item) or "").strip()[:180] for item in (question, reply)
        ]
        if all(pair):
            history.extend(
                {"sender_kind": role, "content_cn": content}
                for role, content in zip(("user", "assistant"), pair, strict=True)
            )
    return history


def start_federated_team_run(
    *,
    manager,
    service,
    user: str,
    run: dict,
    req,
    entitlement: dict[str, Any],
    parent,
    quota_cfg: dict[str, Any] | None = None,
    transport: Any = None,
) -> None:
    """Execute a federated multi-seat advisory turn on Prism's durable run store."""
    run_id = run["run_id"]
    if run_id in service.active or run["status"] in store.TERMINAL:
        return
    cancel = asyncio.Event()

    async def execute(lease):
        outcome = Outcome(user, run_id, lease.id, "failed")
        claimed = await run_in_threadpool(store.claim_run, user, run_id, lease.id)
        if not claimed:
            outcome.observer_only = True
            return outcome

        if not team_engine_configured():
            outcome.status = "failed"
            outcome.error_code = "team_engine_unconfigured"
            outcome.text = "多席位投研顾问引擎尚未配置。"
            return outcome

        base_url = str(config.TEAM_ENGINE_URL).strip().rstrip("/")
        path = "/api/bridge/prism-agent"
        q_cfg = quota_cfg or {}
        unlimited = bool(q_cfg.get("unlimited_quota"))
        daily_cap = None if unlimited else q_cfg.get("daily_calls_limit")
        monthly_usd = None if unlimited else q_cfg.get("monthly_budget_usd")
        monthly_cny = _team_budget_cny(monthly_usd)
        tier = str(entitlement.get("tier") or "studio_vip")
        engine_id = "team-owner" if tier == "studio_owner" else "team-advisory"
        payload = {
            "client_id": user,
            "request_id": run_id,
            "conv_id": run["conv_id"],
            "history": await run_in_threadpool(_advisory_context, user, run) if tier == "studio_vip" else [],
            "access_tier": tier,
            "message": str(run["question"]),
            "mode": str(getattr(req, "team_mode", None) or "auto"),
            "target_seat": getattr(req, "target_seat", None),
            "page_context": dict(getattr(req, "page_context", None) or {}),
            "daily_calls_limit": daily_cap,
            "monthly_budget_cny": monthly_cny,
        }
        body_bytes = json.dumps(payload, ensure_ascii=False).encode()
        headers = {
            "Content-Type": "application/json",
            **sign_team_engine_headers(method="POST", path=path, body_bytes=body_bytes),
        }
        eff_transport = transport if transport is not None else _CUSTOM_TRANSPORT
        timeout_sec = float(getattr(config, "TEAM_ENGINE_TIMEOUT_SECONDS", 45.0) or 45.0)

        accumulated_seats: list[dict[str, Any]] = []
        accumulated_cards: list[dict[str, Any]] = []
        done_frame: dict[str, Any] | None = None
        err_frame: dict[str, Any] | None = None

        try:
            async with (
                httpx.AsyncClient(timeout=timeout_sec, transport=eff_transport) as client,
                client.stream("POST", f"{base_url}{path}", content=body_bytes, headers=headers) as resp,
            ):
                if resp.status_code != 200:
                    outcome.status = "failed"
                    outcome.error_code = f"team_bridge_http_{resp.status_code}"
                    outcome.text = f"多席位投研引擎返回异常状态（HTTP {resp.status_code}）。"
                    return outcome

                data_lines: list[str] = []

                async def handle_block(lines: list[str]) -> None:
                    nonlocal done_frame, err_frame
                    if not lines:
                        return
                    raw_json = "\n".join(lines).strip()
                    if not raw_json or raw_json == "[DONE]":
                        return
                    frame = json.loads(raw_json)
                    if not isinstance(frame, dict):
                        return
                    ev = str(frame.get("event") or "")
                    if ev == "status":
                        activity_cn = str(frame.get("activity_cn") or "多席位投研协同研判中…")
                        triage = str(frame.get("triage_level") or "")
                        team_meta = _sanitize_ui_value(
                            _build_team_meta(
                                triage_level=triage,
                                reason_cn=activity_cn,
                                seats=accumulated_seats,
                                triage_label_cn=str(frame.get("triage_label_cn") or ""),
                            )
                        )
                        await run_in_threadpool(
                            store.append_event,
                            user,
                            run_id,
                            {
                                "type": "team_status",
                                "status": "running",
                                "ui": {
                                    "engine": engine_id,
                                    "status": activity_cn,
                                    "triage_level": triage,
                                    "team_meta": team_meta,
                                },
                            },
                        )
                    elif ev == "seat_message" and isinstance(frame.get("seat"), dict):
                        seat_clean = _sanitize_ui_value(frame["seat"])
                        accumulated_seats.append(seat_clean)
                        raw_card = frame.get("seat_card")
                        card_clean = _sanitize_ui_value(
                            raw_card if isinstance(raw_card, dict) else _seat_card_from_seat(seat_clean)
                        )
                        accumulated_cards.append(card_clean)
                        triage = str(frame.get("triage_level") or "")
                        await run_in_threadpool(
                            store.append_event,
                            user,
                            run_id,
                            {
                                "type": "team_seat",
                                "status": "running",
                                "ui": {
                                    "engine": engine_id,
                                    "team_seats": list(accumulated_seats),
                                    "seat_card": card_clean,
                                    "seat_cards": list(accumulated_cards),
                                    "triage_level": triage,
                                    "team_meta": _sanitize_ui_value(
                                        _build_team_meta(
                                            triage_level=triage,
                                            reason_cn=str(frame.get("activity_cn") or ""),
                                            seats=accumulated_seats,
                                        )
                                    ),
                                },
                            },
                        )
                    elif ev == "error":
                        err_frame = frame
                    elif ev == "done":
                        done_frame = frame

                async for line in resp.aiter_lines():
                    if cancel.is_set() or await run_in_threadpool(store.is_cancelled, user, run_id):
                        outcome.status = "cancelled"
                        outcome.text = "本轮研究已停止，进度已保存"
                        return outcome
                    if line.startswith("data:"):
                        data_lines.append(line[5:].lstrip())
                    elif line == "":
                        await handle_block(data_lines)
                        data_lines.clear()
                await handle_block(data_lines)

            if err_frame and (not done_frame or err_frame.get("error_code")):
                code = str(err_frame.get("error_code") or "team_engine_error")
                msg = str(err_frame.get("message_cn") or "多席位投研研判未完成。")
                outcome.status = "failed"
                outcome.error_code = code if store._ERROR_CODE.fullmatch(code) else "team_engine_error"
                outcome.text = msg
                return outcome

            if not done_frame:
                outcome.status = "failed"
                outcome.error_code = "team_empty_stream"
                outcome.text = "多席位投研引擎未返回完整结论。"
                return outcome

            final_text = str(done_frame.get("content") or "").strip()
            final_seats = _sanitize_ui_value(done_frame.get("team_seats") or accumulated_seats)
            raw_cards = done_frame.get("seat_cards")
            if isinstance(raw_cards, list) and raw_cards:
                final_cards = _sanitize_ui_value(raw_cards)
            elif accumulated_cards:
                final_cards = list(accumulated_cards)
            elif isinstance(final_seats, list):
                final_cards = [_seat_card_from_seat(item) for item in final_seats if isinstance(item, dict)]
            else:
                final_cards = []
            team_summary = _sanitize_ui_value(done_frame.get("team_summary"))
            wb_actions = _sanitize_ui_value(done_frame.get("workbench_actions") or [])
            triage = str(done_frame.get("triage_level") or "")
            team_meta = _sanitize_ui_value(
                _build_team_meta(
                    triage_level=triage,
                    reason_cn=str(
                        (team_summary or {}).get("conclusion") if isinstance(team_summary, dict) else ""
                    ),
                    seats=final_seats if isinstance(final_seats, list) else None,
                    summary=done_frame.get("team_meta") or team_summary,
                )
            )

            if not final_text and isinstance(final_seats, list) and final_seats:
                final_text = "\n\n".join(
                    str(s.get("content_cn") or "") for s in final_seats if isinstance(s, dict)
                )

            msg_payload = json.dumps(
                {
                    "text": final_text,
                    "chunks": [{"t": "text", "c": final_text}],
                    "team_meta": team_meta,
                    "seat_cards": final_cards,
                    "workbench_actions": wb_actions,
                    "native_agent": {
                        "run_id": run_id,
                        "conv_id": run["conv_id"],
                        "status": "completed",
                        "engine": engine_id,
                        "triage_level": triage,
                    },
                },
                ensure_ascii=False,
            )
            msg_id = await run_in_threadpool(_save_assistant_message, user, run, msg_payload)
            await run_in_threadpool(
                store.append_event,
                user,
                run_id,
                {
                    "type": "assistant_output",
                    "status": "running",
                    "ui": {
                        "engine": engine_id,
                        "text": final_text,
                        "team_meta": team_meta,
                        "seat_cards": final_cards,
                        "team_seats": final_seats,
                        "team_summary": team_summary,
                        "workbench_actions": wb_actions,
                        "triage_level": triage,
                    },
                },
            )
            outcome.status = "completed"
            outcome.text = final_text
            outcome.message_id = msg_id
            outcome.message_payload = msg_payload
            return outcome

        except asyncio.CancelledError:
            outcome.status = "cancelled"
            outcome.text = "本轮研究已停止，进度已保存"
            return outcome
        except Exception as exc:
            log.warning("team_engine_stream_failed error_type=%s", type(exc).__name__)
            if cancel.is_set() or await run_in_threadpool(store.is_cancelled, user, run_id):
                outcome.status = "cancelled"
                outcome.text = "本轮研究已停止，进度已保存"
            else:
                outcome.status = "failed"
                outcome.error_code = "team_bridge_unavailable"
                outcome.text = "多席位投研引擎连接异常，请稍后重试或切换为标准模式。"
            return outcome

    handle = service.manager.start("agent", execute, parent=parent, persist=service._persist)
    service.active[run_id] = Active(handle, cancel)

    def complete(_handle):
        if service.active.get(run_id) and service.active[run_id].handle is _handle:
            service.active.pop(run_id, None)

    handle.add_done_callback(complete)
