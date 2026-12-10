#!/usr/bin/env python3
"""读取本地 Prism 数据库或已导出的诊断包，生成迭代摘要。"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _from_database() -> dict:
    from server.iteration_digest import build_iteration_digest

    data_dir = Path(os.environ.get("STOCK_DATA_DIR", _PROJECT_ROOT / "data"))
    db_uri = (data_dir / "chat.db").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(db_uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        return build_iteration_digest(connection=db)


def _legacy_activity_rows(requests: list, version: str | None) -> list[dict]:
    activity = []
    for row in requests:
        if not isinstance(row, dict) or type(row.get("created_at")) is not int:
            continue
        meta = row.get("meta")
        if not isinstance(meta, dict):
            meta = {}
        if meta.get("diagnostic_recorded") is True or meta.get("policy_rejection") is True:
            continue
        status = meta.get("status_code")
        if type(status) is int and 500 <= status <= 599:
            cluster = "api.server_5xx"
        elif row.get("feature") == "auth" or (not row.get("username") and status in (401, 403, 404, 405)):
            continue
        else:
            cluster = "api.request_failed"
        activity.append(
            {
                "cluster_id": cluster,
                "feature": row.get("feature"),
                "duration_ms": row.get("duration_ms"),
                "status_code": status,
                "created_at": row["created_at"],
                "is_current": version is not None and meta.get("app_version") == version,
            }
        )
    return activity


def _from_legacy_bundle(bundle: dict) -> dict:
    from server.iteration_digest import known_release_version, summarize_iteration_rows

    anomalies, requests = bundle.get("open_anomalies"), bundle.get("recent_failed_requests")
    if not isinstance(anomalies, list) or not isinstance(requests, list):
        raise ValueError("invalid diagnostics bundle")
    release = bundle.get("release")
    version = known_release_version(release.get("version")) if isinstance(release, dict) else None
    diagnostics = []
    for row in anomalies:
        if not isinstance(row, dict) or row.get("resolved_at") is not None:
            continue
        if not isinstance(row.get("kind"), str) or any(
            type(row.get(key)) is not int for key in ("id", "occurrences", "last_seen")
        ):
            continue
        context = row.get("context")
        message = row.get("message")
        provider_failure = isinstance(message, str) and message.startswith("Native outcome: provider_")
        diagnostics.append(
            {
                "id": row["id"],
                "kind": row["kind"],
                "occurrences": row["occurrences"],
                "last_seen": row["last_seen"],
                "version": version if row.get("version") == version else None,
                "gap_code": context.get("gap_code") if isinstance(context, dict) else None,
                "provider_failure": provider_failure,
                "uc_sandbox": row.get("component") == "/u.c.b.r.o.w.s.e.r/ucbrowser_script.js"
                and isinstance(message, str)
                and message.startswith("SecurityError: Sandbox access violation: Blocked a frame "),
            }
        )
    return summarize_iteration_rows(
        diagnostic_rows=diagnostics,
        activity_rows=_legacy_activity_rows(requests, version),
        current_version=version or "未知",
    )


def _from_bundle(path: Path) -> dict:
    from server.iteration_digest import digest_from_snapshot

    bundle = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(bundle, dict):
        raise ValueError("invalid diagnostics bundle")
    if "iteration_digest" not in bundle:
        return _from_legacy_bundle(bundle)
    return digest_from_snapshot(bundle["iteration_digest"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="输出 JSON 摘要")
    parser.add_argument("--from-bundle", type=Path, help="读取已导出的诊断包 JSON 文件")
    args = parser.parse_args(argv)

    if args.from_bundle is not None:
        try:
            digest = _from_bundle(args.from_bundle)
        except (OSError, ValueError, RecursionError):
            parser.exit(1, "无法读取迭代摘要。请检查诊断包 JSON 的格式和字段。\n")
    else:
        try:
            digest = _from_database()
        except (OSError, sqlite3.Error):
            parser.exit(1, "无法读取本地诊断数据库。请检查 STOCK_DATA_DIR 下的 chat.db。\n")

    print(
        json.dumps(digest, ensure_ascii=False, indent=2) if args.json else digest["markdown_brief"].rstrip()
    )
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(_PROJECT_ROOT))
    raise SystemExit(main())
