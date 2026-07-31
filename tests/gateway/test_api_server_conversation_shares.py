import json
import sqlite3
import time
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway import business_artifacts
from gateway.config import PlatformConfig
from gateway.platforms import api_server_share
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
            (session_id, employee_id, "user", now, now + 3600, now, "pytest", "127.0.0.1"),
        )
    return {
        "Authorization": f"Bearer {TEST_API_KEY}",
        "Cookie": f"{adapter._WEB_USER_SESSION_COOKIE}={session_id}",
        "X-Hermes-Expected-User": employee_id,
    }


def _make_app(adapter: APIServerAdapter) -> web.Application:
    app = web.Application(middlewares=[cors_middleware])
    app.router.add_post("/api/conversation-shares", adapter._handle_upsert_conversation_share)
    app.router.add_get("/api/conversation-shares/{session_id}", adapter._handle_get_conversation_share)
    app.router.add_delete("/api/conversation-shares/{session_id}", adapter._handle_revoke_conversation_share)
    app.router.add_get("/api/conversation-shares/public/{token}", adapter._handle_public_conversation_share)
    app.router.add_get(
        "/api/conversation-shares/public/{token}/files/{file_id}",
        adapter._handle_public_conversation_share_file,
    )
    return app


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    instance = APIServerAdapter(PlatformConfig(enabled=True, extra={"key": TEST_API_KEY}))
    monkeypatch.setattr(instance, "_web_auth_db_path", lambda: home / "web_auth.sqlite3")
    users_path = home / "web_users.json"
    users_path.parent.mkdir(parents=True, exist_ok=True)
    users_path.write_text(
        json.dumps([
            {"employee_id": "u1001", "name": "张三", "enabled": True},
            {"employee_id": "u1002", "name": "李四", "enabled": True},
        ], ensure_ascii=False),
        encoding="utf-8",
    )
    monkeypatch.setattr(instance, "_web_users_path", lambda: users_path)
    attachments_root = tmp_path / "attachments"
    monkeypatch.setattr(
        instance,
        "_web_attachment_dir",
        lambda user, session_id: attachments_root / user / session_id,
    )
    monkeypatch.setattr(
        instance,
        "_legacy_web_attachment_dir",
        lambda user, session_id: tmp_path / "legacy" / user / session_id,
    )
    return instance


def _write_conversation(adapter: APIServerAdapter, owner: str, artifact: dict, attachment_id: str) -> None:
    path = adapter._web_conv_path(owner)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps([
            {
                "title": "测试分享",
                "conversation": {
                    "live": True,
                    "sessionId": "web-session-1",
                    "turns": [
                        {
                            "user": "第一问",
                            "answer": "第一答",
                            "status": "done",
                            "process": [{"kind": "think", "text": "不得公开"}],
                            "artifacts": [],
                            "attachmentIds": [attachment_id],
                        },
                        {
                            "user": "第二问",
                            "answer": f"第二答\n\n[下载报告]({artifact['download_url']})",
                            "status": "done",
                            "artifacts": [artifact],
                            "attachmentIds": [],
                        },
                    ],
                },
            }
        ], ensure_ascii=False),
        encoding="utf-8",
    )


def _write_attachment(adapter: APIServerAdapter, owner: str, attachment_id: str) -> Path:
    target_dir = adapter._web_attachment_dir(owner, "web-session-1")
    target_dir.mkdir(parents=True, exist_ok=True)
    source = target_dir / f"{attachment_id}.txt"
    source.write_text("attachment snapshot", encoding="utf-8")
    metadata = {
        "id": attachment_id,
        "user_id": owner,
        "session_id": "web-session-1",
        "name": "原始附件.txt",
        "size": source.stat().st_size,
        "mime_type": "text/plain",
        "kind": "document",
        "stored_name": source.name,
        "status": "ready",
    }
    (target_dir / f"{attachment_id}.json").write_text(
        json.dumps(metadata, ensure_ascii=False), encoding="utf-8"
    )
    return source


def test_v1_share_manifest_defaults_to_complete_turn(adapter):
    public = adapter._public_share({
        "token": "a" * 43,
        "title": "旧分享",
        "owner_name": "张三",
        "shared_at": 1,
        "expires_at": 2,
        "turns": [{"index": 0, "user": "旧问题", "answer": "旧回答", "files": []}],
    })

    assert public["turns"][0]["include_question"] is True
    assert public["turns"][0]["include_answer"] is True
    assert public["turns"][0]["user"] == "旧问题"
    assert public["turns"][0]["answer"] == "旧回答"


@pytest.mark.asyncio
async def test_share_is_owner_scoped_and_public_snapshot_is_minimal(adapter, tmp_path):
    generated = tmp_path / "report.txt"
    generated.write_text("generated snapshot", encoding="utf-8")
    artifact = business_artifacts.register_file(
        "u1001", generated, filename="报告.txt", session_id="web-session-1"
    )
    attachment_id = "a" * 16
    _write_attachment(adapter, "u1001", attachment_id)
    _write_conversation(adapter, "u1001", artifact, attachment_id)

    async with TestClient(TestServer(_make_app(adapter))) as client:
        response = await client.post(
            "/api/conversation-shares",
            headers=_headers(adapter, "u1001"),
            json={"session_id": "web-session-1", "turn_indexes": [1]},
        )
        created = await response.json()
        token = created["share_path"].split("/")[-1]

        public_response = await client.get(f"/api/conversation-shares/public/{token}")
        public = (await public_response.json())["data"]
        foreign = await client.post(
            "/api/conversation-shares",
            headers=_headers(adapter, "u1002"),
            json={"session_id": "web-session-1", "turn_indexes": [1]},
        )

    assert response.status == 200
    assert public_response.status == 200
    assert public["owner_name"] == "张三"
    assert "owner_id" not in public
    assert "session_id" not in public
    assert [turn["user"] for turn in public["turns"]] == ["第二问"]
    assert "不得公开" not in json.dumps(public, ensure_ascii=False)
    assert "/api/artifacts/" not in public["turns"][0]["answer"]
    assert public["turns"][0]["files"][0]["filename"] == "报告.txt"
    assert foreign.status == 404


@pytest.mark.asyncio
async def test_share_can_select_question_and_answer_independently(adapter, tmp_path):
    generated = tmp_path / "partial-report.txt"
    generated.write_text("generated snapshot", encoding="utf-8")
    artifact = business_artifacts.register_file(
        "u1001", generated, filename="局部报告.txt", session_id="web-session-1"
    )
    attachment_id = "d" * 16
    _write_attachment(adapter, "u1001", attachment_id)
    _write_conversation(adapter, "u1001", artifact, attachment_id)

    async with TestClient(TestServer(_make_app(adapter))) as client:
        headers = _headers(adapter, "u1001")
        response = await client.post(
            "/api/conversation-shares",
            headers=headers,
            json={
                "session_id": "web-session-1",
                "turn_selections": [
                    {"index": 0, "include_question": True, "include_answer": False},
                    {"index": 1, "include_question": False, "include_answer": True},
                ],
            },
        )
        created = await response.json()
        token = created["share_path"].split("/")[-1]
        public = (await (await client.get(f"/api/conversation-shares/public/{token}")).json())["data"]
        status = await (
            await client.get("/api/conversation-shares/web-session-1", headers=headers)
        ).json()

    assert response.status == 200
    assert public["turns"][0] == {
        "index": 0,
        "include_question": True,
        "include_answer": False,
        "user": "第一问",
        "answer": "",
        "files": [],
    }
    assert public["turns"][1]["include_question"] is False
    assert public["turns"][1]["include_answer"] is True
    assert public["turns"][1]["user"] == ""
    assert public["turns"][1]["answer"] == "第二答"
    assert [file["filename"] for file in public["turns"][1]["files"]] == ["局部报告.txt"]
    assert status["turn_selections"] == [
        {"index": 0, "include_question": True, "include_answer": False},
        {"index": 1, "include_question": False, "include_answer": True},
    ]


@pytest.mark.asyncio
async def test_share_reuses_token_includes_owned_files_and_revoke_deletes_snapshot(
    adapter, tmp_path, monkeypatch
):
    artifact = business_artifacts.create_html(
        "u1001",
        "报告页面",
        '<main><h1>报告页面</h1><a href="https://example.com">来源</a></main>',
        filename="报告页面.html",
        session_id="web-session-1",
    )
    attachment_id = "b" * 16
    attachment_source = _write_attachment(adapter, "u1001", attachment_id)
    _write_conversation(adapter, "u1001", artifact, attachment_id)
    share_now = [1_800_000_000.0]
    monkeypatch.setattr(api_server_share.time, "time", lambda: share_now[0])

    async with TestClient(TestServer(_make_app(adapter))) as client:
        headers = _headers(adapter, "u1001")
        first = await client.post(
            "/api/conversation-shares",
            headers=headers,
            json={"session_id": "web-session-1", "turn_indexes": [1]},
        )
        first_payload = await first.json()
        token = first_payload["share_path"].split("/")[-1]
        first_expiry = first_payload["expires_at"]

        share_now[0] += 10
        second = await client.post(
            "/api/conversation-shares",
            headers=headers,
            json={"session_id": "web-session-1", "turn_indexes": [0, 1]},
        )
        second_payload = await second.json()
        public = (await (await client.get(f"/api/conversation-shares/public/{token}")).json())["data"]
        files = [file for turn in public["turns"] for file in turn["files"]]

        original_artifact = business_artifacts.get_artifact("u1001", artifact["id"])
        Path(original_artifact["path"]).unlink()
        attachment_source.unlink()
        downloads = []
        for file in files:
            download = await client.get(file["download_url"])
            downloads.append({
                "kind": file["kind"],
                "status": download.status,
                "body": await download.read(),
                "content_type": download.headers.get("Content-Type", ""),
                "disposition": download.headers.get("Content-Disposition", ""),
                "nosniff": download.headers.get("X-Content-Type-Options", ""),
            })

        revoke = await client.delete("/api/conversation-shares/web-session-1", headers=headers)
        revoke_payload = await revoke.json()
        gone = await client.get(f"/api/conversation-shares/public/{token}")

    assert second_payload["share_path"] == first_payload["share_path"]
    assert second_payload["expires_at"] > first_expiry
    assert [turn["index"] for turn in public["turns"]] == [0, 1]
    assert {file["kind"] for file in files} == {"attachment", "generated"}
    assert all(item["status"] == 200 and item["body"] for item in downloads)
    generated_download = next(item for item in downloads if item["kind"] == "generated")
    assert generated_download["content_type"].startswith("text/html")
    assert generated_download["disposition"].startswith("attachment;")
    assert generated_download["nosniff"] == "nosniff"
    assert revoke.status == 200
    assert revoke_payload["revoked"] is True
    assert gone.status == 410
    assert not adapter._share_token_dir(token).exists()
@pytest.mark.asyncio
async def test_expired_share_returns_410_and_is_removed(adapter, tmp_path):
    generated = tmp_path / "report.txt"
    generated.write_text("generated snapshot", encoding="utf-8")
    artifact = business_artifacts.register_file(
        "u1001", generated, filename="报告.txt", session_id="web-session-1"
    )
    attachment_id = "c" * 16
    _write_attachment(adapter, "u1001", attachment_id)
    _write_conversation(adapter, "u1001", artifact, attachment_id)

    async with TestClient(TestServer(_make_app(adapter))) as client:
        created = await client.post(
            "/api/conversation-shares",
            headers=_headers(adapter, "u1001"),
            json={"session_id": "web-session-1", "turn_indexes": [1]},
        )
        token = (await created.json())["share_path"].split("/")[-1]
        manifest_path = adapter._share_token_dir(token) / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["expires_at"] = 1
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

        gone = await client.get(f"/api/conversation-shares/public/{token}")
        payload = await gone.json()

    assert gone.status == 410
    assert payload["error"]["code"] == "share_gone"
    assert not adapter._share_token_dir(token).exists()
