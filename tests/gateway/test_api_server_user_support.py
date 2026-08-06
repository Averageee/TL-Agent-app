"""Tests for per-user UI preferences and web feedback endpoints."""

import asyncio
import json
import sqlite3
import time
from unittest.mock import AsyncMock, call, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway.config import PlatformConfig
from gateway.platforms.api_server import (
    APIServerAdapter,
    _business_workflow_suggested_name,
    cors_middleware,
)

TEST_API_KEY = "test-api-key"


def test_business_workflow_suggested_name_is_concise_chinese_summary():
    systems = [
        {"id": f"plant-{letter.lower()}", "name": f"{letter}水厂"}
        for letter in "ABCD"
    ]
    steps = [{"query": "查询所有水位和液位数据"}]

    assert _business_workflow_suggested_name(systems, steps) == "四水厂水位汇总"


def _headers(
    adapter: APIServerAdapter,
    employee_id: str,
    session_kind: str | None = None,
) -> dict[str, str]:
    session_kind = session_kind or ("admin" if employee_id == "admin" else "user")
    session_id = f"test-session-{session_kind}-{employee_id}"
    auth_path = adapter._ensure_web_auth_db()
    now = time.time()
    with sqlite3.connect(auth_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO web_sessions("
            "session_id, employee_id, session_kind, created_at, expires_at, last_seen_at, user_agent, ip"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                session_id,
                employee_id,
                session_kind,
                now,
                now + 3600,
                now,
                "pytest",
                "127.0.0.1",
            ),
        )
    return {
        "Authorization": f"Bearer {TEST_API_KEY}",
        "Cookie": f"{adapter._web_session_cookie_name(session_kind)}={session_id}",
        "X-Hermes-Session-Key": employee_id,
        "X-Hermes-Expected-User": employee_id,
    }


def _make_app(adapter: APIServerAdapter) -> web.Application:
    app = web.Application(middlewares=[cors_middleware])
    app["api_server_adapter"] = adapter
    app.router.add_get("/api/user-preferences", adapter._handle_get_user_preferences)
    app.router.add_put("/api/user-preferences", adapter._handle_save_user_preferences)
    app.router.add_get("/api/users", adapter._handle_list_web_users)
    app.router.add_put("/api/users/{employee_id}", adapter._handle_update_web_user)
    app.router.add_delete("/api/users/{employee_id}", adapter._handle_delete_web_user)
    app.router.add_get(
        "/api/admin/users/{employee_id}/conversations",
        adapter._handle_admin_user_conversations,
    )
    app.router.add_get(
        "/api/admin/users/{employee_id}/conversations/{session_id}",
        adapter._handle_admin_user_conversation,
    )
    app.router.add_get("/api/feedback", adapter._handle_list_web_feedback)
    app.router.add_post("/api/feedback", adapter._handle_create_web_feedback)
    app.router.add_patch("/api/feedback/{feedback_id}", adapter._handle_update_web_feedback)
    app.router.add_get("/api/skills", adapter._handle_list_web_skills)
    app.router.add_get("/api/dashboard/model-usage-share", adapter._handle_dashboard_model_usage_share)
    app.router.add_get("/api/dashboard/kb-hit-rates", adapter._handle_dashboard_kb_hit_rates)
    app.router.add_post("/api/skills", adapter._handle_create_web_skill)
    app.router.add_get("/api/skills/{name}/versions", adapter._handle_list_web_skill_versions)
    app.router.add_post("/api/skills/{name}/rollback", adapter._handle_rollback_web_skill)
    app.router.add_put("/api/skills/{name}", adapter._handle_update_web_skill)
    app.router.add_get("/api/business-systems", adapter._handle_list_business_systems)
    app.router.add_post("/api/business-systems", adapter._handle_create_business_system)
    app.router.add_post(
        "/api/business-systems/{system_id}/discover",
        adapter._handle_discover_business_system,
    )
    app.router.add_post(
        "/api/business-systems/{system_id}/test",
        adapter._handle_test_business_system,
    )
    app.router.add_get(
        "/api/business-discovery-jobs",
        adapter._handle_list_business_discovery_jobs,
    )
    app.router.add_get(
        "/api/business-discovery-jobs/{job_id}",
        adapter._handle_get_business_discovery_job,
    )
    app.router.add_post(
        "/api/business-discovery-jobs/{job_id}/cancel",
        adapter._handle_cancel_business_discovery_job,
    )
    app.router.add_delete(
        "/api/business-systems/{system_id}",
        adapter._handle_delete_business_system,
    )
    app.router.add_get("/api/business-workflows", adapter._handle_list_business_workflows)
    app.router.add_get(
        "/api/admin/business-workflows",
        adapter._handle_list_admin_business_workflows,
    )
    app.router.add_post("/api/business-workflows", adapter._handle_save_business_workflow)
    app.router.add_delete(
        "/api/business-workflows/{workflow_id}",
        adapter._handle_delete_business_workflow,
    )
    app.router.add_patch(
        "/api/business-workflows/{workflow_id}",
        adapter._handle_update_business_workflow,
    )
    app.router.add_get(
        "/api/business-workflow-categories",
        adapter._handle_list_business_workflow_categories,
    )
    app.router.add_post(
        "/api/business-workflow-categories",
        adapter._handle_create_business_workflow_category,
    )
    app.router.add_patch(
        "/api/business-workflow-categories/{category_id}",
        adapter._handle_update_business_workflow_category,
    )
    app.router.add_delete(
        "/api/business-workflow-categories/{category_id}",
        adapter._handle_delete_business_workflow_category,
    )
    return app


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    adapter = APIServerAdapter(PlatformConfig(enabled=True, extra={"key": TEST_API_KEY}))
    users_path = tmp_path / "web_users.json"
    users_path.write_text(
        json.dumps([
            {"employee_id": "u1001", "name": "Test User", "enabled": True},
            {"employee_id": "admin", "name": "Test Admin", "enabled": True},
        ]),
        encoding="utf-8",
    )
    monkeypatch.setattr(adapter, "_web_users_path", lambda: users_path)
    monkeypatch.setattr(adapter, "_web_auth_db_path", lambda: tmp_path / "web_auth.sqlite3")
    return adapter


def test_tl_agent_identity_prompt_includes_answer_format_rules():
    prompt = APIServerAdapter._tl_agent_identity_prompt("专家自定义指令")

    assert prompt.startswith("专家自定义指令\n\n")
    assert "【最终答案格式与视觉规范】" in prompt
    assert "标准 Markdown" in prompt
    assert "**加粗**" in prompt
    assert "emoji" in prompt
    assert "禁止编造图片 URL" in prompt
    assert "用户明确指定纯文本、JSON、代码、表格或其他格式" in prompt
    assert "【回答图表规范】" in prompt
    assert "```echarts" in prompt
    assert '"type":"bar 或 line"' in prompt
    assert '"type":"pie"' in prompt
    assert "围栏内只能输出严格 JSON" in prompt
    assert "禁止编造、补齐或推测数值" in prompt
    assert "用户明确要求不使用图表时" in prompt


@pytest.mark.asyncio
async def test_dashboard_model_usage_merges_configured_aliases_and_case_variants(adapter):
    now = time.time()
    records = [
        {"created_at": now, "model": "deepseek-v4-pro"},
        {"created_at": now, "model": "Deepseek-V4-Pro"},
        {"created_at": now, "model": "DEEPSEEK-V4-PRO"},
        {"created_at": now, "model": "Kimi-K2.6"},
        {"created_at": now, "model": "kimi-k2.6"},
        {"created_at": now, "model": "Qwen2.5"},
        {"created_at": now, "model": "Qwen/Qwen2.5-14B-Instruct"},
    ]
    configured = [
        {"id": "deepseek-v4-pro", "name": "deepseek-v4-pro", "model": "Deepseek-V4-Pro"},
        {"id": "kimi-k2.6", "name": "Kimi-K2.6", "model": "kimi-k2.6"},
        {"id": "Qwen2.5", "name": "Qwen2.5", "model": "Qwen/Qwen2.5-14B-Instruct"},
    ]

    with patch.object(adapter, "_read_dashboard_run_metrics", return_value=records), \
            patch.object(adapter, "_read_web_models", return_value=configured):
        async with TestClient(TestServer(_make_app(adapter))) as client:
            response = await client.get(
                "/api/dashboard/model-usage-share",
                headers=_headers(adapter, "admin"),
            )
            assert response.status == 200
            data = (await response.json())["data"]

    assert data["total"] == 7
    assert [(item["label"], item["count"]) for item in data["items"]] == [
        ("Deepseek-V4-Pro", 3),
        ("kimi-k2.6", 2),
        ("Qwen/Qwen2.5-14B-Instruct", 2),
    ]


@pytest.mark.asyncio
async def test_dashboard_kb_hit_rates_only_include_enabled_catalog_entries(adapter, tmp_path):
    now = time.time()
    records = [
        {
            "created_at": now,
            "knowledge_bases": ["Current KB"],
            "kb_search_attempts": 1,
            "kb_search_hits": 1,
        },
        {
            "created_at": now,
            "knowledge_bases": ["current kb"],
            "kb_search_attempts": 1,
            "kb_search_hits": 0,
        },
        {
            "created_at": now,
            "knowledge_bases": ["deleted-kb"],
            "kb_search_attempts": 1,
            "kb_search_hits": 1,
        },
        {
            "created_at": now,
            "knowledge_bases": ["Disabled KB"],
            "kb_search_attempts": 1,
            "kb_search_hits": 1,
        },
    ]
    catalog_path = tmp_path / "web_catalog.json"
    catalog_path.write_text(
        json.dumps({
            "knowledgeBases": [
                {"name": "Current KB", "enabled": True},
                {"name": "Disabled KB", "enabled": False},
            ],
        }),
        encoding="utf-8",
    )

    with patch.object(adapter, "_read_dashboard_run_metrics", return_value=records), \
            patch.object(adapter, "_web_catalog_path", return_value=catalog_path):
        async with TestClient(TestServer(_make_app(adapter))) as client:
            response = await client.get(
                "/api/dashboard/kb-hit-rates",
                headers=_headers(adapter, "admin"),
            )
            assert response.status == 200
            data = (await response.json())["data"]

    assert data["items"] == [{
        "label": "Current KB",
        "attempts": 2,
        "hits": 1,
        "value": 50.0,
    }]


@pytest.mark.asyncio
async def test_session_key_header_does_not_authenticate(adapter):
    app = _make_app(adapter)
    async with TestClient(TestServer(app)) as client:
        response = await client.get(
            "/api/user-preferences",
            headers={
                "Authorization": f"Bearer {TEST_API_KEY}",
                "X-Hermes-Session-Key": "u1001",
            },
        )
        assert response.status == 401
        assert (await response.json())["error"]["code"] == "not_authenticated"


@pytest.mark.asyncio
async def test_business_system_connection_endpoints_use_authenticated_plugin_dispatch(adapter):
    calls = []

    async def dispatch(user, args, **kwargs):
        calls.append((user, args, kwargs))
        if args["action"] == "list_systems":
            return {"success": True, "systems": []}
        if args["action"] == "register_and_start_discovery":
            return {"success": True, "system": {"id": args["system_id"]}, "job": {"id": "job-1"}}
        if args["action"] == "start_discovery":
            return {"success": True, "job": {"id": "job-2"}}
        if args["action"] == "list_discovery_jobs":
            return {"success": True, "jobs": [{"id": "job-2", "system_id": "plant-a"}]}
        if args["action"] == "get_discovery_job":
            return {"success": True, "job": {"id": args["job_id"], "status": "running"}}
        if args["action"] == "cancel_discovery_job":
            return {"success": True, "job": {"id": args["job_id"], "status": "cancelling"}}
        if args["action"] == "test_connection":
            return {"success": True, "reachable": True, "operation_id": "levels"}
        return {"success": True, "deleted": args["system_id"]}

    app = _make_app(adapter)
    with (
        patch.object(adapter, "_web_admins", return_value={"admin"}),
        patch.object(adapter, "_run_business_system_action", new=AsyncMock(side_effect=dispatch)),
    ):
        async with TestClient(TestServer(app)) as client:
            user_headers = _headers(adapter, "u1001")
            admin_headers = _headers(adapter, "admin")
            listed = await client.get("/api/business-systems", headers=user_headers)
            forbidden = await client.post(
                "/api/business-systems",
                headers=user_headers,
                json={
                    "system_id": "forbidden-system",
                    "name": "Forbidden System",
                    "base_url": "https://plant.example.com",
                    "auth_type": "none",
                },
            )
            forbidden_body = await forbidden.json()
            created = await client.post(
                "/api/business-systems",
                headers=admin_headers,
                json={
                    "system_id": "plant-a",
                    "name": "Plant A",
                    "base_url": "https://plant.example.com",
                    "auth_type": "form",
                    "username": "reader",
                    "password": "secret",
                    "ignored": "not-forwarded",
                },
            )
            discovered = await client.post(
                "/api/business-systems/plant-a/discover",
                headers=admin_headers,
                json={},
            )
            jobs = await client.get("/api/business-discovery-jobs", headers=admin_headers)
            job = await client.get("/api/business-discovery-jobs/job-2", headers=admin_headers)
            cancelled = await client.post(
                "/api/business-discovery-jobs/job-2/cancel",
                headers=admin_headers,
            )
            tested = await client.post(
                "/api/business-systems/plant-a/test",
                headers=admin_headers,
            )
            deleted = await client.delete("/api/business-systems/plant-a", headers=admin_headers)

    assert listed.status == 200
    assert forbidden.status == 403
    assert forbidden_body["error"]["code"] == "not_admin"
    assert created.status == 202
    assert discovered.status == 202
    assert jobs.status == 200
    assert job.status == 200
    assert cancelled.status == 200
    assert tested.status == 200
    assert deleted.status == 200
    assert [item[1]["action"] for item in calls] == [
        "list_systems", "register_and_start_discovery", "start_discovery",
        "list_discovery_jobs", "get_discovery_job", "cancel_discovery_job",
        "test_connection", "delete_system",
    ]
    assert calls[0][0] == "u1001"
    assert all(item[0] == "admin" for item in calls[1:])
    assert all(item[2].get("admin_authorized") is True for item in calls[1:])
    assert "ignored" not in calls[1][1]


@pytest.mark.asyncio
async def test_completed_business_run_saves_and_installs_owned_workflow_skill(
    adapter,
    tmp_path,
    monkeypatch,
):
    skills_path = tmp_path / "web_user_skills.json"
    monkeypatch.setattr(adapter, "_web_user_skills_path", lambda: skills_path)
    adapter._run_statuses["run-owned"] = {
        "run_id": "run-owned",
        "status": "completed",
        "owner": "u1001",
        "business_workflow_candidate": {
            "eligible": True,
            "suggested_name": "多系统液位汇总",
            "default_inputs": {"days": 7, "output": "table"},
        },
        "business_workflow_steps": [
            {"system_id": "plant-a", "operation_id": "levels", "parameter_bindings": {}},
            {"system_id": "plant-b", "operation_id": "levels", "parameter_bindings": {}},
        ],
    }
    calls = []

    async def dispatch(user, args):
        calls.append((user, args))
        return {
            "success": True,
            "updated": False,
            "workflow": {"id": "workflow-owned", "name": args["name"]},
            "skill": {
                "name": "business-workflow-owned",
                "display_name": args["name"],
                "description": "Owned workflow",
            },
        }

    with patch.object(adapter, "_run_business_system_action", new=AsyncMock(side_effect=dispatch)):
        async with TestClient(TestServer(_make_app(adapter))) as client:
            response = await client.post(
                "/api/business-workflows",
                headers=_headers(adapter, "u1001"),
                json={
                    "run_id": "run-owned",
                    "name": "四水厂液位汇总",
                    "category_id": "category-operations",
                    "default_inputs": {"days": 30, "output": "table"},
                },
            )
            forbidden = await client.post(
                "/api/business-workflows",
                headers=_headers(adapter, "admin"),
                json={"run_id": "run-owned", "name": "越权保存"},
            )

    assert response.status == 201
    assert forbidden.status == 401
    assert calls[0][0] == "u1001"
    assert calls[0][1]["action"] == "save_workflow"
    assert calls[0][1]["category_id"] == "category-operations"
    assert calls[0][1]["default_inputs"]["days"] == 30
    assert json.loads(skills_path.read_text(encoding="utf-8")) == {
        "u1001": ["business-workflow-owned"],
    }


@pytest.mark.asyncio
async def test_owned_workflow_must_be_uninstalled_before_delete(adapter, tmp_path, monkeypatch):
    skills_path = tmp_path / "web_user_skills.json"
    skills_path.write_text(
        json.dumps({"u1001": ["business-workflow-owned"]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(adapter, "_web_user_skills_path", lambda: skills_path)
    calls = []

    async def dispatch(user, args):
        calls.append((user, args))
        if args["action"] == "list_workflows":
            return {
                "success": True,
                "workflows": [{
                    "id": "workflow-owned",
                    "skill_name": "business-workflow-owned",
                }],
            }
        return {
            "success": True,
            "deleted": "workflow-owned",
            "skill_name": "business-workflow-owned",
        }

    with patch.object(adapter, "_run_business_system_action", new=AsyncMock(side_effect=dispatch)):
        async with TestClient(TestServer(_make_app(adapter))) as client:
            installed_response = await client.delete(
                "/api/business-workflows/workflow-owned",
                headers=_headers(adapter, "u1001"),
            )
            installed_body = await installed_response.json()
            adapter._set_user_skills("u1001", [])
            deleted_response = await client.delete(
                "/api/business-workflows/workflow-owned",
                headers=_headers(adapter, "u1001"),
            )

    assert installed_response.status == 409
    assert installed_body["error"]["code"] == "workflow_installed"
    assert deleted_response.status == 200
    assert [args["action"] for _user, args in calls] == [
        "list_workflows", "list_workflows", "delete_workflow",
    ]


@pytest.mark.asyncio
async def test_business_workflow_category_api_uses_current_user(adapter):
    calls = []

    async def dispatch(user, args):
        calls.append((user, args))
        if args["action"] == "delete_workflow_category" and args["category_id"] == "category-used":
            return {"success": False, "error": "该分类下还有 2 个技能，不能删除分类"}
        return {
            "success": True,
            "categories": [{
                "id": args.get("category_id") or "business-workflow",
                "name": args.get("name") or "业务工作流",
                "skill_count": 0,
            }],
            "default_category_id": "business-workflow",
            "workflow": {"id": args.get("workflow_id"), "category_id": args.get("category_id")},
        }

    with patch.object(adapter, "_run_business_system_action", new=AsyncMock(side_effect=dispatch)):
        async with TestClient(TestServer(_make_app(adapter))) as client:
            headers = _headers(adapter, "u1001")
            listed = await client.get("/api/business-workflow-categories", headers=headers)
            created = await client.post(
                "/api/business-workflow-categories",
                headers=headers,
                json={"name": "液位分析"},
            )
            renamed = await client.patch(
                "/api/business-workflow-categories/category-level",
                headers=headers,
                json={"name": "水位分析"},
            )
            moved = await client.patch(
                "/api/business-workflows/workflow-owned",
                headers=headers,
                json={"category_id": "category-level"},
            )
            blocked = await client.delete(
                "/api/business-workflow-categories/category-used",
                headers=headers,
            )
            deleted = await client.delete(
                "/api/business-workflow-categories/category-level",
                headers=headers,
            )

    assert [listed.status, created.status, renamed.status, moved.status, blocked.status, deleted.status] == [
        200, 201, 200, 200, 409, 200,
    ]
    assert all(user == "u1001" for user, _args in calls)
    assert [args["action"] for _user, args in calls] == [
        "list_workflow_categories",
        "create_workflow_category",
        "rename_workflow_category",
        "set_workflow_category",
        "delete_workflow_category",
        "delete_workflow_category",
    ]
    assert calls[2][1] == {
        "action": "rename_workflow_category",
        "category_id": "category-level",
        "name": "水位分析",
    }
    assert calls[3][1] == {
        "action": "set_workflow_category",
        "workflow_id": "workflow-owned",
        "category_id": "category-level",
    }


@pytest.mark.asyncio
async def test_business_workflow_candidate_recovers_from_exploration_failure(adapter):
    run_id = "run-capture"
    adapter._run_statuses[run_id] = {
        "run_id": run_id,
        "status": "running",
        "owner": "u1001",
        "workflow_capture_requested": True,
    }
    callback = adapter._make_run_event_callback(run_id, asyncio.get_running_loop())

    callback(
        "tool.started",
        tool_name="business_system",
        args={"action": "call_operation", "system_id": "plant-a", "operation_id": "levels"},
    )
    callback(
        "tool.completed",
        tool_name="business_system",
        result=json.dumps({"success": False, "error": "temporary failure"}),
        is_error=False,
    )
    failed = adapter._run_statuses[run_id]["business_workflow_candidate"]
    assert failed["eligible"] is False
    assert failed["capture_requested"] is True

    callback(
        "tool.started",
        tool_name="business_system",
        args={"action": "call_operation", "system_id": "plant-a", "operation_id": "levels"},
    )
    callback(
        "tool.completed",
        tool_name="business_system",
        result=json.dumps({
            "success": True,
            "workflow_step": {
                "system_id": "plant-a",
                "system_name": "A水厂",
                "operation_id": "levels",
                "query": "查询近7天水位",
                "parameter_bindings": {},
                "field_mapping": {},
            },
        }, ensure_ascii=False),
        is_error=False,
    )
    recovered = adapter._run_statuses[run_id]["business_workflow_candidate"]
    assert recovered["eligible"] is True


    assert recovered["suggested_name"] == "A水厂水位查询"
    assert recovered["expires_at"] > recovered["captured_at"]
    assert adapter._run_statuses[run_id]["business_workflow_failed_systems"] == []


@pytest.mark.asyncio
async def test_read_file_completion_clears_matching_pending_approval(adapter):
    run_id = "run-read-file-approval"
    adapter._run_statuses[run_id] = {
        "run_id": run_id,
        "status": "waiting_for_approval",
        "owner": "u1001",
        "pending_approval": {"tool": "read_file", "approval_id": "approval-read"},
    }
    adapter._run_approval_sessions[run_id] = "approval-session-read"
    adapter._run_streams[run_id] = asyncio.Queue()
    callback = adapter._make_run_event_callback(run_id, asyncio.get_running_loop())

    callback("tool.completed", tool_name="read_file", result='{"content":"ok"}', is_error=False)

    status = adapter._run_statuses[run_id]
    assert status["status"] == "running"
    assert status["pending_approval"] is None
    assert status["pending_approvals"] == []
    await asyncio.sleep(0)
    event = adapter._run_streams[run_id].get_nowait()
    assert event["approval_id"] == "approval-read"


def test_business_workflow_candidates_are_capped_per_user(adapter):
    for index in range(4):
        adapter._run_statuses[f"run-{index}"] = {
            "owner": "u1001",
            "updated_at": index,
            "business_workflow_candidate": {"captured_at": index, "eligible": True},
            "business_workflow_steps": [{"system_id": f"plant-{index}"}],
        }
    adapter._run_statuses["run-other"] = {
        "owner": "u1002",
        "business_workflow_candidate": {"captured_at": 0, "eligible": True},
    }

    adapter._prune_business_workflow_candidates("u1001")

    retained = [
        run_id for run_id, status in adapter._run_statuses.items()
        if status.get("owner") == "u1001" and status.get("business_workflow_candidate")
    ]
    assert set(retained) == {"run-1", "run-2", "run-3"}
    assert adapter._run_statuses["run-other"]["business_workflow_candidate"]


@pytest.mark.asyncio
async def test_user_preferences_are_saved_per_employee(adapter, tmp_path):
    preferences_path = tmp_path / "web_user_preferences.json"
    app = _make_app(adapter)
    with patch.object(adapter, "_web_user_preferences_path", return_value=preferences_path):
        async with TestClient(TestServer(app)) as client:
            headers = _headers(adapter, "u1001")
            response = await client.get("/api/user-preferences", headers=headers)
            assert response.status == 200
            assert (await response.json())["data"] == {"locale": "zh-CN"}

            response = await client.put(
                "/api/user-preferences",
                headers=headers,
                json={"locale": "en-US"},
            )
            assert response.status == 200

            response = await client.get("/api/user-preferences", headers=headers)
            assert (await response.json())["data"] == {"locale": "en-US"}
            assert json.loads(preferences_path.read_text(encoding="utf-8")) == {
                "u1001": {"locale": "en-US"},
            }


@pytest.mark.asyncio
async def test_user_preferences_reject_unknown_locale(adapter, tmp_path):
    app = _make_app(adapter)
    with patch.object(
        adapter,
        "_web_user_preferences_path",
        return_value=tmp_path / "web_user_preferences.json",
    ):
        async with TestClient(TestServer(app)) as client:
            response = await client.put(
                "/api/user-preferences",
                headers=_headers(adapter, "u1001"),
                json={"locale": "fr-FR"},
            )
            assert response.status == 400
            assert (await response.json())["error"]["code"] == "invalid_locale"


@pytest.mark.asyncio
async def test_feedback_is_stored_without_logging_message(adapter, tmp_path, caplog):
    feedback_path = tmp_path / "web_feedback.json"
    app = _make_app(adapter)
    with patch.object(adapter, "_web_feedback_path", return_value=feedback_path):
        async with TestClient(TestServer(app)) as client:
            response = await client.post(
                "/api/feedback",
                headers=_headers(adapter, "u1001"),
                json={
                    "category": "suggestion",
                    "message": "Please add a batch export action.",
                    "contact": "u1001@example.com",
                    "locale": "en-US",
                },
            )
            assert response.status == 201
            payload = await response.json()
            assert payload["object"] == "feedback"

    stored = json.loads(feedback_path.read_text(encoding="utf-8"))
    assert stored[0]["user_id"] == "u1001"
    assert stored[0]["message"] == "Please add a batch export action."
    assert stored[0]["status"] == "new"
    assert "Please add a batch export action." not in caplog.text


@pytest.mark.asyncio
async def test_feedback_rejects_empty_message(adapter, tmp_path):
    app = _make_app(adapter)
    with patch.object(adapter, "_web_feedback_path", return_value=tmp_path / "web_feedback.json"):
        async with TestClient(TestServer(app)) as client:
            response = await client.post(
                "/api/feedback",
                headers=_headers(adapter, "u1001"),
                json={"category": "issue", "message": ""},
            )
            assert response.status == 400


@pytest.mark.asyncio
async def test_only_admin_can_list_feedback(adapter, tmp_path, monkeypatch):
    feedback_path = tmp_path / "web_feedback.json"
    feedback_path.write_text("[]", encoding="utf-8")
    monkeypatch.setenv("HERMES_WEB_ADMINS", "admin")
    app = _make_app(adapter)
    with patch.object(adapter, "_web_feedback_path", return_value=feedback_path):
        async with TestClient(TestServer(app)) as client:
            denied = await client.get(
                "/api/feedback",
                headers=_headers(adapter, "u1001"),
            )
            assert denied.status == 401
            assert (await denied.json())["error"]["code"] == "not_authenticated"

            allowed = await client.get(
                "/api/feedback",
                headers=_headers(adapter, "admin"),
            )
            assert allowed.status == 200
            assert (await allowed.json())["data"] == []


@pytest.mark.asyncio
async def test_admin_can_page_and_filter_web_users(adapter, tmp_path, monkeypatch):
    users_path = tmp_path / "web_users.json"
    users_path.write_text(
        json.dumps([
            {"employee_id": "u1001", "name": "Alice", "department": "Ops", "role": "普通用户", "enabled": True},
            {"employee_id": "u1002", "name": "Bob", "department": "Lab", "role": "普通用户", "enabled": False},
            {"employee_id": "u1003", "name": "Carol", "department": "Ops", "role": "管理员", "enabled": True},
            {"employee_id": "admin", "name": "Test Admin", "department": "System", "role": "管理员", "enabled": True},
        ]),
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_WEB_ADMINS", "admin")
    app = _make_app(adapter)
    with patch.object(adapter, "_web_users_path", return_value=users_path):
        async with TestClient(TestServer(app)) as client:
            response = await client.get(
                "/api/users?page=2&page_size=1&status=active&department=ops",
                headers=_headers(adapter, "admin"),
            )
            assert response.status == 200
            payload = await response.json()
            assert payload["total"] == 2
            assert payload["page"] == 2
            assert payload["page_size"] == 1
            assert [item["employee_id"] for item in payload["data"]] == ["u1003"]


@pytest.mark.asyncio
async def test_admin_can_filter_and_page_user_workflow_skills(adapter, tmp_path, monkeypatch):
    users_path = tmp_path / "web_users.json"
    users_path.write_text(
        json.dumps([
            {"employee_id": "u1001", "name": "Alice Zhang", "enabled": True},
            {"employee_id": "u1002", "name": "Alice Li", "enabled": True},
            {"employee_id": "u2001", "name": "Bob", "enabled": True},
            {"employee_id": "admin", "name": "Test Admin", "enabled": True},
        ]),
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_WEB_ADMINS", "admin")
    workflows = [
        {
            "id": "workflow-1",
            "name": "Daily Levels",
            "skill_name": "business-workflow-1",
            "description": "Read daily levels.",
            "category_id": "reports",
            "category_name": "Reports",
            "owner_employee_id": "u1001",
            "updated_at": "2026-07-30T10:00:00+08:00",
            "step_count": 2,
        },
        {
            "id": "workflow-2",
            "name": "Weekly Levels",
            "skill_name": "business-workflow-2",
            "description": "Read weekly levels.",
            "category_id": "reports",
            "category_name": "Reports",
            "owner_employee_id": "u1002",
            "updated_at": "2026-07-29T10:00:00+08:00",
            "step_count": 1,
        },
        {
            "id": "workflow-3",
            "name": "Device Status",
            "skill_name": "business-workflow-3",
            "description": "Read device status.",
            "category_id": "devices",
            "category_name": "Devices",
            "owner_employee_id": "u2001",
            "updated_at": "2026-07-28T10:00:00+08:00",
            "step_count": 1,
        },
    ]
    app = _make_app(adapter)
    with (
        patch.object(adapter, "_web_users_path", return_value=users_path),
        patch.object(
            adapter,
            "_run_business_system_action",
            new=AsyncMock(return_value={"success": True, "workflows": workflows}),
        ),
    ):
        async with TestClient(TestServer(app)) as client:
            denied = await client.get(
                "/api/admin/business-workflows",
                headers=_headers(adapter, "u1001"),
            )
            response = await client.get(
                "/api/admin/business-workflows?name=alice&employee=u1&category=Reports&page=1&page_size=1",
                headers=_headers(adapter, "admin"),
            )
            payload = await response.json()

    assert denied.status == 401
    assert response.status == 200
    assert payload["total_all"] == 3
    assert payload["total"] == 2
    assert payload["page_count"] == 2
    assert payload["categories"] == [{"name": "Reports", "count": 2}]
    assert payload["data"][0] == {
        "id": "workflow-1",
        "name": "business-workflow-1",
        "display_name": "Daily Levels",
        "description": "Read daily levels.",
        "category": "Reports",
        "category_id": "reports",
        "source": "business_workflow",
        "owner_employee_id": "u1001",
        "owner_name": "Alice Zhang",
        "created_at": "",
        "updated_at": "2026-07-30T10:00:00+08:00",
        "step_count": 2,
    }


@pytest.mark.asyncio
async def test_disabling_and_deleting_users_purges_business_workflows(adapter, monkeypatch):
    monkeypatch.setenv("HERMES_WEB_ADMINS", "admin")
    purge = AsyncMock(return_value={"success": True})
    app = _make_app(adapter)
    with patch.object(adapter, "_purge_web_user_business_workflows", new=purge):
        async with TestClient(TestServer(app)) as client:
            disabled = await client.put(
                "/api/users/u1001",
                headers=_headers(adapter, "admin"),
                json={"name": "Test User", "role": "普通用户", "enabled": False},
            )
            deleted = await client.delete(
                "/api/users/u1001",
                headers=_headers(adapter, "admin"),
            )

    assert disabled.status == 200
    assert deleted.status == 200
    assert purge.await_args_list == [
        call("u1001"),
        call("u1001", drop_user=True),
    ]


def test_workflow_install_reference_cleanup_preserves_public_skills(adapter, tmp_path, monkeypatch):
    skills_path = tmp_path / "web_user_skills.json"
    skills_path.write_text(
        json.dumps({
            "u1001": ["github", "business-workflow-a", "business-workflow-stale"],
            "u1002": ["documents"],
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(adapter, "_web_user_skills_path", lambda: skills_path)

    removed = adapter._remove_user_business_workflow_skill_refs(
        "u1001",
        ["business-workflow-a"],
    )
    assert removed == 2
    assert json.loads(skills_path.read_text(encoding="utf-8")) == {
        "u1001": ["github"],
        "u1002": ["documents"],
    }

    removed = adapter._remove_user_business_workflow_skill_refs(
        "u1001",
        [],
        drop_user=True,
    )
    assert removed == 1
    assert json.loads(skills_path.read_text(encoding="utf-8")) == {
        "u1002": ["documents"],
    }


@pytest.mark.asyncio
async def test_admin_can_review_sanitized_user_conversations(adapter, tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_WEB_ADMINS", "admin")
    conversations_dir = tmp_path / "web_conversations"
    conversations_dir.mkdir()
    (conversations_dir / "u1001.json").write_text(
        json.dumps([
            {
                "title": "Daily report",
                "summary": "Operations review",
                "status": "done",
                "time": "07/16 10:20",
                "conversation": {
                    "sessionId": "web-session-1",
                    "modelLabel": "DeepSeek",
                    "expert": {"name": "Operations Expert", "role": "Operator"},
                    "history": [{"role": "user", "content": "private duplicate"}],
                    "attachments": [{"name": "private.pdf"}],
                    "turns": [
                        {
                            "user": "Summarize today's operation.",
                            "answer": "All indicators are stable.",
                            "llmOutput": "Raw model output.",
                            "llmOutputRecorded": True,
                            "status": "done",
                            "reasoningText": "internal reasoning",
                            "process": [{"kind": "cmd", "text": "secret command"}],
                            "backendStatus": {"tool_calls": [{"arguments": "secret"}]},
                        },
                        {
                            "user": "Legacy question",
                            "answer": "Legacy processed answer",
                            "status": "done",
                        },
                    ],
                },
            }
        ]),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        adapter,
        "_web_conv_path",
        lambda employee_id: conversations_dir / f"{employee_id}.json",
    )
    app = _make_app(adapter)
    recovered_history = [
        {"role": "user", "content": "Legacy question"},
        {
            "role": "assistant",
            "content": "Tool narration must not be used.",
            "tool_calls": [{"id": "call-1"}],
        },
        {"role": "tool", "content": "private tool output", "tool_call_id": "call-1"},
        {"role": "assistant", "content": "Recovered raw model output."},
    ]
    with patch.object(adapter, "_conversation_history_for_session", return_value=recovered_history):
        async with TestClient(TestServer(app)) as client:
            list_response = await client.get(
                "/api/admin/users/u1001/conversations",
                headers=_headers(adapter, "admin"),
            )
            assert list_response.status == 200
            assert list_response.headers["Cache-Control"] == "no-store"
            listed = (await list_response.json())["data"]
            assert listed == [{
                "session_id": "web-session-1",
                "title": "Daily report",
                "summary": "Operations review",
                "status": "done",
                "time": "07/16 10:20",
                "turn_count": 2,
                "model": "DeepSeek",
                "expert": "Operations Expert",
            }]
            assert "turns" not in listed[0]

            detail_response = await client.get(
                "/api/admin/users/u1001/conversations/web-session-1",
                headers=_headers(adapter, "admin"),
            )
            assert detail_response.status == 200
            assert detail_response.headers["Cache-Control"] == "no-store"
            detail = (await detail_response.json())["data"]
            assert detail["turns"] == [
                {
                    "index": 1,
                    "user": "Summarize today's operation.",
                    "llm_output": "Raw model output.",
                    "llm_output_recorded": True,
                    "status": "done",
                },
                {
                    "index": 2,
                    "user": "Legacy question",
                    "llm_output": "Recovered raw model output.",
                    "llm_output_recorded": True,
                    "status": "done",
                },
            ]
            serialized = json.dumps(detail)
            assert "All indicators are stable." not in serialized
            assert "Legacy processed answer" not in serialized
            assert "internal reasoning" not in serialized
            assert "secret command" not in serialized
            assert "private.pdf" not in serialized
            assert "private tool output" not in serialized


@pytest.mark.asyncio
async def test_non_admin_cannot_review_user_conversations(adapter, tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_WEB_ADMINS", "admin")
    monkeypatch.setattr(adapter, "_web_conv_path", lambda employee_id: tmp_path / f"{employee_id}.json")
    app = _make_app(adapter)
    async with TestClient(TestServer(app)) as client:
        response = await client.get(
            "/api/admin/users/u1001/conversations",
            headers=_headers(adapter, "u1001", session_kind="admin"),
        )
        assert response.status == 403
        assert (await response.json())["error"]["code"] == "not_admin"


@pytest.mark.asyncio
async def test_admin_can_page_and_filter_feedback(adapter, tmp_path, monkeypatch):
    feedback_path = tmp_path / "web_feedback.json"
    feedback_path.write_text(
        json.dumps([
            {"id": "fb-1", "user_id": "u1001", "category": "issue", "message": "First issue", "contact": "", "status": "new"},
            {"id": "fb-2", "user_id": "u1002", "category": "suggestion", "message": "Second idea", "contact": "", "status": "processing"},
            {"id": "fb-3", "user_id": "u1003", "category": "issue", "message": "Resolved issue", "contact": "", "status": "resolved"},
        ]),
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_WEB_ADMINS", "admin")
    app = _make_app(adapter)
    with patch.object(adapter, "_web_feedback_path", return_value=feedback_path):
        async with TestClient(TestServer(app)) as client:
            response = await client.get(
                "/api/feedback?page=1&page_size=1&status=pending&category=issue",
                headers=_headers(adapter, "admin"),
            )
            assert response.status == 200
            payload = await response.json()
            assert payload["total"] == 1
            assert payload["counts"] == {"all": 2, "issue": 1, "suggestion": 1, "other": 0}
            assert [item["id"] for item in payload["data"]] == ["fb-1"]


@pytest.mark.asyncio
async def test_admin_can_mark_feedback_resolved(adapter, tmp_path, monkeypatch):
    feedback_path = tmp_path / "web_feedback.json"
    feedback_path.write_text(
        json.dumps([
            {
                "id": "fb-1",
                "user_id": "u1001",
                "category": "suggestion",
                "message": "Add a process action.",
                "contact": "",
                "locale": "zh-CN",
                "created_at": "2026-06-29T06:47:00+00:00",
                "status": "new",
            },
        ]),
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_WEB_ADMINS", "admin")
    app = _make_app(adapter)
    with patch.object(adapter, "_web_feedback_path", return_value=feedback_path):
        async with TestClient(TestServer(app)) as client:
            response = await client.patch(
                "/api/feedback/fb-1",
                headers=_headers(adapter, "admin"),
                json={"status": "resolved"},
            )
            assert response.status == 200
            payload = await response.json()
            assert payload["data"]["status"] == "resolved"
            assert payload["data"]["handled_by"] == "admin"
            assert payload["data"]["handled_at"]

    stored = json.loads(feedback_path.read_text(encoding="utf-8"))
    assert stored[0]["status"] == "resolved"
    assert stored[0]["updated_by"] == "admin"


@pytest.mark.asyncio
async def test_skill_rollback_restores_version_content(adapter, tmp_path, monkeypatch):
    skills_dir = tmp_path / "skills"
    monkeypatch.setenv("HERMES_WEB_ADMINS", "admin")

    import tools.skills_tool as skills_tool

    monkeypatch.setattr(skills_tool, "SKILLS_DIR", skills_dir)
    app = _make_app(adapter)
    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            "/api/skills",
            headers=_headers(adapter, "admin"),
            json={
                "name": "daily-rollback-contract",
                "description": "生成日报 v1。",
                "category": "效率提升",
                "version": "1.0.0",
                "content": "# v1\n只输出第一版日报。",
                "database_bindings": ["plant_ops"],
                "database_scopes": [{
                    "profile_id": "plant_ops",
                    "tables": [{"database": "tl_plant_ops", "schema": "", "table": "daily_report"}],
                }],
            },
        )
        assert response.status == 200
        skill_id = (await response.json())["name"]

        response = await client.put(
            f"/api/skills/{skill_id}",
            headers=_headers(adapter, "admin"),
            json={
                "description": "生成日报 v2。",
                "category": "效率提升",
                "version": "1.1.0",
                "content": "# v2\n输出第二版日报。",
                "database_bindings": ["plant_ops", "lab_quality"],
                "database_scopes": [
                    {
                        "profile_id": "plant_ops",
                        "tables": [{"database": "tl_plant_ops", "schema": "", "table": "daily_report_v2"}],
                    },
                    {
                        "profile_id": "lab_quality",
                        "tables": [{"database": "tl_lab_quality", "schema": "", "table": "lab_result"}],
                    },
                ],
            },
        )
        assert response.status == 200

        response = await client.get(
            f"/api/skills/{skill_id}/versions",
            headers=_headers(adapter, "admin"),
        )
        assert response.status == 200
        versions = (await response.json())["data"]
        by_version = {item["version"]: item for item in versions}
        assert by_version["1.0.0"]["content"] == "# v1\n只输出第一版日报。"
        assert by_version["1.1.0"]["content"] == "# v2\n输出第二版日报。"
        assert by_version["1.0.0"]["database_bindings"] == ["plant_ops"]
        assert by_version["1.0.0"]["database_scopes"] == [{
            "profile_id": "plant_ops",
            "tables": [{"database": "tl_plant_ops", "schema": "", "table": "daily_report"}],
        }]
        assert by_version["1.1.0"]["database_bindings"] == ["plant_ops", "lab_quality"]
        assert by_version["1.1.0"]["database_scopes"] == [
            {
                "profile_id": "plant_ops",
                "tables": [{"database": "tl_plant_ops", "schema": "", "table": "daily_report_v2"}],
            },
            {
                "profile_id": "lab_quality",
                "tables": [{"database": "tl_lab_quality", "schema": "", "table": "lab_result"}],
            },
        ]

        response = await client.post(
            f"/api/skills/{skill_id}/rollback",
            headers=_headers(adapter, "admin"),
            json={"version": "1.0.0"},
        )
        assert response.status == 200

        response = await client.get("/api/skills", headers=_headers(adapter, "admin"))
        assert response.status == 200
        skills = (await response.json())["data"]
        skill = next(item for item in skills if item["name"] == skill_id)
        assert skill["display_name"] == "daily-rollback-contract"
        assert skill["version"] == "1.0.0"
        assert skill["description"] == "生成日报 v1。"
        assert skill["content"] == "# v1\n只输出第一版日报。"
        assert skill["database_bindings"] == ["plant_ops"]
        assert skill["database_scopes"] == [{
            "profile_id": "plant_ops",
            "tables": [{"database": "tl_plant_ops", "schema": "", "table": "daily_report"}],
        }]


@pytest.mark.asyncio
async def test_skill_display_name_is_mutable_unique_and_updates_history(adapter, tmp_path, monkeypatch):
    skills_dir = tmp_path / "skills"
    hermes_home = tmp_path / ".hermes"
    conversations_dir = hermes_home / "web_conversations"
    conversations_dir.mkdir(parents=True)
    publish_path = hermes_home / "web_publish_logs.json"
    monkeypatch.setenv("HERMES_WEB_ADMINS", "admin")
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    import tools.skills_tool as skills_tool

    monkeypatch.setattr(skills_tool, "SKILLS_DIR", skills_dir)
    app = _make_app(adapter)
    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            "/api/skills",
            headers=_headers(adapter, "admin"),
            json={
                "display_name": "  My   Skill  ",
                "description": "Test display names.",
                "category": "效率提升",
                "version": "1.0.0",
                "content": "# Test\nKeep the internal ID stable.",
            },
        )
        assert response.status == 200
        created = await response.json()
        skill_id = created["name"]
        assert skill_id.startswith("skill-")
        assert created["display_name"] == "My Skill"

        duplicate = await client.post(
            "/api/skills",
            headers=_headers(adapter, "admin"),
            json={
                "display_name": "my skill",
                "description": "Duplicate.",
                "content": "# Duplicate",
            },
        )
        assert duplicate.status == 409
        assert (await duplicate.json())["error"]["code"] == "display_name_exists"

        conversation_path = conversations_dir / "u1001.json"
        conversation_path.write_text(
            json.dumps([{
                "conversation": {
                    "skills": [skill_id],
                    "skillObjects": [{"name": skill_id, "description": "Test display names."}],
                },
            }]),
            encoding="utf-8",
        )
        publish_path.write_text(
            json.dumps([
                {"title": "技能已新建", "detail": f"{skill_id} v1.0.0", "time": "2026-08-06"},
                {
                    "title": "技能已发布新版本",
                    "detail": "My Skill v1.0.0",
                    "time": "2026-08-06",
                    "resource_type": "skill",
                    "resource_id": skill_id,
                    "display_name": "My Skill",
                },
            ], ensure_ascii=False),
            encoding="utf-8",
        )

        renamed = await client.put(
            f"/api/skills/{skill_id}",
            headers=_headers(adapter, "admin"),
            json={
                "display_name": "生产日报（华东）",
                "description": "Test display names.",
                "category": "效率提升",
                "version": "1.0.0",
                "content": "# Test\nKeep the internal ID stable.",
            },
        )
        assert renamed.status == 200

        listed = await client.get("/api/skills", headers=_headers(adapter, "admin"))
        skill = next(item for item in (await listed.json())["data"] if item["name"] == skill_id)
        assert skill["display_name"] == "生产日报(华东)"
        assert skill["version_count"] == 1

    stored_conversation = json.loads(conversation_path.read_text(encoding="utf-8"))
    assert stored_conversation[0]["conversation"]["skillObjects"][0]["displayName"] == "生产日报(华东)"
    logs = json.loads(publish_path.read_text(encoding="utf-8"))
    assert logs[0]["detail"] == "生产日报(华东) v1.0.0"
    assert logs[1]["detail"] == "生产日报(华东) v1.0.0"
    assert logs[1]["display_name"] == "生产日报(华东)"
