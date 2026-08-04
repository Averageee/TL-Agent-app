"""Tests for /v1/runs endpoints: start, status, events, and stop.

Covers:
- POST /v1/runs — start a run (202)
- GET /v1/runs/{run_id} — poll run status
- GET /v1/runs/{run_id}/events — SSE event stream
- POST /v1/runs/{run_id}/stop — interrupt a running agent
- Auth, error handling, and cleanup
"""

import asyncio
import json
import threading
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway.config import PlatformConfig
from gateway import business_artifacts
from gateway.platforms.api_server import (
    APIServerAdapter,
    cors_middleware,
    security_headers_middleware,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_adapter(api_key: str = "") -> APIServerAdapter:
    """Create an adapter with optional API key."""
    # Always pass the key explicitly so production API_SERVER_KEY does not
    # leak into tests that intentionally exercise the no-auth branch.
    extra = {"key": api_key}
    config = PlatformConfig(enabled=True, extra=extra)
    adapter = APIServerAdapter(config)
    # Session authentication is covered by the user-support suite. These
    # tests isolate the /v1/runs lifecycle behind an authenticated user.
    adapter._require_web_session = MagicMock(
        return_value=("test-user", {"employee_id": "test-user"}, None)
    )
    return adapter


def _create_runs_app(adapter: APIServerAdapter) -> web.Application:
    """Create an aiohttp app with /v1/runs routes registered."""
    mws = [mw for mw in (cors_middleware, security_headers_middleware) if mw is not None]
    app = web.Application(middlewares=mws)
    app["api_server_adapter"] = adapter
    app.router.add_post("/v1/runs", adapter._handle_runs)
    app.router.add_get("/v1/runs/{run_id}", adapter._handle_get_run)
    app.router.add_get("/v1/runs/{run_id}/events", adapter._handle_run_events)
    app.router.add_post("/v1/runs/{run_id}/approval", adapter._handle_run_approval)
    app.router.add_post("/v1/runs/{run_id}/approval/ack", adapter._handle_run_approval_ack)
    app.router.add_post("/v1/runs/{run_id}/stop", adapter._handle_stop_run)
    return app


def _make_slow_agent(**kwargs):
    """Create a mock agent that blocks in run_conversation until interrupted.

    Returns (mock_agent, agent_ready_event, interrupt_event) where
    agent_ready_event is set once run_conversation starts, and
    interrupt_event is set when interrupt() is called.
    """
    ready = threading.Event()
    interrupted = threading.Event()

    mock_agent = MagicMock()

    def _do_interrupt(message=None):
        interrupted.set()

    mock_agent.interrupt = MagicMock(side_effect=_do_interrupt)

    def _slow_run(user_message=None, conversation_history=None, task_id=None):
        ready.set()
        # Block until interrupt() is called
        interrupted.wait(timeout=10)
        return {"final_response": "interrupted"}

    mock_agent.run_conversation.side_effect = _slow_run
    mock_agent.session_prompt_tokens = 0
    mock_agent.session_completion_tokens = 0
    mock_agent.session_total_tokens = 0

    return mock_agent, ready, interrupted


@pytest.fixture
def adapter():
    return _make_adapter()


@pytest.fixture
def auth_adapter():
    return _make_adapter(api_key="sk-secret")


# ---------------------------------------------------------------------------
# POST /v1/runs — start a run
# ---------------------------------------------------------------------------


class TestStartRun:
    @pytest.mark.asyncio
    async def test_start_returns_202(self, adapter):
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            with patch.object(adapter, "_create_agent") as mock_create:
                mock_agent = MagicMock()
                mock_agent.run_conversation.return_value = {"final_response": "done"}
                mock_agent.session_prompt_tokens = 10
                mock_agent.session_completion_tokens = 5
                mock_agent.session_total_tokens = 15
                mock_create.return_value = mock_agent

                resp = await cli.post("/v1/runs", json={"input": "hello"})
                assert resp.status == 202
                data = await resp.json()
                assert data["status"] == "started"
                assert data["run_id"].startswith("run_")

                status_resp = await cli.get(f"/v1/runs/{data['run_id']}")
                assert status_resp.status == 200
                status = await status_resp.json()
                assert status["run_id"] == data["run_id"]
                assert status["status"] in {"queued", "running", "completed"}
                assert status["object"] == "hermes.run"

    @pytest.mark.asyncio
    async def test_start_invalid_json_returns_400(self, adapter):
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                "/v1/runs",
                data="not json",
                headers={"Content-Type": "application/json"},
            )
        assert resp.status == 400

    @pytest.mark.asyncio
    async def test_start_missing_input_returns_400(self, adapter):
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post("/v1/runs", json={"model": "test"})
            assert resp.status == 400
            data = await resp.json()
            assert "input" in data["error"]["message"]

    @pytest.mark.asyncio
    async def test_start_empty_input_returns_400(self, adapter):
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post("/v1/runs", json={"input": ""})
        assert resp.status == 400

    @pytest.mark.asyncio
    async def test_capture_workflow_requires_boolean(self, adapter):
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                "/v1/runs",
                json={"input": "query plants", "capture_workflow": "yes"},
            )
        assert resp.status == 400

    @pytest.mark.asyncio
    async def test_capture_workflow_adds_current_turn_constraint(self, adapter):
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            with patch.object(adapter, "_create_agent") as mock_create:
                mock_agent = MagicMock()
                mock_agent.run_conversation.return_value = {"final_response": "done"}
                mock_agent.session_prompt_tokens = 0
                mock_agent.session_completion_tokens = 0
                mock_agent.session_total_tokens = 0
                mock_create.return_value = mock_agent

                resp = await cli.post(
                    "/v1/runs",
                    json={"input": "查询四个水厂水位", "capture_workflow": True},
                )
                data = await resp.json()
                for _ in range(20):
                    status = await (await cli.get(f"/v1/runs/{data['run_id']}")).json()
                    if status["status"] == "completed":
                        break
                    await asyncio.sleep(0.05)

        sent = mock_agent.run_conversation.call_args.kwargs["user_message"]
        assert sent.startswith("查询四个水厂水位")
        assert "必须直接调用 business_system" in sent
        assert status["workflow_capture_requested"] is True
        assert status["business_workflow_candidate"]["eligible"] is False

    @pytest.mark.asyncio
    async def test_start_invalid_history_does_not_allocate_run(self, adapter):
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                "/v1/runs",
                json={"input": "hello", "conversation_history": {"role": "user"}},
            )
        assert resp.status == 400
        assert adapter._run_streams == {}
        assert adapter._run_statuses == {}

    @pytest.mark.asyncio
    async def test_start_requires_auth(self, auth_adapter):
        app = _create_runs_app(auth_adapter)
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post("/v1/runs", json={"input": "hello"})
        assert resp.status == 401

    @pytest.mark.asyncio
    async def test_start_with_valid_auth(self, auth_adapter):
        app = _create_runs_app(auth_adapter)
        async with TestClient(TestServer(app)) as cli:
            with patch.object(auth_adapter, "_create_agent") as mock_create:
                mock_agent = MagicMock()
                mock_agent.run_conversation.return_value = {"final_response": "ok"}
                mock_agent.session_prompt_tokens = 0
                mock_agent.session_completion_tokens = 0
                mock_agent.session_total_tokens = 0
                mock_create.return_value = mock_agent

                resp = await cli.post(
                    "/v1/runs",
                    json={"input": "hello"},
                    headers={"Authorization": "Bearer sk-secret"},
                )
                assert resp.status == 202


# ---------------------------------------------------------------------------
# GET /v1/runs/{run_id} — poll run status
# ---------------------------------------------------------------------------


class TestRunStatus:
    def test_final_llm_output_supports_text_parts_without_reasoning(self, adapter):
        output, recorded = adapter._final_llm_output({
            "messages": [{
                "role": "assistant",
                "content": [
                    {"type": "reasoning", "text": "private reasoning"},
                    {"type": "output_text", "text": "model text"},
                ],
            }],
        })

        assert output == "model text"
        assert recorded is True

    @pytest.mark.asyncio
    async def test_status_completed_run_includes_output_and_usage(self, adapter):
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            with patch.object(adapter, "_create_agent") as mock_create:
                mock_agent = MagicMock()
                mock_agent.run_conversation.return_value = {
                    "final_response": "done\n\nTL-Agent footer",
                    "messages": [
                        {"role": "user", "content": "hello"},
                        {"role": "assistant", "content": "model text"},
                    ],
                }
                mock_agent.session_prompt_tokens = 4
                mock_agent.session_completion_tokens = 2
                mock_agent.session_total_tokens = 6
                mock_create.return_value = mock_agent

                resp = await cli.post("/v1/runs", json={"input": "hello"})
                data = await resp.json()
                run_id = data["run_id"]

                for _ in range(20):
                    status_resp = await cli.get(f"/v1/runs/{run_id}")
                    assert status_resp.status == 200
                    status = await status_resp.json()
                    if status["status"] == "completed":
                        break
                    await asyncio.sleep(0.05)

                assert status["status"] == "completed"
                assert status["output"] == "done\n\nTL-Agent footer"
                assert status["llm_output"] == "model text"
                assert status["llm_output_recorded"] is True
                assert status["usage"]["total_tokens"] == 6
                assert status["last_event"] == "run.completed"
                assert status["model"]
                assert status["completed_at"] >= status["created_at"]
                assert mock_create.call_args.kwargs["disable_model_fallback"] is True

    @pytest.mark.asyncio
    async def test_failed_run_records_model_and_failure_time(self, adapter):
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            with patch.object(adapter, "_create_agent") as mock_create:
                mock_agent = MagicMock()
                mock_agent.run_conversation.return_value = {
                    "failed": True,
                    "error": "provider rejected request",
                    "failure_reason": "billing",
                }
                mock_agent.session_prompt_tokens = 0
                mock_agent.session_completion_tokens = 0
                mock_agent.session_total_tokens = 0
                mock_create.return_value = mock_agent

                response = await cli.post("/v1/runs", json={"input": "hello"})
                data = await response.json()
                for _ in range(20):
                    status = await (await cli.get(f"/v1/runs/{data['run_id']}")).json()
                    if status["status"] == "failed":
                        break
                    await asyncio.sleep(0.05)

        assert status["status"] == "failed"
        assert status["model"]
        assert status["failed_at"] >= status["created_at"]
        assert status["error"] == status["error_message"]
        assert status["error_code"] == "billing"
        assert status["retryable"] is False
        assert status["action"] == "switch_model_or_contact_admin"
        assert status["support_id"] == data["run_id"]
        assert "provider rejected request" not in status["error"]

    @pytest.mark.asyncio
    async def test_concurrency_limit_returns_structured_retryable_error(self, adapter):
        app = _create_runs_app(adapter)
        for index in range(adapter._MAX_CONCURRENT_RUNS):
            adapter._run_streams[f"run_busy_{index}"] = asyncio.Queue()

        async with TestClient(TestServer(app)) as cli:
            response = await cli.post("/v1/runs", json={"input": "hello"})
            body = await response.json()

        assert response.status == 429
        assert body["error"] == {
            "message": "模型服务繁忙，请稍后重试",
            "type": "run_error",
            "code": "rate_limit",
            "retryable": True,
            "action": "retry_later",
        }

    @pytest.mark.asyncio
    async def test_status_reflects_explicit_session_id(self, adapter):
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            with patch.object(adapter, "_create_agent") as mock_create:
                mock_agent = MagicMock()
                mock_agent.run_conversation.return_value = {"final_response": "done"}
                mock_agent.session_prompt_tokens = 0
                mock_agent.session_completion_tokens = 0
                mock_agent.session_total_tokens = 0
                mock_create.return_value = mock_agent

                resp = await cli.post(
                    "/v1/runs",
                    json={"input": "hello", "session_id": "space-session"},
                )
                data = await resp.json()
                run_id = data["run_id"]

                for _ in range(20):
                    status_resp = await cli.get(f"/v1/runs/{run_id}")
                    status = await status_resp.json()
                    if status["status"] == "completed":
                        break
                    await asyncio.sleep(0.05)

                mock_agent.run_conversation.assert_called_once()
                assert mock_agent.run_conversation.call_args.kwargs["task_id"] == "space-session"
                assert status["session_id"] == "space-session"

    @pytest.mark.asyncio
    async def test_status_not_found_returns_404(self, adapter):
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.get("/v1/runs/run_nonexistent")
        assert resp.status == 404

    @pytest.mark.asyncio
    async def test_terminal_status_survives_memory_cleanup_for_owner(
        self, adapter, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
        run_id = f"run_{'a' * 32}"
        adapter._set_run_status(
            run_id,
            "queued",
            owner="test-user",
            session_id="web-recovery",
        )
        adapter._set_run_status(
            run_id,
            "completed",
            output="durable answer",
            completed_at=1234.0,
            artifacts=[],
        )
        adapter._run_statuses.clear()

        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            response = await cli.get(f"/v1/runs/{run_id}")
            body = await response.json()

        assert response.status == 200
        assert body["status"] == "completed"
        assert body["output"] == "durable answer"
        assert body["session_id"] == "web-recovery"

    @pytest.mark.asyncio
    async def test_terminal_status_is_not_visible_to_another_owner(
        self, adapter, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
        run_id = f"run_{'b' * 32}"
        adapter._set_run_status(run_id, "queued", owner="test-user")
        adapter._set_run_status(run_id, "completed", output="private")
        adapter._run_statuses.clear()
        adapter._require_web_session = MagicMock(
            return_value=("other-user", {"employee_id": "other-user"}, None)
        )

        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            response = await cli.get(f"/v1/runs/{run_id}")

        assert response.status == 404

    @pytest.mark.asyncio
    async def test_status_requires_auth(self, auth_adapter):
        app = _create_runs_app(auth_adapter)
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.get("/v1/runs/run_any")
        assert resp.status == 401


# ---------------------------------------------------------------------------
# GET /v1/runs/{run_id}/events — SSE event stream
# ---------------------------------------------------------------------------


class TestRunEvents:
    @pytest.mark.asyncio
    async def test_events_stream_returns_completed(self, adapter):
        """Events stream should receive run.completed when agent finishes."""
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            with patch.object(adapter, "_create_agent") as mock_create:
                mock_agent = MagicMock()
                mock_agent.run_conversation.return_value = {
                    "final_response": "Hello!",
                    "messages": [
                        {"role": "assistant", "content": "I will inspect it", "tool_calls": [{"id": "call_1"}]},
                        {"role": "tool", "content": "result", "tool_call_id": "call_1"},
                        {"role": "assistant", "content": "Raw final answer"},
                    ],
                }
                mock_agent.session_prompt_tokens = 10
                mock_agent.session_completion_tokens = 5
                mock_agent.session_total_tokens = 15
                mock_create.return_value = mock_agent

                # Start run
                resp = await cli.post("/v1/runs", json={"input": "hello"})
                assert resp.status == 202
                data = await resp.json()
                run_id = data["run_id"]

                # Subscribe to events
                events_resp = await cli.get(f"/v1/runs/{run_id}/events")
                assert events_resp.status == 200
                body = await events_resp.text()

                # Should contain run.completed
                assert "run.completed" in body
                assert "Hello!" in body
                assert '"llm_output": "Raw final answer"' in body
                assert '"llm_output_recorded": true' in body
                assert '"completed_at":' in body
        assert '"model":' in body

    @pytest.mark.asyncio
    async def test_web_approval_waits_without_delivery_ack(self, adapter):
        run_id = f"run_{'c' * 32}"
        queue = asyncio.Queue()
        adapter._run_statuses[run_id] = {
            "run_id": run_id,
            "status": "running",
            "owner": "test-user",
        }

        result = adapter._publish_run_approval(
            run_id,
            asyncio.get_running_loop(),
            queue,
            {"approval_id": "approval-away", "tool": "execute_code"},
        )

        assert result == {"delivered": True, "require_ack": False}
        assert adapter._run_statuses[run_id]["status"] == "waiting_for_approval"
        assert (await queue.get())["approval_id"] == "approval-away"

    @pytest.mark.asyncio
    async def test_artifact_created_is_emitted_before_completed_and_persisted_in_status(
        self, adapter, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
        source = tmp_path / "report.txt"
        source.write_text("artifact preview", encoding="utf-8")
        artifact = business_artifacts.register_file("test-user", source)
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            with patch.object(adapter, "_create_agent") as mock_create:
                mock_agent = MagicMock()

                def run_conversation(**_kwargs):
                    callback = mock_create.call_args.kwargs["tool_progress_callback"]
                    callback(
                        "tool.completed",
                        "file_tool",
                        result=json.dumps({"artifact": artifact}),
                        duration=0.1,
                    )
                    return {"final_response": "文件已生成"}

                mock_agent.run_conversation.side_effect = run_conversation
                mock_agent.session_prompt_tokens = 0
                mock_agent.session_completion_tokens = 0
                mock_agent.session_total_tokens = 0
                mock_create.return_value = mock_agent

                response = await cli.post("/v1/runs", json={"input": "生成报告"})
                run_id = (await response.json())["run_id"]
                events_response = await cli.get(f"/v1/runs/{run_id}/events")
                body = await events_response.text()
                status = await (await cli.get(f"/v1/runs/{run_id}")).json()

                assert body.index("artifact.created") < body.index("run.completed")
                assert artifact["id"] in body
                assert status["artifacts"][0]["id"] == artifact["id"]



    @pytest.mark.asyncio
    async def test_approval_response_without_pending_returns_409(self, adapter):
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            with patch.object(adapter, "_create_agent") as mock_create:
                mock_agent = MagicMock()
                mock_agent.run_conversation.return_value = {"final_response": "done"}
                mock_agent.session_prompt_tokens = 0
                mock_agent.session_completion_tokens = 0
                mock_agent.session_total_tokens = 0
                mock_create.return_value = mock_agent

                resp = await cli.post("/v1/runs", json={"input": "hello"})
                data = await resp.json()
                run_id = data["run_id"]

                approval_resp = await cli.post(
                    f"/v1/runs/{run_id}/approval",
                    json={"approval_id": "approval-missing", "choice": "once"},
                )
                assert approval_resp.status == 409
                approval_data = await approval_resp.json()
                assert approval_data["error"]["code"] in {
                    "approval_not_active",
                    "approval_not_pending",
                }

    @pytest.mark.asyncio
    async def test_approval_response_requires_approval_id(self, adapter):
        app = _create_runs_app(adapter)
        run_id = "run_missing_approval_id"
        adapter._run_statuses[run_id] = {
            "run_id": run_id,
            "status": "waiting_for_approval",
            "owner": "test-user",
        }
        adapter._run_approval_sessions[run_id] = "session-123"

        async with TestClient(TestServer(app)) as cli:
            approval_resp = await cli.post(
                f"/v1/runs/{run_id}/approval",
                json={"choice": "once"},
            )
            body = await approval_resp.json()

        assert approval_resp.status == 400
        assert body["error"]["code"] == "invalid_approval_id"

    @pytest.mark.asyncio
    async def test_concurrent_approvals_resolve_exact_ids_and_preserve_queue(self, adapter):
        from tools.approval import _ApprovalEntry, _gateway_queues

        app = _create_runs_app(adapter)
        run_id = "run_concurrent_approvals"
        session_key = "approval-run-concurrent"
        first_event = {
            "approval_id": "approval-first",
            "tool": "read_file",
            "choices": ["once", "session", "deny"],
        }
        second_event = {
            "approval_id": "approval-second",
            "tool": "read_file",
            "choices": ["once", "session", "deny"],
        }
        first = _ApprovalEntry(dict(first_event))
        second = _ApprovalEntry(dict(second_event))
        _gateway_queues[session_key] = [first, second]
        adapter._run_approval_sessions[run_id] = session_key
        adapter._run_streams[run_id] = asyncio.Queue()
        adapter._run_statuses[run_id] = {
            "run_id": run_id,
            "status": "waiting_for_approval",
            "owner": "test-user",
            "pending_approval": first_event,
            "pending_approvals": [first_event, second_event],
        }
        try:
            async with TestClient(TestServer(app)) as cli:
                second_response = await cli.post(
                    f"/v1/runs/{run_id}/approval",
                    json={"approval_id": "approval-second", "choice": "deny"},
                )
                second_body = await second_response.json()

                assert second_response.status == 200
                assert second_body["approval_id"] == "approval-second"
                assert not first.event.is_set()
                assert second.event.is_set()
                assert adapter._run_statuses[run_id]["pending_approval"]["approval_id"] == "approval-first"
                responded = adapter._run_streams[run_id].get_nowait()
                assert responded["approval_id"] == "approval-second"

                first_response = await cli.post(
                    f"/v1/runs/{run_id}/approval",
                    json={"approval_id": "approval-first", "choice": "once"},
                )
                first_body = await first_response.json()

            assert first_response.status == 200
            assert first_body["approval_id"] == "approval-first"
            assert first.event.is_set()
            assert adapter._run_statuses[run_id]["status"] == "running"
            assert adapter._run_statuses[run_id]["pending_approval"] is None
            assert adapter._run_statuses[run_id]["pending_approvals"] == []
        finally:
            _gateway_queues.pop(session_key, None)

    @pytest.mark.asyncio
    async def test_approval_ack_resolves_matching_pending_delivery(self, adapter):
        from tools.approval import _ApprovalEntry, _gateway_queues

        app = _create_runs_app(adapter)
        run_id = "run_ack"
        session_key = "approval-run-ack"
        approval_id = "approval-123"
        adapter._run_statuses[run_id] = {
            "run_id": run_id,
            "status": "waiting_for_approval",
            "owner": "test-user",
        }
        adapter._run_approval_sessions[run_id] = session_key
        entry = _ApprovalEntry({"approval_id": approval_id})
        _gateway_queues[session_key] = [entry]
        try:
            async with TestClient(TestServer(app)) as cli:
                response = await cli.post(
                    f"/v1/runs/{run_id}/approval/ack",
                    json={"approval_id": approval_id},
                )
                body = await response.json()
        finally:
            _gateway_queues.pop(session_key, None)

        assert response.status == 200
        assert body["acknowledged"] is True
        assert entry.ack_event.is_set()

    @pytest.mark.asyncio
    async def test_approval_ack_without_matching_pending_returns_409(self, adapter):
        app = _create_runs_app(adapter)
        run_id = "run_ack_missing"
        adapter._run_statuses[run_id] = {
            "run_id": run_id,
            "status": "waiting_for_approval",
            "owner": "test-user",
        }
        adapter._run_approval_sessions[run_id] = "approval-run-missing"

        async with TestClient(TestServer(app)) as cli:
            response = await cli.post(
                f"/v1/runs/{run_id}/approval/ack",
                json={"approval_id": "missing"},
            )
            body = await response.json()

        assert response.status == 409
        assert body["error"]["code"] == "approval_not_pending"

    @pytest.mark.asyncio
    async def test_events_not_found_returns_404(self, adapter):
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.get("/v1/runs/run_nonexistent/events")
        assert resp.status == 404

    @pytest.mark.asyncio
    async def test_events_requires_auth(self, auth_adapter):
        app = _create_runs_app(auth_adapter)
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.get("/v1/runs/run_any/events")
        assert resp.status == 401


# ---------------------------------------------------------------------------
# POST /v1/runs/{run_id}/stop — interrupt a running agent
# ---------------------------------------------------------------------------


class TestStopRun:
    @pytest.mark.asyncio
    async def test_stop_running_agent(self, adapter):
        """Stop should interrupt the agent and cancel the task."""
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            with patch.object(adapter, "_create_agent") as mock_create:
                mock_agent, agent_ready, _ = _make_slow_agent()
                mock_create.return_value = mock_agent

                # Start run
                resp = await cli.post("/v1/runs", json={"input": "hello"})
                assert resp.status == 202
                data = await resp.json()
                run_id = data["run_id"]

                # Wait for agent to start running in the thread
                agent_ready.wait(timeout=3.0)
                await asyncio.sleep(0.1)

                # Verify agent ref is stored
                assert run_id in adapter._active_run_agents

                # Stop the run
                stop_resp = await cli.post(f"/v1/runs/{run_id}/stop")
                assert stop_resp.status == 200
                stop_data = await stop_resp.json()
                assert stop_data["run_id"] == run_id
                assert stop_data["status"] == "stopping"

                # Agent interrupt should have been called
                mock_agent.interrupt.assert_called_once_with("Stop requested via API")

                status_resp = await cli.get(f"/v1/runs/{run_id}")
                assert status_resp.status == 200
                status_data = await status_resp.json()
                assert status_data["status"] in {"stopping", "cancelled"}

                # Refs should be cleaned up
                await asyncio.sleep(0.5)
                assert run_id not in adapter._active_run_agents
                assert run_id not in adapter._active_run_tasks

    @pytest.mark.asyncio
    async def test_stop_nonexistent_run_returns_404(self, adapter):
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post("/v1/runs/run_nonexistent/stop")
        assert resp.status == 404

    @pytest.mark.asyncio
    async def test_stop_requires_auth(self, auth_adapter):
        app = _create_runs_app(auth_adapter)
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post("/v1/runs/run_any/stop")
        assert resp.status == 401

    @pytest.mark.asyncio
    async def test_stop_already_completed_run_returns_404(self, adapter):
        """Stopping a run that already finished should return 404 (refs cleaned up)."""
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            with patch.object(adapter, "_create_agent") as mock_create:
                mock_agent = MagicMock()
                mock_agent.run_conversation.return_value = {"final_response": "done"}
                mock_agent.session_prompt_tokens = 0
                mock_agent.session_completion_tokens = 0
                mock_agent.session_total_tokens = 0
                mock_create.return_value = mock_agent

                # Start and wait for completion
                resp = await cli.post("/v1/runs", json={"input": "hello"})
                assert resp.status == 202
                data = await resp.json()
                run_id = data["run_id"]

                await asyncio.sleep(0.3)

                # Run should be done, refs cleaned up
                assert run_id not in adapter._active_run_agents

                # Stop should return 404
                stop_resp = await cli.post(f"/v1/runs/{run_id}/stop")
                assert stop_resp.status == 404

    @pytest.mark.asyncio
    async def test_stop_interrupt_exception_does_not_crash(self, adapter):
        """If agent.interrupt() raises, stop should still succeed."""
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            with patch.object(adapter, "_create_agent") as mock_create:
                mock_agent, agent_ready, interrupted = _make_slow_agent()

                # Override the interrupt side_effect to raise. Still trip
                # ``interrupted`` so the slow_run thread unblocks at teardown
                # — without this the agent thread blocks the full 10s
                # timeout and the test teardown waits the same amount.
                def _raising_interrupt(message=None):
                    interrupted.set()
                    raise RuntimeError("interrupt failed")

                mock_agent.interrupt = MagicMock(side_effect=_raising_interrupt)
                mock_create.return_value = mock_agent

                resp = await cli.post("/v1/runs", json={"input": "hello"})
                assert resp.status == 202
                data = await resp.json()
                run_id = data["run_id"]

                agent_ready.wait(timeout=3.0)
                await asyncio.sleep(0.1)

                stop_resp = await cli.post(f"/v1/runs/{run_id}/stop")
                assert stop_resp.status == 200
                stop_data = await stop_resp.json()
                assert stop_data["status"] == "stopping"

    @pytest.mark.asyncio
    async def test_stop_sends_sentinel_to_events_stream(self, adapter):
        """After stop, the events stream should close."""
        app = _create_runs_app(adapter)
        async with TestClient(TestServer(app)) as cli:
            with patch.object(adapter, "_create_agent") as mock_create:
                mock_agent, agent_ready, _ = _make_slow_agent()
                mock_create.return_value = mock_agent

                # Start run
                resp = await cli.post("/v1/runs", json={"input": "hello"})
                assert resp.status == 202
                data = await resp.json()
                run_id = data["run_id"]

                agent_ready.wait(timeout=3.0)
                await asyncio.sleep(0.1)

                # Subscribe to events in background
                events_task = asyncio.ensure_future(
                    cli.get(f"/v1/runs/{run_id}/events")
                )

                await asyncio.sleep(0.1)

                # Stop the run
                stop_resp = await cli.post(f"/v1/runs/{run_id}/stop")
                assert stop_resp.status == 200

                # Events stream should close
                events_resp = await asyncio.wait_for(events_task, timeout=5.0)
                assert events_resp.status == 200
                body = await events_resp.text()
                # Stream should have received run.failed and closed
                assert "run.failed" in body or "stream closed" in body
