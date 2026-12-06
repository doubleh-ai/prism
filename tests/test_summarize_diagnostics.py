import json
import subprocess
import sys
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "summarize_diagnostics.py"


def _run_cli(cwd, *args):
    return subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(_SCRIPT), *args],
        cwd=cwd,
        capture_output=True,
        encoding="utf-8",
        timeout=10,
    )


def test_summarize_saved_diagnostic_bundle(tmp_path, monkeypatch):
    from server.iteration_digest import summarize_iteration_rows

    missing_db_dir = tmp_path / "missing_database"
    monkeypatch.setenv("STOCK_DATA_DIR", str(missing_db_dir))
    digest = summarize_iteration_rows(
        diagnostic_rows=[
            {
                "id": 12,
                "kind": "server_native_evidence_blocked",
                "version": "v0.29.0",
                "last_seen": 101,
                "occurrences": 2,
            },
        ],
        activity_rows=[],
        current_version="v0.29.0",
    )
    snapshot = {
        **digest,
        "summary": {**digest["summary"], "note": "ignored_raw_row", "total_open_events": "ignored_raw_row"},
        "clusters": [
            {
                **digest["clusters"][0],
                "priority": "ignored_raw_row",
                "title": "ignored_raw_row",
                "root_cause_hint": "ignored_raw_row",
                "suggested_action": "ignored_raw_row",
                "details": {"raw": "ignored_raw_row"},
            },
        ],
        "markdown_brief": "ignored_raw_row",
    }
    bundle = tmp_path / "bundle.json"
    bundle.write_text(
        json.dumps({"open_anomalies": [{"message": "ignored_raw_row"}], "iteration_digest": snapshot}),
        encoding="utf-8",
    )

    markdown = _run_cli(tmp_path, "--from-bundle", str(bundle))
    assert markdown.returncode == 0, markdown.stderr
    assert markdown.stdout.strip() == digest["markdown_brief"]

    structured = _run_cli(tmp_path, "--from-bundle", str(bundle), "--json")
    assert structured.returncode == 0, structured.stderr
    assert json.loads(structured.stdout) == digest
    assert "ignored_raw_row" not in structured.stdout
    assert not missing_db_dir.exists()


def test_summarize_invalid_bundle_fails_cleanly(tmp_path):
    bundle = tmp_path / "old_bundle.json"
    bundle.write_text('{"open_anomalies": [{"message": "ignored_raw_row"}]}', encoding="utf-8")

    result = _run_cli(tmp_path, "--from-bundle", str(bundle))

    assert result.returncode == 1
    assert result.stdout == ""
    assert "诊断包 JSON" in result.stderr
    assert "ignored_raw_row" not in result.stderr


def test_summarize_invalid_snapshot_event_id_fails_cleanly(tmp_path):
    bundle = tmp_path / "bad_snapshot.json"
    bundle.write_text(
        json.dumps(
            {
                "iteration_digest": {
                    "summary": {"current_version": "v0.29.0"},
                    "clusters": [
                        {
                            "cluster_id": "agent.original_required",
                            "occurrences": 1,
                            "event_ids": ["ignored_raw_row"],
                            "last_seen": 100,
                            "version_scope": "current_version",
                        },
                    ],
                }
            }
        ),
        encoding="utf-8",
    )

    result = _run_cli(tmp_path, "--from-bundle", str(bundle), "--json")

    assert result.returncode == 1
    assert result.stdout == ""
    assert "ignored_raw_row" not in result.stderr


def test_summarize_legacy_bundle_clusters_saved_rows(tmp_path):
    bundle = tmp_path / "legacy_bundle.json"
    bundle.write_text(
        json.dumps(
            {
                "schema": "prism-codex-diagnostics-v1",
                "release": {"version": "v0.28.0"},
                "open_anomalies": [
                    {
                        "id": 7,
                        "kind": "js_error",
                        "version": "v0.28.0",
                        "occurrences": 2,
                        "last_seen": 100,
                        "message": "ignored_raw_row",
                    },
                    {"id": 8, "kind": "js_error", "version": "", "occurrences": 3, "last_seen": 99},
                    {
                        "id": 9,
                        "kind": "js_error",
                        "version": "v0.28.0",
                        "occurrences": 4,
                        "last_seen": 98,
                        "resolved_at": 101,
                    },
                ],
                "recent_failed_requests": [
                    {"feature": "api", "created_at": 103, "meta": {"status_code": 503}},
                    {"feature": "api", "created_at": 102, "meta": {"status_code": 403}},
                ],
            }
        ),
        encoding="utf-8",
    )

    result = _run_cli(tmp_path, "--from-bundle", str(bundle), "--json")

    assert result.returncode == 0, result.stderr
    assert "ignored_raw_row" not in result.stdout
    digest = json.loads(result.stdout)
    assert digest["summary"]["current_version"] == "v0.28.0"
    assert digest["summary"]["total_open_events"] == 2
    assert digest["summary"]["total_occurrences"] == 6
    api, frontend = digest["clusters"]
    assert api["cluster_id"] == "api.server_5xx"
    assert api["version_scope"] == "historical_version"
    assert frontend["cluster_id"] == "frontend.runtime_error"
    assert frontend["version_scope"] == "mixed"
    assert frontend["event_ids"] == [7, 8]


def test_summarize_local_sqlite_without_starting_application(tmp_path, temp_data_dir):
    from server.diagnostics import record_diagnostic

    secret_file = Path(temp_data_dir) / "secret_key"
    secret_file.unlink(missing_ok=True)
    event_id = record_diagnostic(
        kind="server_native_evidence_blocked",
        component="prism-native",
        severity="warning",
        message="Native outcome: original_required",
    )

    result = _run_cli(tmp_path, "--json")

    assert result.returncode == 0, result.stderr
    digest = json.loads(result.stdout)
    assert digest["summary"]["total_open_events"] == 1
    assert digest["clusters"][0]["cluster_id"] == "agent.original_required"
    assert digest["clusters"][0]["event_ids"] == [event_id]
    assert not secret_file.exists()


def test_summarize_missing_database_does_not_initialize_it(tmp_path, monkeypatch):
    missing_db_dir = tmp_path / "missing_database"
    monkeypatch.setenv("STOCK_DATA_DIR", str(missing_db_dir))

    result = _run_cli(tmp_path)

    assert result.returncode == 1
    assert result.stdout == ""
    assert "STOCK_DATA_DIR" in result.stderr
    assert not missing_db_dir.exists()
