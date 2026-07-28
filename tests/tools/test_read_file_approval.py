from types import SimpleNamespace

import pytest

from gateway.session_context import clear_session_vars, set_session_vars
from tools import approval as approval_module


@pytest.fixture
def api_read_context(monkeypatch, tmp_path):
    session_key = "read-file-approval-test"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    tokens = set_session_vars(platform="api_server", session_key=session_key)
    token = approval_module.set_current_session_key(session_key)
    monkeypatch.setattr(approval_module, "_YOLO_MODE_FROZEN", False)
    monkeypatch.setattr(approval_module, "_get_approval_mode", lambda: "manual")
    monkeypatch.setattr(
        "tools.user_isolation.resolve_runtime_user",
        lambda: SimpleNamespace(workspace=workspace),
    )
    approval_module.clear_session(session_key)
    try:
        yield session_key, workspace
    finally:
        approval_module.unregister_gateway_notify(session_key)
        approval_module.clear_session(session_key)
        approval_module.reset_current_session_key(token)
        clear_session_vars(tokens)


def test_workspace_file_does_not_request_approval(api_read_context, monkeypatch):
    _session_key, workspace = api_read_context
    target = workspace / "report.txt"
    target.write_text("ok", encoding="utf-8")
    await_decision = pytest.fail
    monkeypatch.setattr(approval_module, "_await_gateway_decision", await_decision)

    result = approval_module.check_read_file_guard(str(target))

    assert result["approved"] is True


def test_missing_workspace_mapping_still_requires_approval(api_read_context, monkeypatch):
    session_key, workspace = api_read_context
    target = workspace.parent / "shared.txt"
    target.write_text("shared", encoding="utf-8")
    approval_module.register_gateway_notify(session_key, lambda _data: None)
    monkeypatch.setattr("tools.user_isolation.resolve_runtime_user", lambda: None)
    monkeypatch.setattr(
        approval_module,
        "_await_gateway_decision",
        lambda *_args, **_kwargs: {"resolved": True, "choice": "once"},
    )

    result = approval_module.check_read_file_guard(str(target))

    assert result["approved"] is True
    assert result["user_approved"] is True


@pytest.mark.parametrize("choice, approved", [("once", True), ("deny", False)])
def test_external_file_uses_structured_non_permanent_approval(
    api_read_context, monkeypatch, choice, approved
):
    session_key, workspace = api_read_context
    target = workspace.parent / "shared.txt"
    target.write_text("shared", encoding="utf-8")
    seen = {}
    approval_module.register_gateway_notify(session_key, lambda _data: None)

    def decide(_session_key, _notify, data, **_kwargs):
        seen.update(data)
        return {"resolved": True, "choice": choice}

    monkeypatch.setattr(approval_module, "_await_gateway_decision", decide)

    result = approval_module.check_read_file_guard(str(target))

    assert result["approved"] is approved
    assert seen["tool"] == "read_file"
    assert seen["allow_permanent"] is False
    assert seen["pattern_key"].startswith("read_file:")


def test_external_file_session_approval_is_reused_for_same_path(api_read_context, monkeypatch):
    session_key, workspace = api_read_context
    target = workspace.parent / "shared.txt"
    target.write_text("shared", encoding="utf-8")
    approval_module.register_gateway_notify(session_key, lambda _data: None)
    calls = 0

    def decide(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return {"resolved": True, "choice": "session"}

    monkeypatch.setattr(approval_module, "_await_gateway_decision", decide)

    first = approval_module.check_read_file_guard(str(target))
    second = approval_module.check_read_file_guard(str(target))

    assert first["approved"] is True
    assert second["approved"] is True
    assert calls == 1
