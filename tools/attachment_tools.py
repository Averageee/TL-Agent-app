"""Session-scoped search over files uploaded through the web conversation UI."""

import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict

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
            stored = str(item.get("stored_name") or "")
            extracted = str(item.get("extracted_name") or "")
            results.append({
                "attachment_id": attachment_id,
                "name": name,
                "kind": item.get("kind", "document"),
                "size": item.get("size", 0),
                "file_path": str(root / stored) if stored else "",
                "text_path": str(root / extracted) if extracted else "",
                "snippet": snippet or "",
            })
        return {"query": query, "count": len(results), "results": results}
    except (OSError, ValueError, sqlite3.Error, json.JSONDecodeError) as exc:
        return tool_error(f"Attachment search failed: {exc}")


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


registry.register(
    name="attachment_search",
    toolset="attachments",
    schema=ATTACHMENT_SEARCH_SCHEMA,
    handler=lambda args, **_kw: attachment_search(args.get("query", ""), args.get("limit", 10)),
    check_fn=check_attachment_search_requirements,
    emoji="📎",
)
