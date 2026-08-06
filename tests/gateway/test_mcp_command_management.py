import json
from pathlib import Path

import pytest


def test_prepare_batch_isolates_invalid_entries_and_pins_npm_version():
    from gateway.mcp_command_management import prepare_batch, public_preview

    items, errors = prepare_batch(
        {
            "mcpServers": {
                "rail": {"command": "npx", "args": ["-y", "12306-mcp"], "env": {"TOKEN": "secret"}},
                "bad name": {"command": "node"},
            }
        },
        npm_version_resolver=lambda _package: "0.3.10",
    )

    assert [item["name"] for item in items] == ["rail"]
    assert items[0]["package_spec"] == "12306-mcp@0.3.10"
    assert errors[0]["code"] == "invalid_name"
    preview = public_preview(items[0])
    assert preview["env_keys"] == ["TOKEN"]
    assert "secret" not in json.dumps(preview)


def test_runtime_config_never_contains_imported_environment_values(tmp_path, monkeypatch):
    from gateway import mcp_command_management as management

    command = tmp_path / "server-command"
    command.write_text("", encoding="utf-8")
    store = management.CommandMcpStore(tmp_path / "store", tmp_path / "runtime")
    item = management.prepare_entries({
        "mcpServers": {
            "local": {"command": str(command), "env": {"API_TOKEN": "top-secret"}},
        }
    })[0]
    staged = store.stage(item, [])
    try:
        config = staged.runtime_config()
        encoded = json.dumps(config)
        assert "top-secret" not in encoded
        assert config["env_keys"] == ["API_TOKEN"]
        assert config["web_managed_command"] is True
        assert staged.env_path.read_text(encoding="utf-8").find("top-secret") >= 0
        assert staged.env_path.stat().st_mode & 0o777 == 0o600
    finally:
        store.discard(staged)


def test_validate_grants_blocks_sensitive_and_source_write_paths(tmp_path, monkeypatch):
    from gateway import mcp_command_management as management

    app_root = tmp_path / "app"
    web_root = tmp_path / "web"
    hermes_home = app_root / ".hermes"
    monkeypatch.setenv("HERMES_APP_ROOT", str(app_root))
    monkeypatch.setenv("HERMES_WEB_ROOT", str(web_root))
    monkeypatch.setattr(management, "_hermes_home", lambda: hermes_home)

    with pytest.raises(management.CommandMcpError) as denied_home:
        management.validate_grants([{"path": str(hermes_home / "config.yaml"), "mode": "ro"}])
    assert denied_home.value.code == "forbidden_file_grant"

    with pytest.raises(management.CommandMcpError) as denied_write:
        management.validate_grants([{"path": str(app_root / "gateway"), "mode": "rw"}])
    assert denied_write.value.code == "forbidden_file_grant"

    assert management.validate_grants([{"path": str(web_root / "src"), "mode": "ro"}]) == [
        {"path": str((web_root / "src").resolve()), "mode": "ro"},
    ]


def test_record_permission_denial_only_for_managed_command(monkeypatch, tmp_path):
    from gateway import mcp_command_management as management

    recorded = []
    monkeypatch.setattr(management, "validate_grants", lambda value: value)
    monkeypatch.setattr(management.CommandMcpStore, "record_pending", lambda _self, name, path: recorded.append((name, path)))
    monkeypatch.setattr("hermes_cli.config.load_config", lambda: {
        "mcp_servers": {"managed": {"web_managed_command": True}, "ops": {"command": "x"}},
    })

    assert management.record_permission_denial("ops", "EACCES: /srv/data/file") is None
    assert management.record_permission_denial("managed", "Permission denied: /srv/data/file") == "/srv/data/file"
    assert recorded == [("managed", "/srv/data/file")]


def test_redact_managed_secrets_removes_every_imported_env_value(tmp_path):
    from gateway import mcp_command_management as management

    store = management.CommandMcpStore(tmp_path / "store", tmp_path / "runtime")
    env_path = store.server_root("managed") / "env.json"
    env_path.parent.mkdir(parents=True)
    env_path.write_text(json.dumps({"TOKEN": "exact-secret", "EMPTY": ""}), encoding="utf-8")
    original_store = management.CommandMcpStore
    management.CommandMcpStore = lambda: store
    try:
        assert management.redact_managed_secrets(
            "managed", '{"result":"token=exact-secret"}',
        ) == '{"result":"token=[REDACTED]"}'
    finally:
        management.CommandMcpStore = original_store
