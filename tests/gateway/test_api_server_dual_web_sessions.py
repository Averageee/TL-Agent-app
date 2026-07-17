"""Contract tests for isolated user and administrator web sessions."""

import json
import sqlite3
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway.config import PlatformConfig
from gateway.platforms.api_server import APIServerAdapter, cors_middleware


TEST_API_KEY = "test-api-key"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_KEY}"}


def _make_app(adapter: APIServerAdapter) -> web.Application:
    app = web.Application(middlewares=[cors_middleware])
    app["api_server_adapter"] = adapter
    app.router.add_post("/api/auth/login", adapter._handle_web_login)
    app.router.add_post("/api/auth/logout", adapter._handle_web_logout)
    app.router.add_get("/api/auth/me", adapter._handle_web_me)
    app.router.add_post("/api/admin/auth/login", adapter._handle_admin_login)
    app.router.add_post("/api/admin/auth/logout", adapter._handle_admin_logout)
    app.router.add_get("/api/admin/auth/me", adapter._handle_admin_me)
    app.router.add_get("/api/users", adapter._handle_list_web_users)
    app.router.add_get("/api/user-preferences", adapter._handle_get_user_preferences)
    app.router.add_post("/v1/runs", adapter._handle_runs)
    return app


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    monkeypatch.setattr(APIServerAdapter, "_WEB_PASSWORD_ITERATIONS", 1)
    monkeypatch.setenv("HERMES_WEB_ADMINS", "admin")
    instance = APIServerAdapter(PlatformConfig(enabled=True, extra={"key": TEST_API_KEY}))
    users_path = tmp_path / "web_users.json"
    users_path.write_text(
        json.dumps([
            {
                "employee_id": "u1001",
                "name": "Test User",
                "enabled": True,
                "password_hash": instance._hash_web_password("User1234"),
            },
            {
                "employee_id": "admin",
                "name": "Test Admin",
                "enabled": True,
                "password_hash": instance._hash_web_password("Admin1234"),
            },
        ]),
        encoding="utf-8",
    )
    monkeypatch.setattr(instance, "_web_users_path", lambda: users_path)
    monkeypatch.setattr(instance, "_web_auth_db_path", lambda: tmp_path / "web_auth.sqlite3")
    monkeypatch.setattr(
        instance,
        "_web_user_preferences_path",
        lambda: tmp_path / "web_user_preferences.json",
    )
    return instance


async def _login(client: TestClient, path: str, employee_id: str, password: str):
    return await client.post(
        path,
        headers=AUTH_HEADERS,
        json={"employee_id": employee_id, "password": password},
    )


def test_existing_session_table_is_migrated_as_legacy(adapter):
    path = adapter._web_auth_db_path()
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE web_sessions ("
            "session_id TEXT PRIMARY KEY, employee_id TEXT NOT NULL, "
            "created_at REAL NOT NULL, expires_at REAL NOT NULL, last_seen_at REAL NOT NULL, "
            "user_agent TEXT, ip TEXT)"
        )
        conn.execute(
            "INSERT INTO web_sessions VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("old-session", "u1001", 1, time.time() + 3600, 1, "pytest", "127.0.0.1"),
        )

    adapter._ensure_web_auth_db()
    with sqlite3.connect(path) as conn:
        columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(web_sessions)")}
        kind = conn.execute(
            "SELECT session_kind FROM web_sessions WHERE session_id = ?",
            ("old-session",),
        ).fetchone()[0]

    assert "session_kind" in columns
    assert kind == "legacy"


@pytest.mark.asyncio
async def test_user_and_admin_sessions_coexist_in_one_browser(adapter):
    async with TestClient(TestServer(_make_app(adapter))) as client:
        user_login = await _login(client, "/api/auth/login", "u1001", "User1234")
        admin_login = await _login(client, "/api/admin/auth/login", "admin", "Admin1234")

        assert user_login.status == 200
        assert admin_login.status == 200
        user_token = user_login.cookies[adapter._WEB_USER_SESSION_COOKIE].value
        admin_token = admin_login.cookies[adapter._WEB_ADMIN_SESSION_COOKIE].value
        cookies = (
            f"{adapter._WEB_USER_SESSION_COOKIE}={user_token}; "
            f"{adapter._WEB_ADMIN_SESSION_COOKIE}={admin_token}"
        )

        user_me = await client.get(
            "/api/auth/me",
            headers={**AUTH_HEADERS, "Cookie": cookies},
        )
        admin_me = await client.get(
            "/api/admin/auth/me",
            headers={**AUTH_HEADERS, "Cookie": cookies},
        )
        user_preferences = await client.get(
            "/api/user-preferences",
            headers={
                **AUTH_HEADERS,
                "Cookie": cookies,
                "X-Hermes-Expected-User": "u1001",
            },
        )
        admin_users = await client.get(
            "/api/users",
            headers={
                **AUTH_HEADERS,
                "Cookie": cookies,
                "X-Hermes-Expected-User": "admin",
            },
        )
        user_payload = await user_me.json()
        admin_payload = await admin_me.json()

    assert user_payload["data"]["employee_id"] == "u1001"
    assert admin_payload["data"]["employee_id"] == "admin"
    assert user_preferences.status == 200
    assert admin_users.status == 200


@pytest.mark.asyncio
async def test_non_admin_login_does_not_issue_admin_cookie(adapter):
    async with TestClient(TestServer(_make_app(adapter))) as client:
        response = await _login(client, "/api/admin/auth/login", "u1001", "User1234")
        payload = await response.json()

    assert response.status == 403
    assert payload["error"]["code"] == "not_admin"
    assert adapter._WEB_ADMIN_SESSION_COOKIE not in response.cookies


@pytest.mark.asyncio
async def test_expected_user_mismatch_blocks_storage_and_runs(adapter):
    async with TestClient(TestServer(_make_app(adapter))) as client:
        login = await _login(client, "/api/auth/login", "u1001", "User1234")
        user_token = login.cookies[adapter._WEB_USER_SESSION_COOKIE].value
        headers = {
            **AUTH_HEADERS,
            "Cookie": f"{adapter._WEB_USER_SESSION_COOKIE}={user_token}",
            "X-Hermes-Expected-User": "admin",
        }
        preferences = await client.get("/api/user-preferences", headers=headers)
        run = await client.post("/v1/runs", headers=headers, json={"input": "hello"})
        preferences_payload = await preferences.json()
        run_payload = await run.json()

    assert preferences.status == 409
    assert preferences_payload["error"]["code"] == "session_identity_mismatch"
    assert run.status == 409
    assert run_payload["error"]["code"] == "session_identity_mismatch"


@pytest.mark.asyncio
async def test_session_token_cannot_be_used_in_the_other_cookie_scope(adapter):
    async with TestClient(TestServer(_make_app(adapter))) as client:
        admin_login = await _login(client, "/api/admin/auth/login", "admin", "Admin1234")
        admin_token = admin_login.cookies[adapter._WEB_ADMIN_SESSION_COOKIE].value
        response = await client.get(
            "/api/auth/me",
            headers={
                **AUTH_HEADERS,
                "Cookie": f"{adapter._WEB_USER_SESSION_COOKIE}={admin_token}",
            },
        )
        payload = await response.json()

    assert response.status == 401
    assert payload["error"]["code"] == "session_scope_mismatch"


@pytest.mark.asyncio
async def test_admin_logout_preserves_user_session(adapter):
    async with TestClient(TestServer(_make_app(adapter))) as client:
        user_login = await _login(client, "/api/auth/login", "u1001", "User1234")
        admin_login = await _login(client, "/api/admin/auth/login", "admin", "Admin1234")
        user_token = user_login.cookies[adapter._WEB_USER_SESSION_COOKIE].value
        admin_token = admin_login.cookies[adapter._WEB_ADMIN_SESSION_COOKIE].value
        cookies = (
            f"{adapter._WEB_USER_SESSION_COOKIE}={user_token}; "
            f"{adapter._WEB_ADMIN_SESSION_COOKIE}={admin_token}"
        )

        logout = await client.post(
            "/api/admin/auth/logout",
            headers={**AUTH_HEADERS, "Cookie": cookies},
        )
        user_me = await client.get(
            "/api/auth/me",
            headers={
                **AUTH_HEADERS,
                "Cookie": f"{adapter._WEB_USER_SESSION_COOKIE}={user_token}",
            },
        )
        user_payload = await user_me.json()

    assert logout.status == 200
    assert user_me.status == 200
    assert user_payload["data"]["employee_id"] == "u1001"


@pytest.mark.asyncio
async def test_legacy_cookie_remains_user_only_during_transition(adapter):
    path = adapter._ensure_web_auth_db()
    session_id = "legacy-session"
    now = time.time()
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO web_sessions("
            "session_id, employee_id, session_kind, created_at, expires_at, last_seen_at, user_agent, ip"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (session_id, "u1001", "legacy", now, now + 3600, now, "pytest", "127.0.0.1"),
        )

    legacy_cookie = f"{adapter._WEB_LEGACY_SESSION_COOKIE}={session_id}"
    async with TestClient(TestServer(_make_app(adapter))) as client:
        user_me = await client.get(
            "/api/auth/me",
            headers={**AUTH_HEADERS, "Cookie": legacy_cookie},
        )
        admin_me = await client.get(
            "/api/admin/auth/me",
            headers={**AUTH_HEADERS, "Cookie": legacy_cookie},
        )

    assert user_me.status == 200
    assert admin_me.status == 401
