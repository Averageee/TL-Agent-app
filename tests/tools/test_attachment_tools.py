import json
import sqlite3

import pytest

from gateway.session_context import clear_session_vars, set_session_vars
from tools.attachment_tools import attachment_read, attachment_search


ATTACHMENT_ID = "0123456789abcdef"


@pytest.fixture
def attachment_root(tmp_path):
    root = tmp_path / "attachments"
    root.mkdir()
    tokens = set_session_vars(attachment_root=str(root))
    try:
        yield root
    finally:
        clear_session_vars(tokens)


def _write_manifest(root, **overrides):
    item = {
        "id": ATTACHMENT_ID,
        "name": "notes.txt",
        "kind": "document",
        "size": 24,
        "stored_name": f"{ATTACHMENT_ID}.txt",
        "extracted_name": f"{ATTACHMENT_ID}.txt",
    }
    item.update(overrides)
    (root / "manifest.json").write_text(
        json.dumps({"items": [item]}), encoding="utf-8"
    )
    return item


def _error(result):
    return json.loads(result)["error"]


def test_attachment_read_uses_current_manifest_id_and_paginates(attachment_root):
    _write_manifest(attachment_root)
    (attachment_root / f"{ATTACHMENT_ID}.txt").write_text(
        "line one\nline two\nline three\n", encoding="utf-8"
    )

    result = attachment_read(ATTACHMENT_ID, offset=2, limit=1)

    assert result["content"] == "line two"
    assert result["lines_returned"] == 1
    assert result["total_lines"] == 3
    assert result["truncated"] is True
    assert result["next_offset"] == 3


def test_attachment_read_rejects_id_outside_current_manifest(attachment_root):
    _write_manifest(attachment_root)

    message = _error(attachment_read("fedcba9876543210"))

    assert "current conversation" in message


def test_attachment_read_rejects_manifest_path_escape(attachment_root):
    outside = attachment_root.parent / "outside.txt"
    outside.write_text("must not be read", encoding="utf-8")
    _write_manifest(attachment_root, extracted_name="../outside.txt")

    message = _error(attachment_read(ATTACHMENT_ID))

    assert "failed" in message.lower()


def test_attachment_read_rejects_image_as_text(attachment_root):
    _write_manifest(attachment_root, kind="image", extracted_name="")

    message = _error(attachment_read(ATTACHMENT_ID))

    assert "vision" in message.lower()


def test_attachment_search_hides_server_paths_and_redacts_snippet(attachment_root):
    _write_manifest(attachment_root)
    db_path = attachment_root / "attachments.sqlite"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE VIRTUAL TABLE attachment_fts USING fts5(attachment_id UNINDEXED, name, content)"
        )
        conn.execute(
            "INSERT INTO attachment_fts(attachment_id, name, content) VALUES (?, ?, ?)",
            (ATTACHMENT_ID, "notes.txt", "token OPENAI_API_KEY=super-secret-value"),
        )

    result = attachment_search("token")

    assert result["count"] == 1
    item = result["results"][0]
    assert "file_path" not in item
    assert "text_path" not in item
    assert "super-secret-value" not in item["snippet"]
