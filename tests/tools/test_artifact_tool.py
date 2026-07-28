import json
from pathlib import Path

from gateway import business_artifacts
from gateway.session_context import clear_session_vars, set_session_vars
from tools.artifact_tool import _artifact_create


def _result(payload):
    return json.loads(_artifact_create(payload))


def test_artifact_create_requires_authenticated_user():
    tokens = set_session_vars(platform="api_server", user_id="", session_id="run-test")
    try:
        result = _result({"format": "txt", "filename": "report.txt", "content": "hello"})
    finally:
        clear_session_vars(tokens)

    assert "success" not in result
    assert "authenticated user session" in result["error"]


def test_artifact_create_csv_text_and_json_are_user_scoped(tmp_path, monkeypatch):
    monkeypatch.setattr(business_artifacts, "_root", lambda: tmp_path / "business_artifacts")
    tokens = set_session_vars(
        platform="api_server",
        user_id="employee-001",
        session_key="employee-001",
        session_id="run-files",
    )
    try:
        csv_result = _result({
            "format": "csv",
            "filename": "data.csv",
            "columns": ["name", "value"],
            "rows": [{"name": "A", "value": 1}],
        })
        text_result = _result({
            "format": "txt",
            "filename": "notes.txt",
            "content": "hello",
        })
        json_result = _result({
            "format": "json",
            "filename": "result.json",
            "content": '{"ok": true}',
        })
    finally:
        clear_session_vars(tokens)

    for result in (csv_result, text_result, json_result):
        assert result["success"] is True
        artifact = result["artifact"]
        assert artifact["session_id"] == "run-files"
        stored = business_artifacts.get_artifact("employee-001", artifact["id"])
        assert stored is not None
        assert Path(stored["path"]).is_relative_to(tmp_path / "business_artifacts" / "employee-001")


def test_artifact_create_rejects_invalid_json_and_missing_columns(tmp_path, monkeypatch):
    monkeypatch.setattr(business_artifacts, "_root", lambda: tmp_path / "business_artifacts")
    tokens = set_session_vars(platform="api_server", user_id="employee-001", session_id="run-errors")
    try:
        invalid_json = _result({
            "format": "json",
            "filename": "invalid.json",
            "content": "not-json",
        })
        missing_columns = _result({
            "format": "csv",
            "filename": "data.csv",
            "rows": [{"value": 1}],
        })
    finally:
        clear_session_vars(tokens)

    assert invalid_json["success"] is False
    assert missing_columns["success"] is False
