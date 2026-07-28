"""Session-scoped search over files uploaded through the web conversation UI."""

import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict

from agent.redact import redact_sensitive_text
from gateway.session_context import get_session_env
from tools.registry import registry, tool_error


def _attachment_root() -> Path | None:
    raw = get_session_env("HERMES_SESSION_ATTACHMENT_ROOT", "").strip()
    if not raw:
        return None
    root = Path(raw).resolve()
    return root if root.is_dir() else None


def check_attachment_search_requirements() -> bool:
    root = _attachment_root()
    return bool(root and (root / "manifest.json").is_file())


def _fts_query(query: str) -> str:
    terms = re.findall(r"[\w\u3400-\u9fff]+", query, flags=re.UNICODE)
    return " OR ".join(f'"{term.replace(chr(34), chr(34) * 2)}"' for term in terms[:20])


def attachment_search(query: str, limit: int = 10) -> Dict[str, Any]:
    root = _attachment_root()
    if not root:
        return tool_error("No attachments are available in the current conversation.")
    query = str(query or "").strip()
    if not query:
        return tool_error("query is required")
    limit = max(1, min(int(limit or 10), 50))
    db_path = root / "attachments.sqlite"
    manifest_path = root / "manifest.json"
    if not db_path.is_file() or not manifest_path.is_file():
        return {"query": query, "count": 0, "results": []}

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        items = {str(item.get("id")): item for item in manifest.get("items", []) if isinstance(item, dict)}
        expression = _fts_query(query)
        if not expression:
            return tool_error("query must contain searchable words")
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
            rows = conn.execute(
                "SELECT attachment_id, name, snippet(attachment_fts, 2, '[', ']', ' … ', 24), bm25(attachment_fts) "
                "FROM attachment_fts WHERE attachment_fts MATCH ? ORDER BY bm25(attachment_fts) LIMIT ?",
                (expression, limit),
            ).fetchall()
        results = []
        for attachment_id, name, snippet, _rank in rows:
            item = items.get(str(attachment_id), {})
            results.append({
                "attachment_id": attachment_id,
                "name": name,
                "kind": item.get("kind", "document"),
                "size": item.get("size", 0),
                "snippet": redact_sensitive_text(snippet or "", force=True),
            })
        return {"query": query, "count": len(results), "results": results}
    except (OSError, ValueError, sqlite3.Error, json.JSONDecodeError) as exc:
        return tool_error(f"Attachment search failed: {exc}")


def attachment_read(attachment_id: str, offset: int = 1, limit: int = 500) -> Dict[str, Any]:
    """Read extracted text for one attachment from the active web run only."""
    root = _attachment_root()
    if not root:
        return tool_error("No attachments are available in the current conversation.")
    attachment_id = str(attachment_id or "").strip().lower()
    if not re.fullmatch(r"[a-f0-9]{16}", attachment_id):
        return tool_error("attachment_id is invalid")
    try:
        offset = max(1, int(offset or 1))
        limit = max(1, min(int(limit or 500), 2000))
    except (TypeError, ValueError):
        return tool_error("offset and limit must be integers")

    manifest_path = root / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        item = next(
            (
                entry for entry in manifest.get("items", [])
                if isinstance(entry, dict) and str(entry.get("id") or "") == attachment_id
            ),
            None,
        )
        if item is None:
            return tool_error("Attachment is not available in the current conversation.")
        if item.get("kind") == "image":
            return tool_error("Image attachments are provided to supported vision models directly.")
        extracted_name = str(item.get("extracted_name") or "").strip()
        if not extracted_name:
            return tool_error("This attachment has no extracted text.")
        text_path = (root / extracted_name).resolve()
        text_path.relative_to(root)
        if not text_path.is_file():
            return tool_error("The extracted attachment text is unavailable.")
        lines = text_path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return tool_error(f"Attachment read failed: {exc}")

    end = min(len(lines), offset - 1 + limit)
    selected = "\n".join(lines[offset - 1:end])
    return {
        "attachment_id": attachment_id,
        "name": str(item.get("name") or attachment_id),
        "content": redact_sensitive_text(selected, force=True),
        "offset": offset,
        "lines_returned": max(0, end - (offset - 1)),
        "total_lines": len(lines),
        "truncated": end < len(lines),
        "next_offset": end + 1 if end < len(lines) else None,
    }


ATTACHMENT_SEARCH_SCHEMA = {
    "name": "attachment_search",
    "description": (
        "Search file names and extracted text across attachments in the current conversation. "
        "Use this before opening files when many attachments were provided."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Words to find in attachment names or contents."},
            "limit": {"type": "integer", "description": "Maximum matches (default 10, max 50).", "default": 10},
        },
        "required": ["query"],
    },
}


ATTACHMENT_READ_SCHEMA = {
    "name": "attachment_read",
    "description": (
        "Read extracted text from one file attached to the current web conversation. "
        "Use the attachment ID supplied by the system; this tool cannot read arbitrary server paths."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "attachment_id": {
                "type": "string",
                "description": "The 16-character attachment ID supplied in the conversation context.",
            },
            "offset": {
                "type": "integer",
                "description": "First extracted-text line to return (1-based).",
                "default": 1,
            },
            "limit": {
                "type": "integer",
                "description": "Maximum lines to return (default 500, max 2000).",
                "default": 500,
            },
        },
        "required": ["attachment_id"],
    },
}


registry.register(
    name="attachment_search",
    toolset="attachments",
    schema=ATTACHMENT_SEARCH_SCHEMA,
    handler=lambda args, **_kw: attachment_search(args.get("query", ""), args.get("limit", 10)),
    check_fn=check_attachment_search_requirements,
    emoji="📎",
)

registry.register(
    name="attachment_read",
    toolset="attachments",
    schema=ATTACHMENT_READ_SCHEMA,
    handler=lambda args, **_kw: attachment_read(
        args.get("attachment_id", ""),
        args.get("offset", 1),
        args.get("limit", 500),
    ),
    check_fn=check_attachment_search_requirements,
    emoji="📄",
    max_result_size_chars=100_000,
)
