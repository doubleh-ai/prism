"""Read-only clustering of structured diagnostic and activity signals."""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from collections.abc import Iterable
from contextlib import suppress
from typing import Any

from .release import APP_VERSION, active_release_since

_SLOW_ACTIVITY_MS = 3000
_MAX_DIGEST_ROWS = 500
_MAX_SQLITE_INT = 2**63 - 1
_RELEASE_VERSION = re.compile(r"v[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}")
_CLUSTERS = {
    "agent.tool_call_conflict": (
        "P0",
        "Agent 工具调用标识或状态冲突",
        "工具调用标识被不同请求复用，或工具返回状态冲突。",
        "在 `server/agent/provider_gemini.py` 检查多轮调用标识，在 `server/agent/tools.py` 核对幂等状态。",
    ),
    "agent.original_required": (
        "P0",
        "Agent 回答因原文证据不足被拦截",
        "结案时识别出需要原始证据的金融主张。平台使用说明或筛选阈值也可能被误判。",
        "在 `server/agent/runtime.py` 与 `server/research/evidence_gate.py` 复查证据范围和主张识别。",
    ),
    "agent.dsml_tool_recovered": (
        "P1",
        "模型工具标记触发协议恢复",
        "模型将工具调用写入文本通道，运行时需要从 DSML 标记中恢复工具调用。",
        "在 `server/agent/provider.py` 回放流式分片，验证标记恢复和正文输出。",
    ),
    "agent.tool_budget_capped": (
        "P1",
        "Agent 达到工具调用上限",
        "规划或重试消耗了工具预算，运行时提前进入总结阶段。",
        "在 `server/agent/runtime.py` 检查重复调用、批处理与总结预算。",
    ),
    "agent.concluding_tool_redirected": (
        "P1",
        "Agent 在总结阶段发起额外工具调用",
        "总结或主张登记阶段收到超出当时工具范围的调用，运行时将其重定向或跳过。",
        "在 `server/agent/runtime.py` 复查阶段切换和每个阶段传给模型的工具范围。",
    ),
    "agent.tool_data_insufficient": (
        "P1",
        "Agent 工具数据不足或重复失败",
        "工具返回数据不足，或同一工具在一次运行中反复返回相同的已知错误。",
        "在 `server/capabilities.py` 核对工具前置条件，在 `server/agent/runtime.py` 核查重复调用。",
    ),
    "agent.provider_failure": (
        "P1",
        "模型供应方请求失败",
        "模型请求因配置、连接、鉴权、限流、超时或流式响应异常而中断。",
        "在 `server/agent/provider.py` 按错误码核查连接、流式解析与超时处理。",
    ),
    "agent.run_incomplete": (
        "P1",
        "Agent 运行失败或未完成",
        "运行执行失败、输出提前终止或达到预算上限。",
        "在 `server/agent/runtime.py` 与 `server/agent/diagnostic_delivery.py` 核查终态与输出保存。",
    ),
    "frontend.browser_script": (
        "P2",
        "浏览器注入脚本访问受限",
        "UC 浏览器注入的脚本访问了受沙箱保护的跨域窗口。",
        "在 `static/js/app.diagnostics.js` 核对脚本来源与错误类型，并保留页面沙箱。",
    ),
    "frontend.runtime_error": (
        "P1",
        "浏览器脚本或渲染异常",
        "脚本运行、异步请求或界面渲染路径触发客户端诊断。",
        "从 `static/js/app.diagnostics.js` 的事件分类定位组件，以当前资产版本复现异常。",
    ),
    "api.server_5xx": (
        "P0",
        "服务端接口返回 5xx 或抛出异常",
        "请求处理期间出现未处理异常，或后端及上游服务返回 5xx。",
        "从 `server/activity.py` 的接口分类定位处理函数，复现失败并检查上游和错误处理。",
    ),
    "api.request_failed": (
        "P2",
        "接口请求失败",
        "活动记录出现请求失败，可能涉及鉴权、输入检验、限流或资源状态。",
        "在 `server/activity.py` 对照状态码和接口分类，核查对应处理函数的失败路径。",
    ),
    "api.slow_request": (
        "P2",
        "接口响应耗时偏高",
        "活动记录标为慢请求，或记录的响应耗时达到 3 秒。",
        "从 `server/activity.py` 定位请求分类，在具体接口检查串行等待、缓存和数据库查询。",
    ),
    "background.task_failure": (
        "P1",
        "后台采集、扫描或推送连续异常",
        "后台常驻协程、雷达信源、全市场选股扫描或外部消息推送出现连续失败或崩溃。",
        "在 `server/background_monitor.py`、`server/event_radar.py` 与 `server/indicators/scanner.py` 核查最近失败子任务与上游连通性。",
    ),
    "ops.route_misconfigured": (
        "P1",
        "模型用途路由指向未就绪模型",
        "已启用的模型用途路由指向缺少密钥或配置无效的模型槽位，会导致对应投研请求返回 503。",
        "在 `server/model_routes.py` 与运维台「模型路由与健康」将异常用途切换到已配置凭证的模型。",
    ),
    "diagnostics.other_anomaly": (
        "P2",
        "其他待归因异常",
        "当前诊断事件类型尚未映射到具体修复条目。",
        "在 `server/diagnostics.py` 核对事件类型与记录来源，复现后定位触发模块。",
    ),
}
_DIAGNOSTIC_CLUSTERS = {
    "server_native_evidence_blocked": "agent.original_required",
    "js_error": "frontend.runtime_error",
    "promise_rejection": "frontend.runtime_error",
    "render_object_artifact": "frontend.runtime_error",
    "chart_blank": "frontend.runtime_error",
    "blank_panel": "frontend.runtime_error",
    "api_network_error": "api.request_failed",
    "api_http_5xx": "api.server_5xx",
    "server_http_5xx": "api.server_5xx",
    "server_exception": "api.server_5xx",
    "server_background_loop_error": "background.task_failure",
    "server_radar_source_degraded": "background.task_failure",
    "server_scan_job_failed": "background.task_failure",
    "server_push_delivery_failed": "background.task_failure",
    "server_model_route_invalid": "ops.route_misconfigured",
}
_FRICTION_CLUSTERS = {
    "dsml_tool_recovered": "agent.dsml_tool_recovered",
    "tool_budget_capped": "agent.tool_budget_capped",
    "concluding_tool_redirected": "agent.concluding_tool_redirected",
    "tool_data_insufficient": "agent.tool_data_insufficient",
    "tool_call_conflict": "agent.tool_call_conflict",
}
_VERSION_LABELS = {
    "current_version": "当前版本",
    "mixed": "跨版本",
    "historical_version": "历史或未标注版本",
}


def _diagnostic_cluster(row: dict[str, Any]) -> str:
    kind = row["kind"]
    if kind == "js_error" and row.get("uc_sandbox"):
        return "frontend.browser_script"
    if kind == "agent_quality_friction" and isinstance(row["gap_code"], str):
        return _FRICTION_CLUSTERS.get(row["gap_code"], "diagnostics.other_anomaly")
    if kind in {"server_native_run_failed", "server_native_run_incomplete"}:
        return "agent.provider_failure" if row["provider_failure"] else "agent.run_incomplete"
    return _DIAGNOSTIC_CLUSTERS.get(kind, "diagnostics.other_anomaly")


def acked_activity_id(connection: sqlite3.Connection) -> int:
    with suppress(sqlite3.OperationalError):
        row = connection.execute(
            "SELECT acked_activity_id FROM diagnostics_digest_state WHERE scope='global'"
        ).fetchone()
        if row is not None:
            return row[0]
    return 0


def _activity_rows(connection: sqlite3.Connection, include_historical: bool, limit: int) -> list[sqlite3.Row]:
    # The diagnostic record owns mirrored 5xx counts and resolution. Legacy
    # activity rows without a version use the deployment/start time as a hint.
    return connection.execute(
        """WITH activity AS (
                SELECT id, created_at, status, username, feature, duration_ms,
                       CASE WHEN json_valid(meta_json) THEN meta_json ELSE '{}' END AS meta
                FROM activity_events
                WHERE id > ? AND (status IN ('failed', 'slow') OR duration_ms >= ?)
            ), classified AS (
                SELECT id, created_at, feature, duration_ms, json_extract(meta, '$.status_code') AS status_code,
                       COALESCE(json_extract(meta, '$.app_version') = ?, created_at >= ?) AS is_current,
                       CASE
                           WHEN json_extract(meta, '$.diagnostic_recorded') = 1 THEN NULL
                           WHEN json_extract(meta, '$.policy_rejection') = 1 THEN NULL
                           WHEN COALESCE(status, '') <> 'failed' THEN 'api.slow_request'
                           WHEN json_extract(meta, '$.status_code') BETWEEN 500 AND 599 THEN 'api.server_5xx'
                           WHEN feature = 'auth' THEN NULL
                           WHEN COALESCE(username, '') = ''
                                AND json_extract(meta, '$.status_code') IN (401, 403, 404, 405) THEN NULL
                           ELSE 'api.request_failed'
                       END AS cluster_id
                FROM activity
            )
            SELECT created_at, is_current, cluster_id, feature, duration_ms, status_code FROM classified
            WHERE cluster_id IS NOT NULL AND (? OR is_current)
            ORDER BY created_at DESC, id DESC LIMIT ?""",
        [
            acked_activity_id(connection),
            _SLOW_ACTIVITY_MS,
            APP_VERSION,
            active_release_since(),
            include_historical,
            limit,
        ],
    ).fetchall()


# Only publish known module names; historical activity and imported bundles can contain arbitrary text.
_ACTIVITY_MODULES = frozenset(
    [
        "admin",
        "analysis",
        "api",
        "auth",
        "chat",
        "conversation",
        "copilot",
        "feedback",
        "futures",
        "graph",
        "indicator",
        "industry",
        "intel",
        "journal",
        "lhb",
        "market",
        "mcp",
        "model",
        "preferences",
        "private_agent",
        "radar",
        "release",
        "report",
        "research",
        "screener",
        "watchlist",
    ]
)


def _safe_observation(cluster_id: str, fields: dict) -> dict:
    result = {}
    kind = fields.get("kind")
    if (
        isinstance(kind, str)
        and _DIAGNOSTIC_CLUSTERS.get(kind) == cluster_id
        and cluster_id in {"frontend.runtime_error", "api.request_failed"}
    ):
        return {"kind": kind}
    if cluster_id in {"api.request_failed", "api.slow_request"}:
        feature = fields.get("feature")
        if isinstance(feature, str) and feature in _ACTIVITY_MODULES:
            result["feature"] = feature
        status = fields.get("status_code")
        if type(status) is int and 100 <= status <= 599:
            result["status_code"] = status
        duration = fields.get("duration_ms")
        if type(duration) is int and 0 <= duration <= _MAX_SQLITE_INT:
            result["duration_ms"] = duration
    return result


def _markdown_brief(summary: dict, clusters: list[dict]) -> str:
    lines = [
        "# Prism 诊断迭代摘要",
        "",
        f"版本 `{summary['current_version']}` · 未关闭事件 {summary['total_open_events']} 条"
        f" · 观测 {summary['total_occurrences']} 次",
        f"P0 {summary['p0_clusters']} 项 · P1 {summary['p1_clusters']} 项 · P2 {summary['p2_clusters']} 项",
        "",
    ]
    if not clusters:
        lines.append("当前范围内未发现待处理信号。")
    for item in clusters:
        lines.extend(
            [
                f"- [ ] **{item['priority']} {item['title']}**（{item['occurrences']} 次，"
                f"{_VERSION_LABELS[item['version_scope']]}，`{item['cluster_id']}`）",
                f"  - {item['root_cause_hint']}",
                f"  - {item['suggested_action']}",
            ]
        )
        obs = item.get("latest_observation", {})
        details = [obs[k] for k in ("kind", "feature") if k in obs]
        if "status_code" in obs:
            details.append(f"HTTP {obs['status_code']}")
        if "duration_ms" in obs:
            details.append(f"{obs['duration_ms']} ms")
        if details:
            lines.append("  - 最近一次观测：" + " · ".join(details))
    return "\n".join(lines)


def known_release_version(value: object) -> str | None:
    return value if isinstance(value, str) and _RELEASE_VERSION.fullmatch(value) else None


def _cluster_details(cluster_id: str) -> dict:
    priority, title, hint, action = _CLUSTERS[cluster_id]
    return {
        "cluster_id": cluster_id,
        "priority": priority,
        "title": title,
        "root_cause_hint": hint,
        "suggested_action": action,
    }


def _format_digest(clusters: list[dict], current_version: str) -> dict:
    clusters.sort(
        key=lambda item: (item["priority"], -item["occurrences"], -item["last_seen"], item["cluster_id"]),
    )
    priorities = Counter(item["priority"] for item in clusters)
    summary = {
        "total_open_events": sum(len(item["event_ids"]) for item in clusters),
        "total_occurrences": sum(item["occurrences"] for item in clusters),
        "p0_clusters": priorities["P0"],
        "p1_clusters": priorities["P1"],
        "p2_clusters": priorities["P2"],
        "current_version": current_version,
    }
    return {"summary": summary, "clusters": clusters, "markdown_brief": _markdown_brief(summary, clusters)}


def build_iteration_digest(
    *, connection: sqlite3.Connection, include_historical: bool = False, limit: int = 200
) -> dict:
    """Summarize up to ``limit`` recent matching rows per source without copying raw telemetry."""
    limit = max(1, min(_MAX_DIGEST_ROWS, limit))
    diagnostics = connection.execute(
        """SELECT id, kind, version, occurrences, last_seen,
                  component = '/u.c.b.r.o.w.s.e.r/ucbrowser_script.js'
                    AND message GLOB 'SecurityError: Sandbox access violation: Blocked a frame *' AS uc_sandbox,
                  CASE WHEN json_valid(context_json) THEN json_extract(context_json, '$.gap_code') END AS gap_code,
                  message GLOB 'Native outcome: provider_*' AS provider_failure
           FROM diagnostic_events
           WHERE resolved_at IS NULL AND (? OR version = ?)
           ORDER BY last_seen DESC, id DESC LIMIT ?""",
        [include_historical, APP_VERSION, limit],
    ).fetchall()
    return summarize_iteration_rows(
        diagnostic_rows=diagnostics,
        activity_rows=_activity_rows(connection, include_historical, limit),
        current_version=APP_VERSION,
    )


def summarize_iteration_rows(
    *,
    diagnostic_rows: Iterable[sqlite3.Row | dict[str, Any]],
    activity_rows: Iterable[sqlite3.Row | dict[str, Any]],
    current_version: str,
) -> dict:
    """Summarize preselected structural rows from SQLite or a saved diagnostics bundle."""
    grouped: dict[str, dict] = {}
    scopes: dict[str, set[bool]] = {}

    def add(
        cluster_id: str,
        is_current: bool,
        last_seen: int,
        occurrences: int,
        event_id: int | None,
        fields: dict,
    ) -> None:
        if cluster_id not in grouped:
            grouped[cluster_id] = {
                **_cluster_details(cluster_id),
                "occurrences": 0,
                "event_ids": [],
                "last_seen": 0,
            }
            scopes[cluster_id] = set()
        item = grouped[cluster_id]
        if not item["occurrences"] or last_seen > item["last_seen"]:
            item["last_seen"] = last_seen
            observation = _safe_observation(cluster_id, fields)
            if observation:
                item["latest_observation"] = observation
            else:
                item.pop("latest_observation", None)
        item["occurrences"] += occurrences
        if event_id is not None:
            item["event_ids"].append(event_id)
        scopes[cluster_id].add(is_current)

    for row in diagnostic_rows:
        add(
            _diagnostic_cluster(dict(row)),
            row["version"] == current_version,
            row["last_seen"],
            row["occurrences"],
            row["id"],
            {"kind": row["kind"]},
        )
    for row in activity_rows:
        add(row["cluster_id"], bool(row["is_current"]), row["created_at"], 1, None, dict(row))

    for item in grouped.values():
        versions = scopes[item["cluster_id"]]
        item["version_scope"] = (
            "mixed" if len(versions) > 1 else "current_version" if True in versions else "historical_version"
        )
        item["event_ids"].sort()
    return _format_digest(list(grouped.values()), current_version)


def digest_from_snapshot(snapshot: object) -> dict:
    """Rebuild an exported digest using only its validated structural fields."""
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("summary"), dict):
        raise ValueError("invalid iteration digest")
    rows = snapshot.get("clusters")
    if not isinstance(rows, list) or len(rows) > len(_CLUSTERS):
        raise ValueError("invalid iteration digest clusters")
    version = known_release_version(snapshot["summary"].get("current_version"))
    seen_clusters: set[str] = set()
    seen_events: set[int] = set()
    clusters = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid iteration cluster")
        cluster_id = row.get("cluster_id")
        scope = row.get("version_scope")
        if (
            not isinstance(cluster_id, str)
            or cluster_id not in _CLUSTERS
            or cluster_id in seen_clusters
            or not isinstance(scope, str)
            or scope not in _VERSION_LABELS
        ):
            raise ValueError("invalid iteration cluster labels")
        event_ids = row.get("event_ids")
        occurrences = row.get("occurrences")
        last_seen = row.get("last_seen")
        if (
            type(occurrences) is not int
            or not 0 <= occurrences <= _MAX_SQLITE_INT * (_MAX_DIGEST_ROWS + 1)
            or type(last_seen) is not int
            or not 0 <= last_seen <= _MAX_SQLITE_INT
            or not isinstance(event_ids, list)
            or len(event_ids) + len(seen_events) > _MAX_DIGEST_ROWS
            or any(type(event_id) is not int or not 0 < event_id <= _MAX_SQLITE_INT for event_id in event_ids)
        ):
            raise ValueError("invalid iteration cluster counts")
        if len(set(event_ids)) != len(event_ids) or seen_events.intersection(event_ids):
            raise ValueError("duplicate diagnostic event IDs")
        seen_clusters.add(cluster_id)
        seen_events.update(event_ids)
        observation = row.get("latest_observation")
        safe = _safe_observation(cluster_id, observation) if isinstance(observation, dict) else {}
        clusters.append(
            {
                **_cluster_details(cluster_id),
                "occurrences": occurrences,
                **({"latest_observation": safe} if safe else {}),
                "event_ids": sorted(event_ids),
                "last_seen": last_seen,
                "version_scope": scope if version is not None else "historical_version",
            }
        )
    return _format_digest(clusters, version or "未知")
