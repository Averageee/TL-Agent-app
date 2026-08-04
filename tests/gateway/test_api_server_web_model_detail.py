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
    app.router.add_get("/api/models", adapter._handle_list_web_models)
    app.router.add_put("/api/models/{model_id}/default", adapter._handle_set_default_web_model)
    app.router.add_get("/api/models/{model_id}", adapter._handle_get_web_model)
    app.router.add_put("/api/models/{model_id}", adapter._handle_update_web_model)
    app.router.add_delete("/api/models/{model_id}", adapter._handle_delete_web_model)
    return app


def _chat_model(**overrides):
    return {
        "id": "custom-chat",
        "name": "Custom Chat",
        "model": "upstream-model",
        "provider": "custom:web-custom-chat-12345678",
        "type": "chat",
        "enabled": True,
        **overrides,
    }


def test_write_default_model_updates_runtime_config_without_stale_route(adapter):
    config = {
        "model": {
            "provider": "old-provider",
            "default": "old-model",
            "base_url": "https://old.example.test/v1",
            "api_key": "old-secret",
            "context_length": 4096,
        },
        "other": {"preserved": True},
    }
    with patch("hermes_cli.config.read_raw_config", return_value=config), \
            patch("hermes_cli.config.save_config") as save_config:
        adapter._write_default_web_model(_chat_model())

    saved = save_config.call_args.args[0]
    assert saved["model"]["provider"] == "custom:web-custom-chat-12345678"
    assert saved["model"]["default"] == "upstream-model"
    assert "base_url" not in saved["model"]
    assert "api_key" not in saved["model"]
    assert "context_length" not in saved["model"]
    assert saved["other"] == {"preserved": True}


@pytest.mark.asyncio
async def test_admin_model_detail_returns_safe_connection_fields(adapter):
    model = _chat_model()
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


@pytest.mark.asyncio
async def test_default_marker_is_admin_only(adapter):
    model = _chat_model()
    with patch.object(adapter, "_read_web_models", return_value=[model]), \
            patch.object(adapter, "_web_model_connection", return_value={}), \
            patch.object(
                adapter,
                "_configured_default_web_model",
                return_value=(model["model"], model["provider"]),
            ):
        async with TestClient(TestServer(_make_app(adapter))) as client:
            admin_response = await client.get(
                "/api/models",
                headers=_headers(adapter, "admin"),
            )
            user_response = await client.get(
                "/api/models",
                headers=_headers(adapter, "user"),
            )
            admin_payload = await admin_response.json()
            user_payload = await user_response.json()

    assert admin_response.status == 200
    assert admin_payload["data"][0]["is_default"] is True
    assert user_response.status == 200
    assert "is_default" not in user_payload["data"][0]


@pytest.mark.asyncio
async def test_admin_can_set_enabled_chat_model_as_default(adapter):
    model = _chat_model()
    with patch.object(adapter, "_read_web_models", return_value=[model]), \
            patch.object(adapter, "_resolve_configured_model_runtime", return_value={}), \
            patch.object(adapter, "_write_default_web_model") as write_default, \
            patch.object(adapter, "_web_model_connection", return_value={}), \
            patch.object(
                adapter,
                "_configured_default_web_model",
                return_value=(model["model"], model["provider"]),
            ):
        async with TestClient(TestServer(_make_app(adapter))) as client:
            response = await client.put(
                "/api/models/custom-chat/default",
                headers=_headers(adapter, "admin"),
            )
            payload = await response.json()

    assert response.status == 200
    assert payload["data"][0]["is_default"] is True
    write_default.assert_called_once_with(model)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "expected_code"),
    [
        (_chat_model(id="auto", model="", provider=""), "invalid_default_model"),
        (_chat_model(enabled=False), "model_disabled"),
        (_chat_model(type="embedding"), "invalid_default_model"),
    ],
)
async def test_invalid_models_cannot_become_default(adapter, model, expected_code):
    with patch.object(adapter, "_read_web_models", return_value=[model]):
        async with TestClient(TestServer(_make_app(adapter))) as client:
            response = await client.put(
                f"/api/models/{model['id']}/default",
                headers=_headers(adapter, "admin"),
            )
            payload = await response.json()

    assert response.status in {400, 409}
    assert payload["error"]["code"] == expected_code


@pytest.mark.asyncio
async def test_default_model_cannot_be_disabled_or_deleted(adapter):
    model = _chat_model()
    with patch.object(adapter, "_read_web_models", return_value=[model]), \
            patch.object(adapter, "_is_default_web_model", return_value=True):
        async with TestClient(TestServer(_make_app(adapter))) as client:
            disable_response = await client.put(
                "/api/models/custom-chat",
                headers=_headers(adapter, "admin"),
                json={"enabled": False},
            )
            delete_response = await client.delete(
                "/api/models/custom-chat",
                headers=_headers(adapter, "admin"),
            )
            disable_payload = await disable_response.json()
            delete_payload = await delete_response.json()

    assert disable_response.status == 409
    assert disable_payload["error"]["code"] == "default_model_protected"
    assert delete_response.status == 409
    assert delete_payload["error"]["code"] == "default_model_protected"
