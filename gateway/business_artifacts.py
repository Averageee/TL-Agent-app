"""User-scoped downloadable artifacts created by TL-Agent business tools."""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List

from hermes_constants import get_hermes_home


_OWNER_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_ARTIFACT_ID_RE = re.compile(r"^[a-f0-9]{32}$")
_MAX_COLUMNS = 100
_MAX_ROWS = 10_000
_MAX_CELL_LENGTH = 32_000


def _root() -> Path:
    return get_hermes_home() / "business_artifacts"


def _owner_root(owner: str) -> Path:
    if not _OWNER_RE.fullmatch(str(owner or "")):
        raise ValueError("invalid artifact owner")
    path = _root() / owner
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(_root(), 0o700)
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _filename(value: str) -> str:
    cleaned = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", str(value or "").strip())
    cleaned = cleaned.strip(" .")[:100] or "business-data"
    return cleaned if cleaned.lower().endswith(".xlsx") else f"{cleaned}.xlsx"


def _cell_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, date, datetime)):
        return value
    if isinstance(value, (dict, list, tuple)):
        value = json.dumps(value, ensure_ascii=False)
    text = str(value)
    if text.startswith(("=", "+", "-", "@")):
        text = f"'{text}"
    return text[:_MAX_CELL_LENGTH]


def _normalize_columns(columns: Iterable[Any]) -> List[Dict[str, str]]:
    normalized: List[Dict[str, str]] = []
    for raw in list(columns or [])[:_MAX_COLUMNS]:
        if isinstance(raw, str):
            key = raw.strip()
            label = key
        elif isinstance(raw, dict):
            key = str(raw.get("key") or raw.get("field") or "").strip()
            label = str(raw.get("label") or raw.get("title") or key).strip()
        else:
            continue
        if key and label and key not in {item["key"] for item in normalized}:
            normalized.append({"key": key[:128], "label": label[:128]})
    if not normalized:
        raise ValueError("at least one Excel column is required")
    return normalized


def create_xlsx(
    owner: str,
    title: str,
    columns: Iterable[Any],
    rows: Iterable[Dict[str, Any]],
    *,
    session_id: str = "",
) -> Dict[str, Any]:
    """Create a styled XLSX and return its owner-scoped download metadata."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError as exc:
        raise RuntimeError("Excel generation requires openpyxl") from exc

    normalized_columns = _normalize_columns(columns)
    normalized_rows = [row for row in list(rows or [])[:_MAX_ROWS] if isinstance(row, dict)]
    artifact_id = uuid.uuid4().hex
    filename = _filename(title)
    owner_root = _owner_root(owner)
    output_path = owner_root / f"{artifact_id}.xlsx"
    manifest_path = owner_root / f"{artifact_id}.json"
    temp_path = owner_root / f".{artifact_id}.xlsx.tmp"

    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = re.sub(r"[\\/*?:\[\]]", "_", Path(filename).stem)[:31] or "Data"
    worksheet.append([item["label"] for item in normalized_columns])
    for row in normalized_rows:
        worksheet.append([_cell_value(row.get(item["key"])) for item in normalized_columns])

    header_fill = PatternFill("solid", fgColor="DCEAF7")
    for cell in worksheet[1]:
        cell.fill = header_fill
        cell.font = Font(bold=True, color="17324D")
        cell.alignment = Alignment(horizontal="center", vertical="center")
    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = worksheet.dimensions
    for index, item in enumerate(normalized_columns, start=1):
        values = [item["label"]]
        values.extend(str(row.get(item["key"], "")) for row in normalized_rows[:500])
        worksheet.column_dimensions[get_column_letter(index)].width = min(
            42, max(10, max((len(value) for value in values), default=10) + 2)
        )

    workbook.save(temp_path)
    temp_path.replace(output_path)
    try:
        os.chmod(output_path, 0o600)
    except OSError:
        pass

    manifest = {
        "id": artifact_id,
        "owner": owner,
        "session_id": str(session_id or "")[:128],
        "filename": filename,
        "mime": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "bytes": output_path.stat().st_size,
        "row_count": len(normalized_rows),
        "column_count": len(normalized_columns),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    manifest_tmp = manifest_path.with_suffix(".json.tmp")
    manifest_tmp.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    manifest_tmp.replace(manifest_path)
    try:
        os.chmod(manifest_path, 0o600)
    except OSError:
        pass

    return {
        **manifest,
        "download_url": f"/api/business-artifacts/{artifact_id}/download",
        "markdown_link": f"[下载 {filename}](/api/business-artifacts/{artifact_id}/download)",
    }


def get_artifact(owner: str, artifact_id: str) -> Dict[str, Any] | None:
    """Resolve an artifact only within the authenticated owner's directory."""
    if not _ARTIFACT_ID_RE.fullmatch(str(artifact_id or "")):
        return None
    try:
        owner_root = _owner_root(owner).resolve()
        manifest_path = (owner_root / f"{artifact_id}.json").resolve()
        output_path = (owner_root / f"{artifact_id}.xlsx").resolve()
        manifest_path.relative_to(owner_root)
        output_path.relative_to(owner_root)
        if not manifest_path.is_file() or not output_path.is_file():
            return None
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("owner") != owner:
            return None
        return {**manifest, "path": output_path}
    except (OSError, ValueError, json.JSONDecodeError):
        return None
