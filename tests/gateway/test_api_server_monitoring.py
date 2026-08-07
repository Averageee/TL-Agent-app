import asyncio
import time
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway import observability
from gateway.config import PlatformConfig
from gateway.platforms.api_server import APIServerAdapter


def _adapter():
    adapter = APIServerAdapter(PlatformConfig(enabled=True, extra={"key": ""}))
    adapter._check_auth = MagicMock(return_value=None)
    adapter._require_admin = MagicMock(return_value=("admin-a", None))
    return adapter


def _app(adapter):
    app = web.Application()
    app.router.add_get("/api/monitoring/summary", adapter._handle_monitoring_summary)
    app.router.add_get("/api/monitoring/runs", adapter._handle_monitoring_runs)
    app.router.add_get(
        "/api/monitoring/runs/{run_id}/trace",
        adapter._handle_monitoring_run_trace,
    )
    app.router.add_get("/api/monitoring/alerts", adapter._handle_monitoring_alerts)
    app.router.add_patch(
        "/api/monitoring/alerts/{alert_id}/acknowledge",
        adapter._handle_acknowledge_monitoring_alert,
    )
    app.router.add_get("/api/monitoring/settings", adapter._handle_monitoring_settings)
    app.router.add_put("/api/monitoring/settings", adapter._handle_update_monitoring_settings)
    return app


@pytest.fixture
def store(tmp_path, monkeypatch):
    value = observability.MonitoringStore(tmp_path / "monitoring.sqlite3")
    monkeypatch.setattr(observability, "_STORE", value)
    monkeypatch.setattr(observability, "_EXPORTER", observability.TraceExporter())
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    monkeypatch.delenv("LANGSMITH_TRACING", raising=False)
    return value


def _seed_failed_run(store):
    now = time.time()
    store.start_run(
        run_id="run-api",
        trace_id="trace-api",
        entrypoint="conversation",
        session_id="session-a",
        job_id="",
        user_id="E001",
        model="model-a",
        started_at=now,
    )
    store.record_finished(
        "run-api",
        status="failed",
        completed_at=now + 1,
        usage={"total_tokens": 12},
        error_code="provider_error",
        error_message="provider failed",
    )


@pytest.mark.asyncio
async def test_monitoring_admin_endpoints(store):
    _seed_failed_run(store)
    adapter = _adapter()

    async with TestClient(TestServer(_app(adapter))) as client:
        summary_response = await client.get("/api/monitoring/summary?range=7d")
        assert summary_response.status == 200

        runs_response = await client.get("/api/monitoring/runs?status=failed&page=1&page_size=20")
        runs = await runs_response.json()
        assert runs_response.status == 200
        assert runs["data"]["items"][0]["run_id"] == "run-api"

        alerts_response = await client.get("/api/monitoring/alerts?status=open")
        alerts = await alerts_response.json()
        assert alerts_response.status == 200
        alert_id = alerts["data"]["items"][0]["id"]

        acknowledge_response = await client.patch(f"/api/monitoring/alerts/{alert_id}/acknowledge")
        acknowledged = await acknowledge_response.json()
        assert acknowledge_response.status == 200
        assert acknowledged["data"]["status"] == "acknowledged"

        settings_response = await client.get("/api/monitoring/settings")
        settings = await settings_response.json()
        assert settings_response.status == 200
        assert settings["data"]["exporter"]["configured"] is False

        invalid_response = await client.put(
            "/api/monitoring/settings",
            json={"settings": {"refresh_seconds": 1}},
        )
        assert invalid_response.status == 400


@pytest.mark.asyncio
async def test_monitoring_requires_admin(store):
    adapter = _adapter()
    adapter._require_admin = MagicMock(
        return_value=(None, web.json_response({"error": "forbidden"}, status=403))
    )

    async with TestClient(TestServer(_app(adapter))) as client:
        response = await client.get("/api/monitoring/summary")
        assert response.status == 403


@pytest.mark.asyncio
async def test_monitoring_rejects_invalid_filters(store):
    adapter = _adapter()

    async with TestClient(TestServer(_app(adapter))) as client:
        assert (await client.get("/api/monitoring/runs?status=unknown")).status == 400
        assert (await client.get("/api/monitoring/alerts?status=unknown")).status == 400


@pytest.mark.asyncio
async def test_monitoring_trace_endpoint_returns_sanitized_cloud_data(store, monkeypatch):
    _seed_failed_run(store)
    store.set_trace_url("run-api", "https://smith.langchain.com/o/example/projects/p/example/trace/example")

    async def fake_fetch(run, *, timeout_seconds):
        assert run["run_id"] == "run-api"
        assert timeout_seconds == 8.0
        return {
            "run_id": "run-api",
            "trace_id": "trace-api",
            "trace_url": run["trace_url"],
            "project": "tl-agent-production",
            "nodes": [{"id": "node-a", "name": "TL-Agent conversation", "depth": 0}],
            "truncated": False,
        }

    monkeypatch.setattr(observability, "fetch_langsmith_trace", fake_fetch)
    adapter = _adapter()
    async with TestClient(TestServer(_app(adapter))) as client:
        response = await client.get("/api/monitoring/runs/run-api/trace")
        payload = await response.json()

    assert response.status == 200
    assert payload["data"]["nodes"][0]["name"] == "TL-Agent conversation"


@pytest.mark.asyncio
async def test_monitoring_trace_endpoint_handles_not_ready_and_timeout(store, monkeypatch):
    _seed_failed_run(store)
    adapter = _adapter()
    async with TestClient(TestServer(_app(adapter))) as client:
        not_ready = await client.get("/api/monitoring/runs/run-api/trace")
        assert not_ready.status == 409

        store.set_trace_url("run-api", "https://smith.langchain.com/o/example/projects/p/example/trace/example")

        async def timed_out(*args, **kwargs):
            raise asyncio.TimeoutError

        monkeypatch.setattr(observability, "fetch_langsmith_trace", timed_out)
        timeout = await client.get("/api/monitoring/runs/run-api/trace")
        payload = await timeout.json()

    assert timeout.status == 504
    assert payload["error"]["code"] == "trace_timeout"
