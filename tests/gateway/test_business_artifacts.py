import asyncio
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web

from gateway import business_artifacts
from gateway.platforms.api_server import APIServerAdapter


def test_create_xlsx_is_owner_scoped_and_blocks_formula_injection(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    artifact = business_artifacts.create_xlsx(
        "u1001",
        "八厂水位汇总",
        [
            {"key": "plant", "label": "水厂"},
            {"key": "level", "label": "水位(m)"},
            {"key": "note", "label": "备注"},
        ],
        [
            {"plant": "一厂", "level": 2.4, "note": "正常"},
            {"plant": "二厂", "level": 3.1, "note": "=HYPERLINK(\"https://example.com\")"},
        ],
        session_id="session-1",
    )

    owned = business_artifacts.get_artifact("u1001", artifact["id"])
    assert owned is not None
    assert owned["filename"] == "八厂水位汇总.xlsx"
    assert owned["row_count"] == 2
    assert business_artifacts.get_artifact("u1002", artifact["id"]) is None

    from openpyxl import load_workbook

    workbook = load_workbook(owned["path"], data_only=False)
    worksheet = workbook.active
    assert [cell.value for cell in worksheet[1]] == ["水厂", "水位(m)", "备注"]
    assert worksheet[2][1].value == 2.4
    assert worksheet[3][2].value.startswith("'=HYPERLINK")


def _adapter(user="u1001", auth_response=None):
    adapter = APIServerAdapter.__new__(APIServerAdapter)
    adapter._check_auth = lambda _request: auth_response
    adapter._current_web_user_id_or_error = lambda _request: (user, None)
    return adapter


def test_business_artifact_download_handler_enforces_owner(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    artifact = business_artifacts.create_xlsx(
        "u1001", "levels", [{"key": "level", "label": "Level"}], [{"level": 2.5}]
    )
    request = SimpleNamespace(match_info={"artifact_id": artifact["id"]})

    response = asyncio.run(APIServerAdapter._handle_business_artifact_download(_adapter(), request))
    forbidden = asyncio.run(APIServerAdapter._handle_business_artifact_download(_adapter("u1002"), request))

    assert isinstance(response, web.FileResponse)
    assert response.headers["Content-Type"].endswith("spreadsheetml.sheet")
    assert response.headers["Content-Disposition"].startswith("attachment; filename*=UTF-8''")
    assert response.headers["Cache-Control"] == "private, no-store"
    assert forbidden.status == 404


def test_business_artifact_download_preserves_auth_and_not_found():
    unauthorized = web.Response(status=401)
    auth_response = asyncio.run(APIServerAdapter._handle_business_artifact_download(
        _adapter(auth_response=unauthorized), SimpleNamespace(match_info={"artifact_id": "0" * 32})
    ))
    assert auth_response.status == 401

    with patch("gateway.business_artifacts.get_artifact", return_value=None):
        missing = asyncio.run(APIServerAdapter._handle_business_artifact_download(
            _adapter(), SimpleNamespace(match_info={"artifact_id": "0" * 32})
        ))
    assert missing.status == 404
