import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest


def _admin_adapter():
    from gateway.platforms.api_server import APIServerAdapter

    adapter = object.__new__(APIServerAdapter)
    adapter._check_auth = lambda _request: None
    return adapter


@pytest.mark.asyncio
async def test_list_plugins_only_returns_hermes_home_plugins():
    adapter = _admin_adapter()
    plugins = [
        {"key": "disk-cleanup", "source": "bundled", "enabled": True, "error": None},
        {"key": "project-plugin", "source": "project", "enabled": True, "error": None},
        {"key": "pip-plugin", "source": "entrypoint", "enabled": True, "error": None},
        {"key": "kb-search", "source": "user", "enabled": True, "error": None},
        {
            "key": "disabled-user-plugin",
            "source": "user",
            "enabled": False,
            "error": "not enabled in config",
        },
        {
            "key": "broken-user-plugin",
            "source": "user",
            "enabled": False,
            "error": "register() failed",
        },
    ]
    manager = SimpleNamespace(list_plugins=lambda: plugins)

    with patch("hermes_cli.plugins.discover_plugins") as discover, patch(
        "hermes_cli.plugins.get_plugin_manager", return_value=manager
    ):
        response = await adapter._handle_list_plugins(object())

    payload = json.loads(response.text)
    assert [item["key"] for item in payload["data"]] == [
        "kb-search",
        "disabled-user-plugin",
        "broken-user-plugin",
    ]
    discover.assert_called_once_with()
