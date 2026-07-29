import json
from pathlib import Path

import pytest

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


def test_artifact_create_html_accepts_standard_document_and_wraps_fragment(tmp_path, monkeypatch):
    monkeypatch.setattr(business_artifacts, "_root", lambda: tmp_path / "business_artifacts")
    tokens = set_session_vars(platform="api_server", user_id="employee-001", session_id="run-html")
    try:
        document = _result({
            "format": "html",
            "filename": "浪潮集团.html",
            "content": """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>浪潮集团</title><style>body{font-family:sans-serif}.grid{display:grid}@media(max-width:768px){.grid{display:block}}</style>
</head><body><nav><a href="#overview">概况</a></nav><section id="overview" style="padding:20px">
<table><tr><th>公司</th></tr><tr><td>浪潮集团</td></tr></table>
<a href="https://www.inspur.com" target="_blank" rel="external">官方网站</a></section></body></html>""",
        })
        fragment = _result({
            "format": "html",
            "filename": "summary.html",
            "content": '<main><h1>运行摘要</h1><img alt="dot" src="data:image/png;base64,iVBORw0KGgo="></main>',
        })
    finally:
        clear_session_vars(tokens)

    assert document["success"] is True
    artifact = document["artifact"]
    assert artifact["extension"] == "html"
    assert artifact["mime"] == "text/html; charset=utf-8"
    assert artifact["preview"] == {"kind": "none", "available": False}
    stored = business_artifacts.get_artifact("employee-001", artifact["id"])
    saved = Path(stored["path"]).read_text(encoding="utf-8")
    assert 'rel="external noopener noreferrer"' in saved
    assert "@media(max-width:768px)" in saved

    wrapped = business_artifacts.get_artifact("employee-001", fragment["artifact"]["id"])
    wrapped_html = Path(wrapped["path"]).read_text(encoding="utf-8")
    assert wrapped_html.startswith("<!DOCTYPE html>\n<html lang=\"zh-CN\">")
    assert '<meta charset="utf-8">' in wrapped_html
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in wrapped_html
    assert "<title>summary</title>" in wrapped_html


@pytest.mark.parametrize(
    "content",
    [
        "<script>alert(1)</script>",
        '<div onclick="alert(1)">unsafe</div>',
        '<a href="javascript:alert(1)">unsafe</a>',
        '<form action="https://example.com"><input name="secret"></form>',
        '<iframe src="https://example.com"></iframe>',
        '<img src="https://example.com/tracker.png">',
        '<link rel="stylesheet" href="https://example.com/theme.css">',
        '<style>body{background:url(https://example.com/a.png)}</style>',
        '<style>@im\\70 ort "https://example.com/theme.css";</style>',
        '<meta http-equiv="refresh" content="0;url=https://example.com">',
    ],
)
def test_artifact_create_html_rejects_active_or_remote_content(tmp_path, monkeypatch, content):
    monkeypatch.setattr(business_artifacts, "_root", lambda: tmp_path / "business_artifacts")
    tokens = set_session_vars(platform="api_server", user_id="employee-001", session_id="run-html-errors")
    try:
        result = _result({"format": "html", "filename": "unsafe.html", "content": content})
    finally:
        clear_session_vars(tokens)

    assert result["success"] is False
    assert "invalid static HTML" in result["error"]


def test_artifact_create_html_rejects_content_over_one_mb(tmp_path, monkeypatch):
    monkeypatch.setattr(business_artifacts, "_root", lambda: tmp_path / "business_artifacts")
    tokens = set_session_vars(platform="api_server", user_id="employee-001", session_id="run-html-limit")
    try:
        result = _result({"format": "html", "filename": "large.html", "content": "x" * 1_000_001})
    finally:
        clear_session_vars(tokens)

    assert result["success"] is False
    assert "1 MB" in result["error"]
