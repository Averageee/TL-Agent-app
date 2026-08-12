import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from gateway import observability


class _CaptureExporter:
    def __init__(self):
        self.snapshots = []

    def submit(self, snapshot):
        self.snapshots.append(snapshot)


@pytest.fixture
def monitoring(tmp_path, monkeypatch):
    store = observability.MonitoringStore(tmp_path / "monitoring.sqlite3")
    exporter = _CaptureExporter()
    monkeypatch.setattr(observability, "_STORE", store)
    monkeypatch.setattr(observability, "_EXPORTER", exporter)
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    monkeypatch.delenv("LANGSMITH_TRACING", raising=False)
    return store, exporter


def _settings(store, **overrides):
    value = store.get_settings()
    value.update(overrides)
    value.pop("updated_at", None)
    value.pop("updated_by", None)
    return store.update_settings(value, "admin")


def _finish(store, run_id, entrypoint, status, now):
    store.start_run(
        run_id=run_id,
        trace_id=f"trace-{run_id}",
        entrypoint=entrypoint,
        session_id="session",
        job_id="",
        user_id="E001",
        model="model-a",
        started_at=now - 2,
    )
    store.record_finished(
        run_id,
        status=status,
        completed_at=now,
        usage={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        error_code="provider_error" if status == "failed" else "",
        error_message="provider failed" if status == "failed" else "",
    )


def test_trace_redacts_credentials_and_required_pii():
    value = observability.redact_trace_value({
        "authorization": "Bearer top-secret-token",
        "access_token": "secret-access-token",
        "input_tokens": 120,
        "output_tokens": 30,
        "total_tokens": 150,
        "message": "联系 13800138000 / test@example.com，证件 110101199003071234",
        "nested": {"api_key": "sk-secret-secret-secret"},
    })

    assert value["authorization"] == "[REDACTED]"
    assert value["access_token"] == "[REDACTED]"
    assert value["input_tokens"] == 120
    assert value["output_tokens"] == 30
    assert value["total_tokens"] == 150
    assert value["nested"]["api_key"] == "[REDACTED]"
    assert "13800138000" not in value["message"]
    assert "test@example.com" not in value["message"]
    assert "110101199003071234" not in value["message"]


def test_cloud_trace_serialization_redacts_and_bounds_detail_values():
    run = SimpleNamespace(
        id="node-a",
        parent_run_ids=[],
        name="tool-a",
        run_type="tool",
        status="success",
        start_time=datetime.fromtimestamp(100, tz=timezone.utc),
        end_time=datetime.fromtimestamp(102, tz=timezone.utc),
        latency_seconds=2,
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        inputs={"authorization": "Bearer top-secret-token", "prompt": "x" * 25_000},
        outputs={
            "email": "test@example.com",
            "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        },
        error=None,
        tags=["tool"],
        is_root=False,
        dotted_order="1.2",
    )

    value = observability._serialize_langsmith_run(run)

    assert value["inputs"]["authorization"] == "[REDACTED]"
    assert len(value["inputs"]["prompt"]) < 21_000
    assert "test@example.com" not in value["outputs"]["email"]
    assert value["outputs"]["usage"]["total_tokens"] == 15
    assert value["total_tokens"] == 15
    assert value["duration_ms"] == 2000


def test_local_root_usage_recovers_historical_redacted_cloud_counts():
    nodes = [
        {"id": "root", "is_root": True, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        {"id": "tool", "is_root": False, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
    ]

    observability._apply_local_root_usage(
        nodes,
        {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150},
    )

    assert nodes[0]["input_tokens"] == 120
    assert nodes[0]["output_tokens"] == 30
    assert nodes[0]["total_tokens"] == 150
    assert nodes[1]["total_tokens"] == 0


@pytest.mark.parametrize("entrypoint", ["conversation", "run_now", "scheduled"])
def test_all_entrypoints_persist_local_metadata(monitoring, entrypoint):
    store, _ = monitoring
    now = observability._now()
    capture = observability.start_observed_run(
        run_id=f"run-{entrypoint}",
        entrypoint=entrypoint,
        user_id="E001",
        session_id="session-a",
        model="model-a",
        inputs={"prompt": "hello"},
        started_at=now,
    )
    capture.finish(status="completed", result="done", completed_at=now + 2)

    data = store.list_runs(page=1, page_size=20, entrypoint=entrypoint)
    assert data["total"] == 1
    assert data["items"][0]["status"] == "completed"
    assert data["items"][0]["anonymous_user_id"].startswith("user_")


def test_tool_failure_alert_recovers_after_success(monitoring):
    store, exporter = monitoring
    now = observability._now()
    capture = observability.start_observed_run(
        run_id="run-tools",
        entrypoint="conversation",
        user_id="E001",
        session_id="session-a",
        model="model-a",
        inputs={"prompt": "hello"},
        started_at=now,
    )
    capture.tool_started("call-1", "kb_search", {"query": "test@example.com"})
    capture.tool_completed("call-1", "kb_search", {}, {"success": False, "error": "backend down"})
    assert store.list_alerts(status="open")[0]["kind"] == "knowledge_failure"

    capture.tool_started("call-2", "kb_search", {"query": "ok"})
    capture.tool_completed("call-2", "kb_search", {}, {"success": True, "items": []})
    capture.finish(status="completed", result={"answer": "13800138000"}, completed_at=now + 4)

    assert not store.list_alerts(status="open")
    assert store.list_alerts(status="resolved")[0]["kind"] == "knowledge_failure"
    assert len(exporter.snapshots) == 1
    snapshot = exporter.snapshots[0]
    assert "13800138000" not in str(snapshot.outputs)
    assert "test@example.com" not in str(snapshot.tools)


def test_error_rate_alert_resolves_after_recovery(monitoring, monkeypatch):
    store, _ = monitoring
    _settings(
        store,
        error_rate={"window_seconds": 600, "minimum_runs": 3, "percent": 50},
    )
    current = 1_000.0
    monkeypatch.setattr(observability, "_now", lambda: current)

    _finish(store, "failed-1", "conversation", "failed", current)
    _finish(store, "failed-2", "conversation", "failed", current)
    _finish(store, "success-1", "conversation", "completed", current)
    assert any(item["kind"] == "error_rate" for item in store.list_alerts(status="open"))

    _finish(store, "success-2", "conversation", "completed", current)
    _finish(store, "success-3", "conversation", "completed", current)
    assert not any(item["kind"] == "error_rate" for item in store.list_alerts(status="open"))
    assert any(item["kind"] == "error_rate" for item in store.list_alerts(status="resolved"))


def test_stuck_and_slow_run_alerts_follow_entrypoint_thresholds(monitoring, monkeypatch):
    store, _ = monitoring
    value = store.get_settings()
    value["thresholds"]["run_now"] = {"slow_seconds": 10, "no_progress_seconds": 10}
    _settings(store, thresholds=value["thresholds"])
    current = 200.0
    monkeypatch.setattr(observability, "_now", lambda: current)
    store.start_run(
        run_id="run-slow",
        trace_id="trace-slow",
        entrypoint="run_now",
        session_id="session",
        job_id="job-a",
        user_id="E001",
        model="model-a",
        started_at=180,
    )

    store.sweep_stuck_runs()
    assert any(item["kind"] == "run_stuck" for item in store.list_alerts(status="open"))
    store.record_finished(
        "run-slow",
        status="completed",
        completed_at=current,
        usage={},
        error_code="",
        error_message="",
    )
    assert any(item["kind"] == "model_slow" for item in store.list_alerts(status="open"))
    assert any(item["kind"] == "run_stuck" for item in store.list_alerts(status="resolved"))


def test_monitoring_storage_failure_is_fail_open(monkeypatch):
    def unavailable_store():
        raise sqlite3.OperationalError("disk unavailable")

    monkeypatch.setattr(observability, "get_monitoring_store", unavailable_store)
    capture = observability.start_observed_run(
        run_id="run-fail-open",
        entrypoint="conversation",
        user_id="E001",
        session_id="session",
        model="model-a",
        inputs={"prompt": "hello"},
    )

    capture.tool_started("call", "mcp_tool", {})
    capture.tool_completed("call", "mcp_tool", {}, {"success": True})
    capture.progress("message.delta")
    capture.finish(status="completed", result="done")


def test_settings_validation_rejects_out_of_range_values():
    with pytest.raises(ValueError, match="刷新间隔"):
        observability.validate_settings({"refresh_seconds": 1})
