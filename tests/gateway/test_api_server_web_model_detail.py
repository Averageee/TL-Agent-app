"""Tests for the admin-only web model detail endpoint."""

import json
import sqlite3
import time
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway.config import PlatformConfig
from gateway.platforms.api_server import APIServerAdapter, cors_middleware


TEST_API_KEY = "test-api-key"


def _headers(adapter: APIServerAdapter, employee_id: str) -> dict[str, str]:
    session_id = f"test-session-{employee_id}"
    now = time.time()
    with sqlite3.connect(adapter._ensure_web_auth_db()) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO web_sessions("
            "session_id, employee_id, session_kind, created_at, expires_at, last_seen_at, user_agent, ip"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (session_id, employee_id, "admin", now, now + 3600, now, "pytest", "127.0.0.1"),
        )
    return {
        "Authorization": f"Bearer {TEST_API_KEY}",
        "Cookie": f"{adapter._WEB_ADMIN_SESSION_COOKIE}={session_id}",
        "X-Hermes-Expected-User": employee_id,
    }


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    instance = APIServerAdapter(PlatformConfig(enabled=True, extra={"key": TEST_API_KEY}))
    users_path = tmp_path / "web_users.json"
    users_path.write_text(
        json.dumps([
            {"employee_id": "admin", "name": "Admin", "enabled": True},
            {"employee_id": "user", "name": "User", "enabled": True},
        ]),
        encoding="utf-8",
    )
    monkeypatch.setattr(instance, "_web_users_path", lambda: users_path)
    monkeypatch.setattr(instance, "_web_auth_db_path", lambda: tmp_path / "web_auth.sqlite3")
    monkeypatch.setenv("HERMES_WEB_ADMINS", "admin")
    return instance


def _make_app(adapter: APIServerAdapter) -> web.Application:
    app = web.Application(middlewares=[cors_middleware])
    app["api_server_adapter"] = adapter
    app.router.add_get("/api/models/{model_id}", adapter._handle_get_web_model)
    return app


@pytest.mark.asyncio
async def test_admin_model_detail_returns_safe_connection_fields(adapter):
    model = {
        "id": "custom-chat",
        "name": "Custom Chat",
        "model": "upstream-model",
        "provider": "custom:web-custom-chat-12345678",
        "type": "chat",
    }
    safe_detail = {
        **model,
        "base_url": "https://models.example.test/v1",
        "api_mode": "chat_completions",
        "context_length": 32768,
        "credential_configured": True,
    }
    with patch.object(adapter, "_read_web_models", return_value=[model]), \
            patch.object(adapter, "_public_web_model", return_value=safe_detail):
        async with TestClient(TestServer(_make_app(adapter))) as client:
            response = await client.get(
                "/api/models/custom-chat",
                headers=_headers(adapter, "admin"),
            )
            payload = await response.json()

    assert response.status == 200
    assert payload["data"]["base_url"] == "https://models.example.test/v1"
    assert payload["data"]["credential_configured"] is True
    assert "api_key" not in payload["data"]


@pytest.mark.asyncio
async def test_model_detail_requires_admin(adapter):
    with patch.object(adapter, "_read_web_models", return_value=[]):
        async with TestClient(TestServer(_make_app(adapter))) as client:
            response = await client.get(
                "/api/models/custom-chat",
                headers=_headers(adapter, "user"),
            )
            payload = await response.json()

    assert response.status == 403
    assert payload["error"]["code"] == "not_admin"
