import asyncio
import json
import zipfile
from pathlib import Path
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
    assert artifact["preview"]["kind"] == "table"
    assert artifact["preview"]["rows"][0] == ["水厂", "水位(m)", "备注"]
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


def test_html_artifact_download_is_attachment_and_has_no_preview(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    artifact = business_artifacts.create_html(
        "u1001",
        "静态页面",
        '<main style="display:grid"><h1>静态页面</h1></main>',
        filename="静态页面.html",
        session_id="session-html",
    )
    request = SimpleNamespace(match_info={"artifact_id": artifact["id"]})

    download = asyncio.run(APIServerAdapter._handle_artifact_download(_adapter(), request))
    preview = asyncio.run(APIServerAdapter._handle_artifact_preview(_adapter(), request))

    assert isinstance(download, web.FileResponse)
    assert download.headers["Content-Type"] == "text/html; charset=utf-8"
    assert download.headers["Content-Disposition"].startswith("attachment; filename*=UTF-8''")
    assert download.headers["X-Content-Type-Options"] == "nosniff"
    assert download.headers["Cache-Control"] == "private, no-store"
    assert preview.status == 404


def test_register_text_and_bundle_more_than_six_files(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    artifacts = []
    for index in range(7):
        source = tmp_path / f"report-{index + 1}.txt"
        source.write_text(f"report {index + 1}", encoding="utf-8")
        artifacts.append(business_artifacts.register_file("u1001", source, session_id="session-1"))

    finalized = business_artifacts.finalize_artifacts(
        "u1001", artifacts, title="七份报告", session_id="session-1"
    )

    assert len(finalized) == 1
    bundled = finalized[0]
    assert bundled["extension"] == "zip"
    assert bundled["file_count"] == 7
    assert bundled["preview"]["kind"] == "archive-list"
    owned = business_artifacts.get_artifact("u1001", bundled["id"])
    with zipfile.ZipFile(owned["path"]) as archive:
        names = archive.namelist()
        assert "文件清单.txt" in names
        assert len([name for name in names if name.startswith("report-")]) == 7


def test_finalize_keeps_six_owned_artifacts_and_rejects_foreign_ids(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    source = tmp_path / "data.json"
    source.write_text(json.dumps({"ok": True}), encoding="utf-8")
    owned = [
        business_artifacts.register_file("u1001", source, filename=f"data-{index}.json")
        for index in range(6)
    ]
    foreign = business_artifacts.register_file("u1002", source, filename="foreign.json")

    finalized = business_artifacts.finalize_artifacts("u1001", [*owned, foreign])

    assert [item["id"] for item in finalized] == [item["id"] for item in owned]
    assert all(item["preview"]["kind"] == "text" for item in finalized)


def test_office_registration_creates_pdf_preview_when_converter_succeeds(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    source = tmp_path / "report.docx"
    source.write_bytes(b"fake docx for converter contract")

    def fake_convert(command, **_kwargs):
        output_dir = Path(command[command.index("--outdir") + 1])
        (output_dir / f"{Path(command[-1]).stem}.pdf").write_bytes(b"%PDF-1.4\n%%EOF")

    monkeypatch.setattr("gateway.business_artifacts.shutil.which", lambda _name: "/usr/bin/libreoffice")
    monkeypatch.setattr("gateway.business_artifacts.subprocess.run", fake_convert)

    artifact = business_artifacts.register_file("u1001", source)
    owned = business_artifacts.get_artifact("u1001", artifact["id"])

    assert artifact["preview"]["kind"] == "pdf"
    assert artifact["preview"]["url"].endswith("/preview")
    assert owned["preview_path"].read_bytes().startswith(b"%PDF")


def test_generic_artifact_metadata_and_preview_enforce_owner(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    image = tmp_path / "preview.png"
    image.write_bytes(b"not-a-real-image-but-safe-to-serve")
    artifact = business_artifacts.register_file("u1001", image)
    request = SimpleNamespace(match_info={"artifact_id": artifact["id"]})

    metadata = asyncio.run(APIServerAdapter._handle_artifact_metadata(_adapter(), request))
    preview = asyncio.run(APIServerAdapter._handle_artifact_preview(_adapter(), request))
    forbidden = asyncio.run(APIServerAdapter._handle_artifact_metadata(_adapter("u1002"), request))

    assert metadata.status == 200
    assert metadata.body
    assert isinstance(preview, web.FileResponse)
    assert preview.headers["Content-Disposition"] == "inline"
    assert forbidden.status == 404
