import asyncio
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web

from gateway import kb_store
from gateway.platforms.api_server import APIServerAdapter


class _FakeConnection:
    def __init__(self, row):
        self.row = row
        self.params = None
        self.closed = False

    def execute(self, _sql, params):
        self.params = params
        return self

    def fetchone(self):
        return self.row

    def close(self):
        self.closed = True


def test_get_document_file_enforces_namespace_and_kb(tmp_path, monkeypatch):
    conn = _FakeConnection(("report.pdf", "application/pdf", 4))
    monkeypatch.setattr(kb_store, "_connect", lambda: conn)
    monkeypatch.setattr(kb_store, "_kb_dir", lambda: tmp_path)
    path = tmp_path / "files" / "public" / "7__report.pdf"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"%PDF")

    document = kb_store.get_document_file("public", "operations", 7)

    assert conn.params == (7, "public", "operations")
    assert conn.closed is True
    assert document == {
        "path": path.resolve(),
        "filename": "report.pdf",
        "mime": "application/pdf",
        "bytes": 4,
    }


def test_get_document_file_returns_none_for_wrong_kb(monkeypatch):
    conn = _FakeConnection(None)
    monkeypatch.setattr(kb_store, "_connect", lambda: conn)

    assert kb_store.get_document_file("public", "wrong-kb", 7) is None
    assert conn.params == (7, "public", "wrong-kb")


def test_get_document_file_rejects_file_resolving_outside_namespace(tmp_path, monkeypatch):
    conn = _FakeConnection(("report.pdf", "application/pdf", 4))
    monkeypatch.setattr(kb_store, "_connect", lambda: conn)
    monkeypatch.setattr(kb_store, "_kb_dir", lambda: tmp_path)
    path = tmp_path / "files" / "public" / "7__report.pdf"
    path.parent.mkdir(parents=True)
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"%PDF")
    try:
        path.symlink_to(outside)
    except (OSError, NotImplementedError):
        return

    assert kb_store.get_document_file("public", "operations", 7) is None


def _adapter(auth_response=None, admin_response=None):
    adapter = APIServerAdapter.__new__(APIServerAdapter)
    adapter._check_auth = lambda _request: auth_response
    adapter._require_admin = lambda _request: ("admin", admin_response)
    return adapter


def test_document_file_handler_returns_inline_or_attachment(tmp_path):
    path = tmp_path / "report.pdf"
    path.write_bytes(b"%PDF")
    document = {
        "path": path,
        "filename": "污水处理报告.pdf",
        "mime": "application/pdf",
        "bytes": 4,
    }

    with patch("gateway.kb_store.get_document_file", return_value=document):
        inline = asyncio.run(APIServerAdapter._handle_kb_document_file(
            _adapter(), SimpleNamespace(match_info={"kb": "operations", "doc_id": "7"}, query={})
        ))
        download = asyncio.run(APIServerAdapter._handle_kb_document_file(
            _adapter(), SimpleNamespace(
                match_info={"kb": "operations", "doc_id": "7"}, query={"download": "1"}
            )
        ))

    assert isinstance(inline, web.FileResponse)
    assert inline.headers["Content-Type"] == "application/pdf"
    assert inline.headers["Content-Disposition"].startswith("inline; filename*=UTF-8''")
    assert download.headers["Content-Disposition"].startswith("attachment; filename*=UTF-8''")


def test_document_file_handler_preserves_auth_and_not_found():
    unauthorized = web.Response(status=401)
    response = asyncio.run(APIServerAdapter._handle_kb_document_file(
        _adapter(auth_response=unauthorized),
        SimpleNamespace(match_info={"kb": "operations", "doc_id": "7"}, query={}),
    ))
    assert response.status == 401

    with patch("gateway.kb_store.get_document_file", return_value=None):
        missing = asyncio.run(APIServerAdapter._handle_kb_document_file(
            _adapter(), SimpleNamespace(match_info={"kb": "operations", "doc_id": "7"}, query={})
        ))
    assert missing.status == 404
