"""Controlled user-scoped file generation for API conversations."""

from __future__ import annotations

from typing import Any, Dict

from gateway.session_context import get_session_env
from tools.registry import registry, tool_error, tool_result


ARTIFACT_CREATE_SCHEMA = {
    "name": "artifact_create",
    "description": (
        "Create a downloadable user file through TL-Agent's controlled artifact store. "
        "MUST be used instead of execute_code, terminal, write_file, or search_files when the user asks to "
        "generate/export an XLSX, CSV, DOCX, PPTX, PDF, HTML, TXT, Markdown, or JSON file. "
        "The tool chooses the safe user-scoped path and returns the artifact metadata used by the file card."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "format": {
                "type": "string",
                "enum": ["xlsx", "csv", "docx", "pptx", "pdf", "html", "txt", "md", "json"],
                "description": "Output file format.",
            },
            "filename": {
                "type": "string",
                "description": "Download filename. The required extension is added when omitted.",
            },
            "title": {
                "type": "string",
                "description": "Document title or fallback filename.",
            },
            "content": {
                "type": "string",
                "description": (
                    "Body for DOCX/PDF/TXT/Markdown, valid JSON text for JSON output, or a self-contained "
                    "static document/fragment for HTML output. HTML may use inline CSS but no scripts or remote resources."
                ),
            },
            "columns": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Ordered column keys for XLSX/CSV. Row objects must use these keys.",
            },
            "rows": {
                "type": "array",
                "items": {"type": "object", "additionalProperties": True},
                "description": "Row objects for XLSX/CSV, limited to 10,000 rows.",
            },
            "slides": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "bullets": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["title"],
                },
                "description": "Slides for PPTX output.",
            },
        },
        "required": ["format", "filename"],
    },
}


def _artifact_create(args: Dict[str, Any], **_kwargs) -> str:
    owner = get_session_env("HERMES_SESSION_USER_ID", "").strip()
    if not owner:
        return tool_error("artifact_create is only available inside an authenticated user session")
    session_id = get_session_env("HERMES_SESSION_ID", "").strip()
    output_format = str(args.get("format") or "").strip().lower()
    filename = str(args.get("filename") or "").strip()
    title = str(args.get("title") or filename).strip()
    content = str(args.get("content") or "")

    try:
        from gateway.business_artifacts import (
            create_csv,
            create_docx,
            create_html,
            create_pdf,
            create_pptx,
            create_text,
            create_xlsx,
        )

        if output_format == "xlsx":
            artifact = create_xlsx(owner, filename or title, args.get("columns") or [], args.get("rows") or [], session_id=session_id)
        elif output_format == "csv":
            artifact = create_csv(owner, filename or title, args.get("columns") or [], args.get("rows") or [], session_id=session_id)
        elif output_format in {"txt", "md", "json"}:
            artifact = create_text(owner, filename or title, content, extension=output_format, session_id=session_id)
        elif output_format == "docx":
            artifact = create_docx(owner, title, content, filename=filename, session_id=session_id)
        elif output_format == "html":
            artifact = create_html(owner, title, content, filename=filename, session_id=session_id)
        elif output_format == "pptx":
            artifact = create_pptx(owner, title, args.get("slides") or [], filename=filename, session_id=session_id)
        elif output_format == "pdf":
            artifact = create_pdf(owner, title, content, filename=filename, session_id=session_id)
        else:
            return tool_error("unsupported artifact format")
    except (ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
        return tool_error(str(exc), success=False)

    return tool_result(
        success=True,
        artifact=artifact,
        message="File created and registered. Use the returned file card; do not search for or recreate the file.",
    )


registry.register(
    name="artifact_create",
    toolset="artifacts",
    schema=ARTIFACT_CREATE_SCHEMA,
    handler=_artifact_create,
    emoji="📎",
    max_result_size_chars=30_000,
)
