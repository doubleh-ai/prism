"""Process-local heartbeats and cooldown-gated background diagnostics."""

from __future__ import annotations

import logging
import time
from copy import deepcopy
from dataclasses import dataclass, field
from threading import Lock
from typing import Any

from .diagnostics import record_diagnostic

_LOOP_NAMES = ("radar_collector", "futures_overview", "personal_watchman")
_lock = Lock()
_log = logging.getLogger(__name__)


@dataclass
class _Streak:
    count: int = 0
    last_emitted: float | None = None
    emitting: bool = False


@dataclass
class _Loop:
    cadence_seconds: int | None = None
    last_run_at: float | None = None
    last_ok_at: float | None = None
    last_error: str = ""
    meta: dict | None = None
    streak: _Streak = field(default_factory=_Streak)


_loops = {name: _Loop() for name in _LOOP_NAMES}
_streaks: dict[str, _Streak] = {}


def record_loop_success(name: str, *, cadence_seconds: int, meta: dict | None = None) -> None:
    with _lock:
        now = time.time()
        loop = _loops[name]
        loop.cadence_seconds = cadence_seconds
        loop.last_run_at = loop.last_ok_at = now
        loop.streak.count = 0
        loop.last_error = ""
        loop.meta = deepcopy(meta)


def record_loop_failure(
    name: str,
    *,
    cadence_seconds: int,
    error: str,
    threshold: int = 3,
    cooldown_seconds: int = 1800,
    kind: str = "server_background_loop_error",
    component: str | None = None,
    page: str = "",
    context: dict | None = None,
) -> None:
    with _lock:
        loop = _loops[name]
        loop.cadence_seconds = cadence_seconds
        loop.last_run_at = time.time()
        loop.last_error = error
        emission = _reserve_emission(loop.streak, threshold, cooldown_seconds)
    _emit(
        emission,
        kind=kind,
        severity="error",
        component=component or name,
        page=page,
        message=f"Background loop '{name}' failed: {error}",
        context=context,
    )


def background_loops_health(now: float | None = None) -> dict[str, dict[str, Any]]:
    with _lock:
        checked_at = time.time() if now is None else now
        result = {}
        for name, loop in _loops.items():
            if loop.last_run_at is None:
                status = "not_started"
            elif loop.streak.count >= 3:
                status = "error"
            elif loop.streak.count or checked_at - loop.last_run_at > max(
                180, (loop.cadence_seconds or 0) * 3 + 60
            ):
                status = "degraded"
            else:
                status = "ok"
            result[name] = {
                "status": status,
                "cadence_seconds": loop.cadence_seconds,
                "last_run_at": loop.last_run_at,
                "last_ok_at": loop.last_ok_at,
                "consecutive_failures": loop.streak.count,
                "last_error": loop.last_error,
                "meta": deepcopy(loop.meta or {}),
            }
        return result


def record_streak_success(key: str) -> None:
    with _lock:
        record = _streaks.get(key)
        if record is not None:
            record.count = 0


def _reserve_emission(record: _Streak, threshold: int, cooldown_seconds: int) -> tuple[_Streak, int] | None:
    """Increment under the caller's lock and reserve the write once eligible."""
    record.count += 1
    if record.count < threshold or record.emitting:
        return None
    if record.last_emitted is not None and time.monotonic() - record.last_emitted < cooldown_seconds:
        return None
    record.emitting = True
    return record, record.count


def _emit(
    emission: tuple[_Streak, int] | None,
    *,
    kind: str,
    severity: str,
    component: str,
    page: str,
    message: str,
    context: dict | None,
) -> bool:
    if emission is None:
        return False
    record, count = emission
    emitted = False
    try:
        record_diagnostic(
            kind=kind,
            severity=severity,
            component=component,
            page=page,
            message=message.replace("{streak}", str(count)),
            context=context,
        )
        emitted = True
    except Exception as exc:
        _log.warning("Background diagnostic write failed for %s (%s)", kind, type(exc).__name__)
    finally:
        with _lock:
            record.emitting = False
            if emitted:
                record.last_emitted = time.monotonic()
    return emitted


def record_streak_failure(
    key: str,
    *,
    threshold: int = 3,
    cooldown_seconds: int = 1800,
    kind: str,
    severity: str = "warning",
    component: str,
    page: str,
    message: str,
    context: dict | None = None,
) -> bool:
    """Emit after the threshold, substituting the current count for ``{streak}`` in the message."""
    with _lock:
        emission = _reserve_emission(_streaks.setdefault(key, _Streak()), threshold, cooldown_seconds)
    return _emit(
        emission,
        kind=kind,
        severity=severity,
        component=component,
        page=page,
        message=message,
        context=context,
    )


def reset_for_tests() -> None:
    with _lock:
        _streaks.clear()
        _loops.update({name: _Loop() for name in _LOOP_NAMES})
