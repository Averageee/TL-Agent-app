import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


def _adapter_with_body(body):
    from gateway.platforms.api_server import APIServerAdapter

    adapter = object.__new__(APIServerAdapter)
    adapter._check_auth = lambda _request: None
    adapter._require_admin = lambda _request: ("admin", None)

    async def _read_json_body(_request):
        return body, None

    adapter._read_json_body = _read_json_body
    return adapter


def _admin_adapter():
    from gateway.platforms.api_server import APIServerAdapter

    adapter = object.__new__(APIServerAdapter)
    adapter._check_auth = lambda _request: None
    adapter._require_admin = lambda _request: ("admin", None)
    return adapter


@pytest.mark.asyncio
async def test_list_mcp_servers_marks_database_profiles_as_system_managed():
    adapter = _admin_adapter()
    config = {
        "mcp_servers": {
            "db-profile-oracle": {
                "command": "/usr/sbin/runuser",
                "args": [
                    "-u", "hermes_dbmcp", "--", "/opt/db-mcp-server/server",
                    "-c", "/etc/hermes-mcp/profiles/oracle.json",
                ],
                "tools": {"include": ["query", "schema"]},
            },
            "reports": {"url": "https://mcp.example.com/service"},
        }
    }

    with patch("hermes_cli.config.load_config", return_value=config):
        response = await adapter._handle_list_mcp_servers(object())

    data = {item["name"]: item for item in json.loads(response.text)["data"]}
    assert data["db-profile-oracle"] == {
        "name": "db-profile-oracle",
        "url": "",
        "transport": "stdio",
        "enabled": True,
        "managed_by": "database_profile",
        "deletable": False,
        "status": "已加载",
        "tools": ["query", "schema"],
        "toolCount": 2,
        "profile_id": "oracle",
        "implementation": "database-mcp",
        "supported_database_types": [
            "mysql", "postgresql", "timescaledb", "oracle", "sqlite",
        ],
    }
    assert data["reports"]["managed_by"] == "web_url"
    assert data["reports"]["deletable"] is True


@pytest.mark.asyncio
async def test_delete_database_mcp_is_rejected_without_changing_config():
    adapter = _admin_adapter()
    target = {
        "command": "/usr/sbin/runuser",
        "args": ["--", "/opt/db-mcp-server/server"],
    }
    request = SimpleNamespace(match_info={"name": "db-profile-oracle"})

    with patch("hermes_cli.config.read_raw_config", return_value={
        "mcp_servers": {"db-profile-oracle": target},
    }), patch("hermes_cli.config.save_config") as save_config, \
         patch("tools.mcp_tool.disconnect_mcp_server") as disconnect:
        response = await adapter._handle_delete_mcp_server(request)

    payload = json.loads(response.text)
    assert response.status == 409
    assert payload["error"]["code"] == "managed_mcp_server"
    save_config.assert_not_called()
    disconnect.assert_not_called()


@pytest.mark.asyncio
async def test_delete_url_mcp_disconnects_only_target():
    adapter = _admin_adapter()
    request = SimpleNamespace(match_info={"name": "reports"})
    saved = MagicMock()

    with patch("hermes_cli.config.read_raw_config", return_value={
        "mcp_servers": {
            "reports": {"url": "https://mcp.example.com/service"},
            "existing": {"url": "https://existing.example/mcp"},
        },
    }), patch("hermes_cli.config.save_config", saved), \
         patch("tools.mcp_tool.disconnect_mcp_server") as disconnect:
        response = await adapter._handle_delete_mcp_server(request)

    assert response.status == 200
    assert saved.call_args.args[0]["mcp_servers"] == {
        "existing": {"url": "https://existing.example/mcp"},
    }
    disconnect.assert_called_once_with("reports")


@pytest.mark.asyncio
async def test_delete_mcp_with_bindings_is_rejected_and_lists_references():
    adapter = _admin_adapter()
    adapter._mcp_binding_references = lambda _name: [{"type": "expert", "name": "铁路专家"}]
    request = SimpleNamespace(match_info={"name": "reports"})

    with patch("hermes_cli.config.read_raw_config", return_value={
        "mcp_servers": {"reports": {"url": "https://mcp.example.com/service"}},
    }), patch("hermes_cli.config.save_config") as save_config, \
         patch("tools.mcp_tool.disconnect_mcp_server") as disconnect:
        response = await adapter._handle_delete_mcp_server(request)

    payload = json.loads(response.text)
    assert response.status == 409
    assert payload["error"]["code"] == "mcp_in_use"
    assert payload["error"]["message"] == "该 MCP 仍被角色或技能引用，请先解绑"
    assert payload["error"]["references"] == [{"type": "expert", "name": "铁路专家"}]
    save_config.assert_not_called()
    disconnect.assert_not_called()


@pytest.mark.asyncio
async def test_add_url_mcp_connection_failure_does_not_save_config():
    adapter = _adapter_with_body({
        "name": "hiking",
        "url": "https://www.alltrails.com/mcp",
    })

    with patch("hermes_cli.config.read_raw_config", return_value={"mcp_servers": {}}), \
         patch("hermes_cli.config.save_config") as save_config, \
         patch("tools.mcp_tool.connect_mcp_server", side_effect=RuntimeError("connect timeout")):
        response = await adapter._handle_add_mcp_server(object())

    payload = json.loads(response.text)
    assert response.status == 502
    assert payload["error"]["code"] == "mcp_connect_failed"
    assert "配置未保存" in payload["error"]["message"]
    save_config.assert_not_called()


@pytest.mark.asyncio
async def test_add_url_mcp_saves_only_after_target_connects():
    adapter = _adapter_with_body({
        "name": "reports",
        "url": "https://mcp.example.com/service",
    })
    saved = MagicMock()

    with patch("hermes_cli.config.read_raw_config", side_effect=[
        {"mcp_servers": {"existing": {"url": "https://existing.example/mcp"}}},
        {"mcp_servers": {"existing": {"url": "https://existing.example/mcp"}}},
    ]), patch("hermes_cli.config.save_config", saved), \
         patch("tools.mcp_tool.connect_mcp_server", return_value=["one", "two"]):
        response = await adapter._handle_add_mcp_server(object())

    payload = json.loads(response.text)
    assert response.status == 200
    assert payload == {
        "object": "saved",
        "name": "reports",
        "connected": True,
        "tools_total": 2,
    }
    persisted = saved.call_args.args[0]["mcp_servers"]
    assert persisted["existing"]["url"] == "https://existing.example/mcp"
    assert persisted["reports"] == {
        "url": "https://mcp.example.com/service",
        "enabled": True,
        "connect_timeout": 10,
    }


@pytest.mark.asyncio
async def test_add_url_mcp_disconnects_target_when_config_save_fails():
    adapter = _adapter_with_body({
        "name": "reports",
        "url": "https://mcp.example.com/service",
    })

    with patch("hermes_cli.config.read_raw_config", side_effect=[
        {"mcp_servers": {}},
        {"mcp_servers": {}},
    ]), patch("hermes_cli.config.save_config", side_effect=OSError("disk full")), \
         patch("tools.mcp_tool.connect_mcp_server", return_value=["one"]), \
         patch("tools.mcp_tool.disconnect_mcp_server") as disconnect:
        response = await adapter._handle_add_mcp_server(object())

    assert response.status == 500
    disconnect.assert_called_once_with("reports")


@pytest.mark.asyncio
async def test_connect_server_cleans_up_lifecycle_task_on_cancellation(monkeypatch):
    from tools import mcp_tool

    state = {"shutdown": False}

    class _CancelledServer:
        def __init__(self, _name):
            pass

        async def start(self, _config):
            raise asyncio.CancelledError

        async def shutdown(self):
            state["shutdown"] = True

    monkeypatch.setattr(mcp_tool, "MCPServerTask", _CancelledServer)

    with pytest.raises(asyncio.CancelledError):
        await mcp_tool._connect_server("slow", {"url": "https://slow.example/mcp"})
    assert state["shutdown"] is True


def test_target_connection_normalizes_cancelled_error_to_timeout(monkeypatch):
    from tools import mcp_tool

    name = "slow-target"
    monkeypatch.setattr(mcp_tool, "_MCP_AVAILABLE", True)

    def _failed_registration(_servers):
        mcp_tool._server_connect_errors[name] = "CancelledError"
        return []

    monkeypatch.setattr(mcp_tool, "register_mcp_servers", _failed_registration)
    mcp_tool._servers.pop(name, None)
    mcp_tool._server_connecting.discard(name)
    try:
        with pytest.raises(RuntimeError, match="timed out after 10 seconds"):
            mcp_tool.connect_mcp_server(
                name,
                {"url": "https://slow.example/mcp"},
                connect_timeout=10,
            )
    finally:
        mcp_tool._server_connect_errors.pop(name, None)
