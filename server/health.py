"""Operational health checks for the admin console."""

from __future__ import annotations

import re
import sys
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from . import config
from .database import get_db
from .market.trading_sessions import calendar_coverage
from .release import release_payload


def _release_identity() -> dict[str, str]:
    try:
        release = release_payload()
    except (OSError, UnicodeError):
        release = {}
    revision = release.get("deployed_revision")
    revision = revision.strip() if isinstance(revision, str) else ""
    version = release.get("version")
    version = version.strip() if isinstance(version, str) else ""
    return {
        "version": version if re.fullmatch(r"v?\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?", version) else "unknown",
        "deployed_revision": revision.lower() if re.fullmatch(r"[a-fA-F0-9]{40}", revision) else "unknown",
    }


def readiness_payload() -> dict[str, Any]:
    """Public basic readiness evidence; this is not deployment acceptance.

    No CLI, model or provider is invoked. A usable DB can coexist with an
    unknown deployment identity; release validation must separately match the
    observed revision against its immutable candidate.
    """
    return {
        "status": "ready" if _check_db().get("status") == "ok" else "unready",
        **_release_identity(),
        "checked_at": int(time.time()),
        "tz": "Asia/Shanghai",
    }


def _ok(status: str) -> bool:
    return status == "ok"


def _check_db() -> dict[str, Any]:
    started = time.perf_counter()
    try:
        with get_db() as db:
            row = db.execute("SELECT 1 AS ok").fetchone()
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        return {"status": "ok" if row and row["ok"] == 1 else "error", "latency_ms": elapsed_ms}
    except Exception as exc:
        return {"status": "error", "error": exc.__class__.__name__}


def _check_native_core() -> dict[str, Any]:
    """Check local entry points without creating a run, lease or provider transport."""
    try:
        from .agent import provider, runtime

        available = all(
            callable(value)
            for value in (
                runtime.NativeAgent.start,
                runtime.NativeAgent.cancel,
                runtime.get_service,
                provider.stream,
            )
        )
        return {"status": "ok" if available else "error", "engine": "prism-native"}
    except Exception:
        return {"status": "error", "engine": "prism-native", "error": "native_core_unavailable"}


def _check_tool_catalog() -> dict[str, Any]:
    """Inspect the same in-process definitions exposed to the Native runtime."""
    try:
        from .agent.tools import _CUSTOM, PLATFORM_TOOLS, native_catalog

        rows = native_catalog()
        required = {*PLATFORM_TOOLS, *_CUSTOM}
        identifiers = [row["id"] for row in rows]
        valid = (
            set(identifiers) == required
            and len(identifiers) == len(required)
            and all(isinstance(row.get("input_schema"), dict) for row in rows)
        )
        return {"status": "ok" if valid else "error", "count": len(rows)}
    except Exception:
        return {"status": "error", "count": 0, "error": "native_tools_unavailable"}


def _model_checks() -> list[dict[str, Any]]:
    from .agent.provider import configuration_status

    models = []
    for model_id, cfg in config.MODELS.items():
        # Match the local provider's input contract. This checks configuration,
        # never authentication, connectivity, model quality or provider uptime.
        models.append(
            {
                "id": model_id,
                "name": cfg.get("name", model_id),
                **configuration_status(cfg),
            }
        )
    return models


def admin_health_payload() -> dict[str, Any]:
    """Local Native configuration evidence; live integrations need separate checks."""
    db = _check_db()
    core = _check_native_core()
    tools = _check_tool_catalog()
    models = _model_checks()
    configured_count = sum(model["configured"] for model in models)
    providers = {
        "status": "ok" if configured_count else "missing",
        "configured_models": configured_count,
        "model_count": len(models),
        "live_checked": False,
    }
    critical = [
        _ok(db.get("status", "")),
        _ok(core.get("status", "")),
        _ok(tools.get("status", "")),
        _ok(providers["status"]),
    ]
    return {
        "ok": all(critical),
        "checked_at": int(time.time()),
        **_release_identity(),
        "scope": "local_configuration",
        "trading_calendar": calendar_coverage(datetime.now(ZoneInfo("Asia/Shanghai")).date()),
        "runtime": {
            "python": ".".join(str(part) for part in sys.version_info[:3]),
            "engine": "prism-native",
        },
        "checks": {
            "database": db,
            "native_core": core,
            "tool_catalog": tools,
            "provider_configuration": providers,
        },
        "models": models,
    }
