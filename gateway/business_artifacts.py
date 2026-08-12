"""User-scoped downloadable files and safe previews created by TL-Agent tools."""

from __future__ import annotations

import base64
import csv
import json
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from datetime import date, datetime, timezone
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, Iterable, List
from urllib.parse import urlsplit

from hermes_constants import get_hermes_home


_OWNER_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_ARTIFACT_ID_RE = re.compile(r"^[a-f0-9]{32}$")
_MAX_COLUMNS = 100
_MAX_ROWS = 10_000
_MAX_CELL_LENGTH = 32_000
_MAX_ARTIFACT_BYTES = 200 * 1024 * 1024
_MAX_TEXT_PREVIEW = 8_000
_MAX_PREVIEW_ROWS = 12
_MAX_PREVIEW_COLUMNS = 8
_MAX_ARCHIVE_ENTRIES = 200
_MAX_CONTENT_LENGTH = 1_000_000
_MAX_SLIDES = 100
_MAX_BULLETS_PER_SLIDE = 100
_CARD_LIMIT = 6

_MIME_BY_EXTENSION = {
    ".csv": "text/csv",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".html": "text/html; charset=utf-8",
    ".json": "application/json",
    ".md": "text/markdown",
    ".pdf": "application/pdf",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".zip": "application/zip",
}

_HTML_DOCUMENT_TAGS = {"html", "head", "body"}
_HTML_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
_HTML_FORBIDDEN_TAGS = {
    "applet",
    "audio",
    "base",
    "button",
    "canvas",
    "embed",
    "fieldset",
    "form",
    "frame",
    "frameset",
    "iframe",
    "input",
    "link",
    "math",
    "object",
    "option",
    "portal",
    "script",
    "select",
    "source",
    "svg",
    "textarea",
    "track",
    "video",
    "webview",
}
_HTML_NETWORK_ATTRIBUTES = {
    "action",
    "archive",
    "background",
    "cite",
    "classid",
    "codebase",
    "data",
    "dynsrc",
    "formaction",
    "longdesc",
    "lowsrc",
    "manifest",
    "ping",
    "poster",
    "profile",
    "srcdoc",
    "srcset",
    "usemap",
    "xlink:href",
    "xml:base",
}
_DATA_IMAGE_RE = re.compile(
    r"^data:image/(?:png|jpeg|gif|webp|avif);base64,([A-Za-z0-9+/]*={0,2})$",
    re.IGNORECASE,
)
_CSS_ESCAPE_RE = re.compile(
    r"\\(?:([0-9a-fA-F]{1,6})(?:\r\n|[ \t\r\n\f])?|((?:\r\n)|[\n\r\f])|(.))",
    re.DOTALL,
)


def _decode_css_escapes(value: str) -> str:
    def replace(match: re.Match[str]) -> str:
        hexadecimal, newline, escaped = match.groups()
        if hexadecimal:
            codepoint = int(hexadecimal, 16)
            return "\ufffd" if codepoint == 0 or codepoint > 0x10FFFF else chr(codepoint)
        if newline:
            return ""
        return escaped or ""

    return _CSS_ESCAPE_RE.sub(replace, value)


def _validate_static_css(value: str) -> None:
    scan = _decode_css_escapes(str(value or ""))
    scan = re.sub(r"/\*.*?\*/", "", scan, flags=re.DOTALL).casefold()
    forbidden_patterns = {
        r"\burl\s*\(": "CSS url() is not allowed",
        r"@\s*import\b": "CSS @import is not allowed",
        r"\bexpression\s*\(": "CSS expression() is not allowed",
        r"\bbehavior\s*:": "CSS behavior is not allowed",
        r"-moz-binding\s*:": "CSS binding is not allowed",
        r"\bprogid\s*:": "legacy executable CSS filters are not allowed",
        r"(?:^|[^\w-])(?:-webkit-)?image(?:-set)?\s*\(": "CSS network images are not allowed",
    }
    for pattern, message in forbidden_patterns.items():
        if re.search(pattern, scan):
            raise ValueError(message)


def _normalize_https_href(value: str) -> tuple[str, bool]:
    href = str(value or "").strip()
    if not href:
        raise ValueError("empty HTML links are not allowed")
    if any(ord(char) < 0x20 for char in href) or "\\" in href:
        raise ValueError("HTML link contains invalid characters")
    if href.startswith("#"):
        return href, False
    parsed = urlsplit(href)
    if parsed.scheme.casefold() != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError("HTML links must use a page anchor or HTTPS URL")
    return href, True


def _validate_data_image(value: str) -> str:
    source = str(value or "").strip()
    match = _DATA_IMAGE_RE.fullmatch(source)
    if not match:
        raise ValueError("HTML images must be embedded PNG, JPEG, GIF, WebP, or AVIF data")
    try:
        base64.b64decode(match.group(1), validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("HTML image data is invalid") from exc
    return source


class _StaticHTMLNormalizer(HTMLParser):
    def __init__(self, title: str):
        super().__init__(convert_charrefs=False)
        self.title = title
        self.output: List[str] = []
        self.document_tag_counts = {tag: 0 for tag in _HTML_DOCUMENT_TAGS}
        self.document_end_counts = {tag: 0 for tag in _HTML_DOCUMENT_TAGS}
        self.doctype_count = 0
        self.style_depth = 0

    def _render_start_tag(self, tag: str, attrs: list[tuple[str, str | None]], *, closed: bool) -> None:
        tag = tag.casefold()
        if not re.fullmatch(r"[a-z][a-z0-9:-]*", tag):
            raise ValueError("HTML tag name is invalid")
        if tag in _HTML_FORBIDDEN_TAGS:
            raise ValueError(f"HTML tag <{tag}> is not allowed")
        if tag in self.document_tag_counts:
            self.document_tag_counts[tag] += 1

        normalized: list[tuple[str, str | None]] = []
        seen = set()
        https_link = False
        for raw_name, raw_value in attrs:
            name = raw_name.casefold()
            if not re.fullmatch(r"[a-z_:][a-z0-9_.:-]*", name):
                raise ValueError("HTML attribute name is invalid")
            if name in seen:
                raise ValueError(f"duplicate HTML attribute {name} is not allowed")
            seen.add(name)
            value = raw_value
            if name.startswith("on"):
                raise ValueError("HTML event attributes are not allowed")
            if name == "http-equiv" and tag == "meta":
                raise ValueError("HTML meta http-equiv is not allowed")
            if name == "style" and value is not None:
                _validate_static_css(value)
            if name == "href":
                if tag != "a" or value is None:
                    raise ValueError("HTML href is only allowed on links")
                value, https_link = _normalize_https_href(value)
            elif name == "src":
                if tag != "img" or value is None:
                    raise ValueError("HTML external resources are not allowed")
                value = _validate_data_image(value)
            elif name in _HTML_NETWORK_ATTRIBUTES:
                raise ValueError(f"HTML attribute {name} is not allowed")
            normalized.append((name, value))

        if https_link:
            rel_index = next((index for index, item in enumerate(normalized) if item[0] == "rel"), None)
            if rel_index is None:
                normalized.append(("rel", "noopener noreferrer"))
            else:
                rel_tokens = [token for token in str(normalized[rel_index][1] or "").split() if token]
                existing = {token.casefold() for token in rel_tokens}
                rel_tokens.extend(token for token in ("noopener", "noreferrer") if token not in existing)
                normalized[rel_index] = ("rel", " ".join(rel_tokens))

        rendered_attrs = "".join(
            f" {name}" if value is None else f' {name}="{escape(value, quote=True)}"'
            for name, value in normalized
        )
        suffix = " />" if closed else ">"
        self.output.append(f"<{tag}{rendered_attrs}{suffix}")
        if tag == "style":
            self.style_depth += 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._render_start_tag(tag, attrs, closed=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.casefold() not in _HTML_VOID_TAGS:
            raise ValueError(f"HTML tag <{tag.casefold()}> cannot be self-closing")
        self._render_start_tag(tag, attrs, closed=True)
        if tag.casefold() == "style":
            self.style_depth -= 1

    def handle_endtag(self, tag: str) -> None:
        tag = tag.casefold()
        if tag in _HTML_FORBIDDEN_TAGS:
            raise ValueError(f"HTML tag <{tag}> is not allowed")
        if tag in self.document_end_counts:
            self.document_end_counts[tag] += 1
        self.output.append(f"</{tag}>")
        if tag == "style":
            if self.style_depth <= 0:
                raise ValueError("HTML style tag is malformed")
            self.style_depth -= 1

    def handle_data(self, data: str) -> None:
        if self.style_depth:
            _validate_static_css(data)
        self.output.append(data)

    def handle_entityref(self, name: str) -> None:
        self.output.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.output.append(f"&#{name};")

    def handle_comment(self, data: str) -> None:
        self.output.append(f"<!--{data.replace('--', '- -')}-->")

    def handle_decl(self, decl: str) -> None:
        if " ".join(decl.casefold().split()) != "doctype html" or self.doctype_count:
            raise ValueError("only one HTML5 doctype is allowed")
        self.doctype_count += 1
        self.output.append("<!DOCTYPE html>")

    def handle_pi(self, _data: str) -> None:
        raise ValueError("HTML processing instructions are not allowed")

    def unknown_decl(self, _data: str) -> None:
        raise ValueError("HTML declarations are not allowed")

    def normalized(self) -> str:
        self.close()
        if self.style_depth:
            raise ValueError("HTML style tag is not closed")
        counts = self.document_tag_counts
        end_counts = self.document_end_counts
        is_document = all(counts[tag] == 1 and end_counts[tag] == 1 for tag in _HTML_DOCUMENT_TAGS)
        if (any(counts.values()) or any(end_counts.values())) and not is_document:
            raise ValueError("HTML must be a complete document or a fragment without html/head/body tags")
        content = "".join(self.output)
        if is_document:
            return content if self.doctype_count else f"<!DOCTYPE html>\n{content}"
        safe_title = escape(self.title or "TL-Agent 页面")
        return (
            "<!DOCTYPE html>\n"
            '<html lang="zh-CN">\n<head>\n'
            '  <meta charset="utf-8">\n'
            '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f"  <title>{safe_title}</title>\n"
            "</head>\n<body>\n"
            f"{content}\n"
            "</body>\n</html>\n"
        )


def _root() -> Path:
    return get_hermes_home() / "business_artifacts"


def _owner_root(owner: str) -> Path:
    if not _OWNER_RE.fullmatch(str(owner or "")):
        raise ValueError("invalid artifact owner")
    root = _root()
    path = root / owner
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(root, 0o700)
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _safe_filename(value: str, default: str = "file") -> str:
    cleaned = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", str(value or "").strip())
    return cleaned.strip(" .")[:140] or default


def _xlsx_filename(value: str) -> str:
    cleaned = _safe_filename(value, "business-data")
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


def _preview_text(value: Any, limit: int = 240) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        value = json.dumps(value, ensure_ascii=False)
    return str(value)[:limit]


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


def _mime_for(filename: str) -> str:
    extension = Path(filename).suffix.lower()
    return _MIME_BY_EXTENSION.get(extension) or mimetypes.guess_type(filename)[0] or "application/octet-stream"


def _chmod_file(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _write_manifest(owner_root: Path, artifact_id: str, manifest: Dict[str, Any]) -> None:
    path = owner_root / f"{artifact_id}.json"
    temp_path = owner_root / f".{artifact_id}.json.tmp"
    temp_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    temp_path.replace(path)
    _chmod_file(path)


def _spreadsheet_preview(path: Path, extension: str) -> Dict[str, Any]:
    rows: List[List[str]] = []
    total_rows = 0
    total_columns = 0
    if extension == ".xlsx":
        from openpyxl import load_workbook

        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            worksheet = workbook.active
            total_rows = int(worksheet.max_row or 0)
            total_columns = int(worksheet.max_column or 0)
            for row in worksheet.iter_rows(
                min_row=1,
                max_row=min(total_rows, _MAX_PREVIEW_ROWS),
                max_col=min(total_columns, _MAX_PREVIEW_COLUMNS),
                values_only=True,
            ):
                rows.append([_preview_text(value) for value in row])
        finally:
            workbook.close()
    else:
        with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
            reader = csv.reader(handle)
            for row in reader:
                total_rows += 1
                total_columns = max(total_columns, len(row))
                if len(rows) < _MAX_PREVIEW_ROWS:
                    rows.append([_preview_text(value) for value in row[:_MAX_PREVIEW_COLUMNS]])
    return {
        "kind": "table",
        "rows": rows,
        "row_count": max(0, total_rows - 1),
        "column_count": total_columns,
    }


def _text_preview(path: Path, extension: str) -> Dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")[:_MAX_TEXT_PREVIEW]
    if extension == ".json":
        try:
            text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)[:_MAX_TEXT_PREVIEW]
        except json.JSONDecodeError:
            pass
    return {"kind": "text", "text": text, "truncated": path.stat().st_size > len(text.encode("utf-8"))}


def _archive_preview(path: Path) -> Dict[str, Any]:
    entries = []
    total_bytes = 0
    with zipfile.ZipFile(path) as archive:
        all_entries = archive.infolist()
        for item in all_entries[:_MAX_ARCHIVE_ENTRIES]:
            total_bytes += max(0, int(item.file_size or 0))
            entries.append({
                "name": _safe_filename(item.filename.replace("\\", "/"), "file")[:240],
                "bytes": max(0, int(item.file_size or 0)),
                "directory": item.is_dir(),
                "encrypted": bool(item.flag_bits & 0x1),
            })
        if len(all_entries) > _MAX_ARCHIVE_ENTRIES:
            total_bytes += sum(max(0, int(item.file_size or 0)) for item in all_entries[_MAX_ARCHIVE_ENTRIES:])
    return {
        "kind": "archive-list",
        "entries": entries,
        "file_count": sum(1 for item in all_entries if not item.is_dir()),
        "uncompressed_bytes": total_bytes,
        "truncated": len(all_entries) > _MAX_ARCHIVE_ENTRIES,
    }


def _pdf_page_count(path: Path) -> int:
    try:
        from pypdf import PdfReader

        return len(PdfReader(str(path)).pages)
    except Exception:
        return 0


def _convert_office_to_pdf(path: Path, destination: Path) -> bool:
    executable = shutil.which("libreoffice") or shutil.which("soffice")
    if not executable:
        return False
    with tempfile.TemporaryDirectory(prefix="tl-agent-office-") as temp_dir:
        profile = Path(temp_dir) / "profile"
        output_dir = Path(temp_dir) / "output"
        output_dir.mkdir()
        command = [
            executable,
            "--headless",
            "--nologo",
            "--nodefault",
            "--nofirststartwizard",
            f"-env:UserInstallation={profile.resolve().as_uri()}",
            "--convert-to",
            "pdf",
            "--outdir",
            str(output_dir),
            str(path),
        ]
        try:
            subprocess.run(
                command,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=45,
            )
            converted = output_dir / f"{path.stem}.pdf"
            if not converted.is_file() or converted.stat().st_size <= 0:
                return False
            converted.replace(destination)
            _chmod_file(destination)
        except (OSError, subprocess.SubprocessError):
            return False
    return True


def _convert_office_preview(path: Path, owner_root: Path, artifact_id: str) -> Dict[str, Any]:
    preview_path = owner_root / f"{artifact_id}.preview.pdf"
    if not _convert_office_to_pdf(path, preview_path):
        return {"kind": "none", "available": False}
    return {
        "kind": "pdf",
        "available": True,
        "mime": "application/pdf",
        "preview_file": preview_path.name,
        "page_count": _pdf_page_count(preview_path),
    }


def _build_preview(path: Path, owner_root: Path, artifact_id: str) -> Dict[str, Any]:
    extension = path.suffix.lower()
    try:
        if extension in {".xlsx", ".csv"}:
            return _spreadsheet_preview(path, extension)
        if extension in {".txt", ".md", ".log", ".json"}:
            return _text_preview(path, extension)
        if extension == ".zip":
            return _archive_preview(path)
        if extension in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
            return {"kind": "image", "available": True, "mime": _mime_for(path.name)}
        if extension == ".pdf":
            return {"kind": "pdf", "available": True, "mime": "application/pdf", "page_count": _pdf_page_count(path)}
        if extension in {".docx", ".pptx"}:
            return _convert_office_preview(path, owner_root, artifact_id)
    except (OSError, ValueError, ImportError, zipfile.BadZipFile):
        pass
    return {"kind": "none", "available": False}


def public_artifact(artifact: Dict[str, Any]) -> Dict[str, Any]:
    artifact_id = str(artifact.get("id") or "")
    preview = dict(artifact.get("preview") or {})
    preview.pop("preview_file", None)
    if preview.get("kind") in {"image", "pdf"} and preview.get("available"):
        preview["url"] = f"/api/artifacts/{artifact_id}/preview"
    return {
        key: value
        for key, value in {
            "schema_version": int(artifact.get("schema_version") or 1),
            "id": artifact_id,
            "session_id": str(artifact.get("session_id") or ""),
            "filename": str(artifact.get("filename") or "file"),
            "extension": str(artifact.get("extension") or Path(str(artifact.get("filename") or "")).suffix.lstrip(".")).lower(),
            "mime": str(artifact.get("mime") or "application/octet-stream"),
            "bytes": max(0, int(artifact.get("bytes") or 0)),
            "created_at": str(artifact.get("created_at") or ""),
            "row_count": artifact.get("row_count"),
            "column_count": artifact.get("column_count"),
            "page_count": artifact.get("page_count") or preview.get("page_count"),
            "file_count": artifact.get("file_count") or preview.get("file_count"),
            "download_url": f"/api/artifacts/{artifact_id}/download",
            "preview": preview,
        }.items()
        if value is not None
    }


def register_file(
    owner: str,
    source_path: str | Path,
    *,
    filename: str = "",
    session_id: str = "",
    extra: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """Copy one generated file into the owner-scoped artifact store."""
    source = Path(source_path)
    if not source.is_file():
        raise ValueError("artifact source does not exist")
    size = source.stat().st_size
    if size <= 0 or size > _MAX_ARTIFACT_BYTES:
        raise ValueError("artifact size is outside the allowed range")

    safe_name = _safe_filename(filename or source.name)
    extension = Path(safe_name).suffix.lower()
    if not extension:
        extension = source.suffix.lower()
        safe_name = f"{safe_name}{extension}"
    if not re.fullmatch(r"\.[a-z0-9]{1,12}", extension):
        raise ValueError("artifact extension is invalid")

    artifact_id = uuid.uuid4().hex
    owner_root = _owner_root(owner)
    output_path = owner_root / f"{artifact_id}{extension}"
    temp_path = owner_root / f".{artifact_id}{extension}.tmp"
    shutil.copyfile(source, temp_path)
    temp_path.replace(output_path)
    _chmod_file(output_path)

    preview = _build_preview(output_path, owner_root, artifact_id)
    manifest = {
        "schema_version": 1,
        "id": artifact_id,
        "owner": owner,
        "session_id": str(session_id or "")[:128],
        "filename": safe_name,
        "extension": extension.lstrip("."),
        "mime": _mime_for(safe_name),
        "bytes": output_path.stat().st_size,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "preview": preview,
    }
    for key, value in dict(extra or {}).items():
        if key in {"row_count", "column_count", "page_count", "file_count"}:
            manifest[key] = max(0, int(value or 0))
    _write_manifest(owner_root, artifact_id, manifest)
    public = public_artifact(manifest)
    public["markdown_link"] = f"[下载 {safe_name}]({public['download_url']})"
    return public


def create_xlsx(
    owner: str,
    title: str,
    columns: Iterable[Any],
    rows: Iterable[Dict[str, Any]],
    *,
    session_id: str = "",
) -> Dict[str, Any]:
    """Create a styled XLSX and register it as a generic artifact."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError as exc:
        raise RuntimeError("Excel generation requires openpyxl") from exc

    normalized_columns = _normalize_columns(columns)
    normalized_rows = [row for row in list(rows or [])[:_MAX_ROWS] if isinstance(row, dict)]
    filename = _xlsx_filename(title)
    with tempfile.TemporaryDirectory(prefix="tl-agent-xlsx-") as temp_dir:
        output_path = Path(temp_dir) / filename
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
        workbook.save(output_path)
        workbook.close()
        return register_file(
            owner,
            output_path,
            filename=filename,
            session_id=session_id,
            extra={"row_count": len(normalized_rows), "column_count": len(normalized_columns)},
        )


def create_csv(
    owner: str,
    title: str,
    columns: Iterable[Any],
    rows: Iterable[Dict[str, Any]],
    *,
    session_id: str = "",
) -> Dict[str, Any]:
    """Create an Excel-compatible UTF-8 CSV and register it."""
    normalized_columns = _normalize_columns(columns)
    normalized_rows = [row for row in list(rows or [])[:_MAX_ROWS] if isinstance(row, dict)]
    filename = _safe_filename(title, "data")
    if not filename.lower().endswith(".csv"):
        filename = f"{filename}.csv"
    with tempfile.TemporaryDirectory(prefix="tl-agent-csv-") as temp_dir:
        output_path = Path(temp_dir) / filename
        with output_path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow([item["label"] for item in normalized_columns])
            for row in normalized_rows:
                writer.writerow([_cell_value(row.get(item["key"])) for item in normalized_columns])
        return register_file(
            owner,
            output_path,
            filename=filename,
            session_id=session_id,
            extra={"row_count": len(normalized_rows), "column_count": len(normalized_columns)},
        )


def create_text(
    owner: str,
    title: str,
    content: str,
    *,
    extension: str = "txt",
    session_id: str = "",
) -> Dict[str, Any]:
    """Create and register a bounded UTF-8 text, Markdown, or JSON file."""
    extension = str(extension or "txt").lower().lstrip(".")
    if extension not in {"txt", "md", "json"}:
        raise ValueError("unsupported text artifact extension")
    text = str(content or "")[:_MAX_CONTENT_LENGTH]
    if extension == "json":
        loaded = json.loads(text)
        text = json.dumps(loaded, ensure_ascii=False, indent=2)
    filename = _safe_filename(title, "document")
    if not filename.lower().endswith(f".{extension}"):
        filename = f"{filename}.{extension}"
    with tempfile.TemporaryDirectory(prefix="tl-agent-text-") as temp_dir:
        output_path = Path(temp_dir) / filename
        output_path.write_text(text, encoding="utf-8")
        return register_file(owner, output_path, filename=filename, session_id=session_id)


def create_html(
    owner: str,
    title: str,
    content: str,
    *,
    filename: str = "",
    session_id: str = "",
) -> Dict[str, Any]:
    """Create a self-contained static HTML download without enabling inline preview."""
    source = str(content or "")
    if len(source.encode("utf-8")) > _MAX_CONTENT_LENGTH:
        raise ValueError("HTML content exceeds the 1 MB limit")
    safe_name = _safe_filename(filename or title, "page")
    if not safe_name.lower().endswith(".html"):
        safe_name = f"{safe_name}.html"
    document_title = Path(safe_name).stem or str(title or "TL-Agent 页面")
    parser = _StaticHTMLNormalizer(document_title)
    try:
        parser.feed(source)
        normalized = parser.normalized()
    except (UnicodeError, ValueError) as exc:
        raise ValueError(f"invalid static HTML: {exc}") from exc
    if len(normalized.encode("utf-8")) > _MAX_CONTENT_LENGTH:
        raise ValueError("normalized HTML exceeds the 1 MB limit")

    with tempfile.TemporaryDirectory(prefix="tl-agent-html-") as temp_dir:
        output_path = Path(temp_dir) / safe_name
        output_path.write_text(normalized, encoding="utf-8")
        return register_file(owner, output_path, filename=safe_name, session_id=session_id)


def _write_docx(path: Path, title: str, content: str) -> None:
    try:
        from docx import Document
        from docx.shared import Pt
    except ImportError as exc:
        raise RuntimeError("Word generation requires python-docx") from exc

    document = Document()
    normal = document.styles["Normal"]
    normal.font.name = "Noto Sans CJK SC"
    normal.font.size = Pt(11)
    if title:
        document.add_heading(str(title)[:200], level=0)
    for raw_line in str(content or "")[:_MAX_CONTENT_LENGTH].splitlines():
        line = raw_line.rstrip()
        if not line:
            document.add_paragraph()
        elif line.startswith("### "):
            document.add_heading(line[4:], level=3)
        elif line.startswith("## "):
            document.add_heading(line[3:], level=2)
        elif line.startswith("# "):
            document.add_heading(line[2:], level=1)
        elif line.startswith(("- ", "* ")):
            document.add_paragraph(line[2:], style="List Bullet")
        else:
            document.add_paragraph(line)
    document.save(path)


def create_docx(
    owner: str,
    title: str,
    content: str,
    *,
    filename: str = "",
    session_id: str = "",
) -> Dict[str, Any]:
    """Create a simple structured Word document and register it."""
    safe_name = _safe_filename(filename or title, "document")
    if not safe_name.lower().endswith(".docx"):
        safe_name = f"{safe_name}.docx"
    with tempfile.TemporaryDirectory(prefix="tl-agent-docx-") as temp_dir:
        output_path = Path(temp_dir) / safe_name
        _write_docx(output_path, title, content)
        return register_file(owner, output_path, filename=safe_name, session_id=session_id)


def create_pptx(
    owner: str,
    title: str,
    slides: Iterable[Dict[str, Any]],
    *,
    filename: str = "",
    session_id: str = "",
) -> Dict[str, Any]:
    """Create a structured presentation and register it."""
    try:
        from pptx import Presentation
        from pptx.util import Pt
    except ImportError as exc:
        raise RuntimeError("Presentation generation requires python-pptx") from exc

    normalized_slides = [item for item in list(slides or [])[:_MAX_SLIDES] if isinstance(item, dict)]
    if not normalized_slides:
        normalized_slides = [{"title": title or "演示文稿", "bullets": []}]
    safe_name = _safe_filename(filename or title, "presentation")
    if not safe_name.lower().endswith(".pptx"):
        safe_name = f"{safe_name}.pptx"
    with tempfile.TemporaryDirectory(prefix="tl-agent-pptx-") as temp_dir:
        output_path = Path(temp_dir) / safe_name
        presentation = Presentation()
        for item in normalized_slides:
            slide = presentation.slides.add_slide(presentation.slide_layouts[1])
            slide.shapes.title.text = str(item.get("title") or title or "")[:300]
            body = slide.placeholders[1].text_frame
            body.clear()
            bullets = item.get("bullets") if isinstance(item.get("bullets"), list) else []
            for index, value in enumerate(bullets[:_MAX_BULLETS_PER_SLIDE]):
                paragraph = body.paragraphs[0] if index == 0 else body.add_paragraph()
                paragraph.text = str(value)[:2_000]
                paragraph.level = 0
                for run in paragraph.runs:
                    run.font.name = "Noto Sans CJK SC"
                    run.font.size = Pt(22)
        presentation.save(output_path)
        return register_file(
            owner,
            output_path,
            filename=safe_name,
            session_id=session_id,
            extra={"page_count": len(normalized_slides)},
        )


def create_pdf(
    owner: str,
    title: str,
    content: str,
    *,
    filename: str = "",
    session_id: str = "",
) -> Dict[str, Any]:
    """Create a PDF through the same LibreOffice path used for previews."""
    safe_name = _safe_filename(filename or title, "document")
    if not safe_name.lower().endswith(".pdf"):
        safe_name = f"{Path(safe_name).stem}.pdf"
    with tempfile.TemporaryDirectory(prefix="tl-agent-pdf-") as temp_dir:
        temp_root = Path(temp_dir)
        source = temp_root / f"{Path(safe_name).stem}.docx"
        output_path = temp_root / safe_name
        _write_docx(source, title, content)
        if not _convert_office_to_pdf(source, output_path):
            raise RuntimeError("PDF generation requires a working LibreOffice installation")
        return register_file(owner, output_path, filename=safe_name, session_id=session_id)


def get_artifact(owner: str, artifact_id: str) -> Dict[str, Any] | None:
    """Resolve an artifact only within the authenticated owner's directory."""
    if not _ARTIFACT_ID_RE.fullmatch(str(artifact_id or "")):
        return None
    try:
        owner_root = _owner_root(owner).resolve()
        manifest_path = (owner_root / f"{artifact_id}.json").resolve()
        manifest_path.relative_to(owner_root)
        if not manifest_path.is_file():
            return None
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("owner") != owner:
            return None
        extension = str(manifest.get("extension") or Path(str(manifest.get("filename") or "")).suffix.lstrip(".")).lower()
        if not re.fullmatch(r"[a-z0-9]{1,12}", extension):
            return None
        output_path = (owner_root / f"{artifact_id}.{extension}").resolve()
        output_path.relative_to(owner_root)
        if not output_path.is_file():
            return None
        preview_file = str((manifest.get("preview") or {}).get("preview_file") or "")
        preview_path = None
        if preview_file:
            preview_path = (owner_root / preview_file).resolve()
            preview_path.relative_to(owner_root)
            if not preview_path.is_file():
                preview_path = None
        return {**manifest, "path": output_path, "preview_path": preview_path}
    except (OSError, ValueError, json.JSONDecodeError):
        return None


def delete_artifact(owner: str, artifact_id: str) -> bool:
    """Delete one owned artifact, its preview and manifest."""
    artifact = get_artifact(owner, artifact_id)
    if artifact is None:
        return False
    owner_root = _owner_root(owner).resolve()
    targets = [
        Path(artifact["path"]).resolve(),
        (owner_root / f"{artifact_id}.json").resolve(),
    ]
    preview_path = artifact.get("preview_path")
    if preview_path:
        targets.append(Path(preview_path).resolve())
    deleted = False
    for target in targets:
        target.relative_to(owner_root)
        try:
            target.unlink()
            deleted = True
        except FileNotFoundError:
            continue
    return deleted


def bundle_artifacts(
    owner: str,
    artifacts: Iterable[Dict[str, Any]],
    *,
    title: str = "任务文件",
    session_id: str = "",
) -> Dict[str, Any]:
    """Bundle owned artifacts into one ZIP with a UTF-8 file manifest."""
    owned = []
    seen = set()
    for item in artifacts:
        artifact_id = str((item or {}).get("id") or "")
        if artifact_id in seen:
            continue
        artifact = get_artifact(owner, artifact_id)
        if artifact is not None:
            seen.add(artifact_id)
            owned.append(artifact)
    if not owned:
        raise ValueError("no owned artifacts to bundle")

    filename = _safe_filename(title, "任务文件")
    if not filename.lower().endswith(".zip"):
        filename = f"{filename}.zip"
    with tempfile.TemporaryDirectory(prefix="tl-agent-bundle-") as temp_dir:
        zip_path = Path(temp_dir) / filename
        used_names = set()
        manifest_lines = ["TL-Agent 文件清单", ""]
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for item in owned:
                original_name = _safe_filename(str(item.get("filename") or "file"))
                candidate = original_name
                index = 2
                while candidate.lower() in used_names:
                    suffix = Path(original_name).suffix
                    candidate = f"{Path(original_name).stem}-{index}{suffix}"
                    index += 1
                used_names.add(candidate.lower())
                archive.write(item["path"], arcname=candidate)
                manifest_lines.append(f"{candidate}\t{int(item.get('bytes') or 0)} bytes")
            archive.writestr("文件清单.txt", "\n".join(manifest_lines).encode("utf-8"))
        return register_file(
            owner,
            zip_path,
            filename=filename,
            session_id=session_id,
            extra={"file_count": len(owned)},
        )


def finalize_artifacts(
    owner: str,
    artifacts: Iterable[Dict[str, Any]],
    *,
    title: str = "任务文件",
    session_id: str = "",
) -> List[Dict[str, Any]]:
    """Return up to six cards, or one ZIP card when a run produced more."""
    valid = []
    seen = set()
    for item in artifacts:
        artifact_id = str((item or {}).get("id") or "")
        if artifact_id in seen:
            continue
        owned = get_artifact(owner, artifact_id)
        if owned is None:
            continue
        seen.add(artifact_id)
        valid.append(public_artifact(owned))
    if len(valid) <= _CARD_LIMIT:
        return valid
    return [bundle_artifacts(owner, valid, title=title, session_id=session_id)]
