"""TL-Agent run observability, alerting, and optional LangSmith export."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import queue
import re
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

logger = logging.getLogger(__name__)

_SENSITIVE_KEY = re.compile(
    r"(?:api[_-]?key|authorization|cookie|credential|password|passwd|secret|session[_-]?key|token)",
    re.IGNORECASE,
)
_TOKEN_COUNTER_KEY = re.compile(r"(?:^|_)(?:tokens?|token_count)$", re.IGNORECASE)
_SECRET_PATTERNS = (
    (re.compile(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), "[REDACTED_AUTH]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"(?i)\b(?:api[_-]?key|password|passwd|secret|token)\s*[:=]\s*[^\s,;]{4,}"), "[REDACTED_SECRET]"),
)
_PII_PATTERNS = (
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[REDACTED_PHONE]"),
    (re.compile(r"(?<!\d)\d{17}[0-9Xx](?!\d)"), "[REDACTED_ID]"),
    (re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b"), "[REDACTED_EMAIL]"),
)
_TERMINAL_STATUSES = {"completed", "failed", "cancelled"}
_ALERT_STATUSES = {"open", "acknowledged", "resolved"}
_ENTRYPOINTS = {"conversation", "run_now", "scheduled"}
_TRACE_DETAIL_MAX_RUNS = 200
_TRACE_DETAIL_MAX_ITEMS = 100
_TRACE_DETAIL_MAX_TEXT = 20_000

DEFAULT_SETTINGS: Dict[str, Any] = {
    "refresh_seconds": 15,
    "cloud_trace_days": 30,
    "run_retention_days": 180,
    "alert_retention_days": 365,
    "error_rate": {"window_seconds": 600, "minimum_runs": 5, "percent": 30},
    "thresholds": {
        "conversation": {"slow_seconds": 300, "no_progress_seconds": 120},
        "run_now": {"slow_seconds": 900, "no_progress_seconds": 300},
        "scheduled": {"slow_seconds": 1800, "no_progress_seconds": 600},
    },
    "projects": {
        "production": "tl-agent-production",
        "staging": "tl-agent-staging",
        "development": "tl-agent-development",
    },
}


def _hermes_home() -> Path:
    from hermes_cli.config import get_hermes_home

    return get_hermes_home()


def _now() -> float:
    return time.time()


def _deep_copy(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False))


def _merge_settings(base: Dict[str, Any], override: Mapping[str, Any]) -> Dict[str, Any]:
    result = _deep_copy(base)
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(result.get(key), dict):
            result[key] = _merge_settings(result[key], value)
        else:
            result[key] = value
    return result


def _bounded_int(value: Any, minimum: int, maximum: int, label: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 必须是整数") from exc
    if not minimum <= number <= maximum:
        raise ValueError(f"{label} 必须在 {minimum} 到 {maximum} 之间")
    return number


def validate_settings(value: Mapping[str, Any]) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("监控设置必须是对象")
    merged = _merge_settings(DEFAULT_SETTINGS, value)
    merged["refresh_seconds"] = _bounded_int(merged.get("refresh_seconds"), 5, 300, "刷新间隔")
    merged["cloud_trace_days"] = _bounded_int(merged.get("cloud_trace_days"), 1, 365, "Cloud Trace 保留天数")
    merged["run_retention_days"] = _bounded_int(merged.get("run_retention_days"), 7, 730, "Run 保留天数")
    merged["alert_retention_days"] = _bounded_int(merged.get("alert_retention_days"), 30, 1825, "告警保留天数")

    error_rate = merged.get("error_rate") or {}
    merged["error_rate"] = {
        "window_seconds": _bounded_int(error_rate.get("window_seconds"), 60, 86400, "错误率窗口"),
        "minimum_runs": _bounded_int(error_rate.get("minimum_runs"), 3, 1000, "错误率最小样本"),
        "percent": _bounded_int(error_rate.get("percent"), 1, 100, "错误率阈值"),
    }
    thresholds = merged.get("thresholds") or {}
    normalized_thresholds: Dict[str, Dict[str, int]] = {}
    for entrypoint in sorted(_ENTRYPOINTS):
        item = thresholds.get(entrypoint) or {}
        normalized_thresholds[entrypoint] = {
            "slow_seconds": _bounded_int(item.get("slow_seconds"), 10, 86400, f"{entrypoint} 慢 Run 阈值"),
            "no_progress_seconds": _bounded_int(item.get("no_progress_seconds"), 10, 86400, f"{entrypoint} 无进展阈值"),
        }
    merged["thresholds"] = normalized_thresholds
    projects = merged.get("projects") or {}
    normalized_projects: Dict[str, str] = {}
    for environment in ("production", "staging", "development"):
        name = str(projects.get(environment) or "").strip()
        if not name or len(name) > 120:
            raise ValueError(f"{environment} Project 名称无效")
        normalized_projects[environment] = name
    merged["projects"] = normalized_projects
    return merged


def redact_trace_value(value: Any, *, depth: int = 0) -> Any:
    """Return JSON-safe trace data with credentials and common PII removed."""
    if depth > 10:
        return "[TRUNCATED_DEPTH]"
    if isinstance(value, Mapping):
        result: Dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= 500:
                result["_truncated"] = "[TRUNCATED_ITEMS]"
                break
            key_text = str(key)
            is_numeric_counter = (
                bool(_TOKEN_COUNTER_KEY.search(key_text))
                and isinstance(item, (int, float))
                and not isinstance(item, bool)
            )
            result[key_text] = (
                "[REDACTED]"
                if _SENSITIVE_KEY.search(key_text) and not is_numeric_counter
                else redact_trace_value(item, depth=depth + 1)
            )
        return result
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        redacted = [redact_trace_value(item, depth=depth + 1) for item in items[:500]]
        if len(items) > 500:
            redacted.append("[TRUNCATED_ITEMS]")
        return redacted
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, bytes):
        text = value.decode("utf-8", errors="replace")
    else:
        text = str(value)
    for pattern, replacement in (*_SECRET_PATTERNS, *_PII_PATTERNS):
        text = pattern.sub(replacement, text)
    if len(text) > 200_000:
        text = f"{text[:200_000]}\n[TRUNCATED {len(text) - 200_000} CHARS]"
    return text


def compact_trace_value(value: Any, *, depth: int = 0) -> Any:
    """Redact Cloud trace data and bound its size for the admin API."""
    if depth == 0:
        value = redact_trace_value(value)
    if depth > 8:
        return "[TRUNCATED_DEPTH]"
    if isinstance(value, Mapping):
        result: Dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= _TRACE_DETAIL_MAX_ITEMS:
                result["_truncated"] = "[TRUNCATED_ITEMS]"
                break
            result[str(key)] = compact_trace_value(item, depth=depth + 1)
        return result
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        result = [compact_trace_value(item, depth=depth + 1) for item in items[:_TRACE_DETAIL_MAX_ITEMS]]
        if len(items) > _TRACE_DETAIL_MAX_ITEMS:
            result.append("[TRUNCATED_ITEMS]")
        return result
    if isinstance(value, str) and len(value) > _TRACE_DETAIL_MAX_TEXT:
        return f"{value[:_TRACE_DETAIL_MAX_TEXT]}\n[TRUNCATED {len(value) - _TRACE_DETAIL_MAX_TEXT} CHARS]"
    return value


def anonymize_user_id(user_id: str) -> str:
    user_id = str(user_id or "").strip()
    if not user_id:
        return "anonymous"
    salt = os.getenv("LANGSMITH_USER_HASH_SALT", "").encode("utf-8")
    if not salt:
        salt = os.getenv("LANGSMITH_API_KEY", "tl-agent-monitoring").encode("utf-8")
    digest = hmac.new(salt, user_id.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"user_{digest[:20]}"


@dataclass
class ToolTrace:
    call_id: str
    name: str
    started_at: float
    inputs: Any
    completed_at: Optional[float] = None
    outputs: Any = None
    error: Optional[str] = None


@dataclass
class TraceSnapshot:
    run_id: str
    trace_id: str
    project_name: str
    entrypoint: str
    name: str
    started_at: float
    completed_at: float
    inputs: Dict[str, Any]
    outputs: Dict[str, Any]
    metadata: Dict[str, Any]
    tags: List[str]
    tools: List[ToolTrace]
    error: Optional[str] = None


class TraceCapture:
    """Thread-safe in-memory trace that is exported only after a run finishes."""

    def __init__(
        self,
        *,
        run_id: str,
        entrypoint: str,
        user_id: str,
        session_id: str,
        model: str,
        inputs: Mapping[str, Any],
        job_id: str = "",
        started_at: Optional[float] = None,
    ) -> None:
        self.run_id = run_id
        self.trace_id = str(uuid.uuid4())
        self.entrypoint = entrypoint if entrypoint in _ENTRYPOINTS else "conversation"
        self.started_at = float(started_at or _now())
        self.user_id = str(user_id or "")
        self.session_id = str(session_id or "")
        self.model = str(model or "")
        self.job_id = str(job_id or "")
        self.inputs = redact_trace_value(dict(inputs))
        self._tools: Dict[str, ToolTrace] = {}
        self._tool_order: List[str] = []
        self._lock = threading.Lock()
        self._last_progress_at = self.started_at

    def tool_started(self, call_id: Any, name: Any, args: Any) -> None:
        try:
            key = str(call_id or uuid.uuid4())
            with self._lock:
                self._tools[key] = ToolTrace(
                    call_id=key,
                    name=str(name or "unknown")[:160],
                    started_at=_now(),
                    inputs=redact_trace_value(args),
                )
                self._tool_order.append(key)
            get_monitoring_store().record_progress(self.run_id, "tool.started", str(name or "unknown"))
        except Exception:
            logger.exception("[observability] failed to record tool start for %s", self.run_id)

    def tool_completed(self, call_id: Any, name: Any, args: Any, result: Any) -> None:
        try:
            key = str(call_id or "")
            result_safe = redact_trace_value(result)
            error = _tool_error(result_safe)
            with self._lock:
                tool = self._tools.get(key)
                if tool is None:
                    tool = ToolTrace(
                        call_id=key or str(uuid.uuid4()),
                        name=str(name or "unknown")[:160],
                        started_at=_now(),
                        inputs=redact_trace_value(args),
                    )
                    self._tools[tool.call_id] = tool
                    self._tool_order.append(tool.call_id)
                tool.completed_at = _now()
                tool.outputs = result_safe
                tool.error = error
            get_monitoring_store().record_progress(
                self.run_id,
                "tool.failed" if error else "tool.completed",
                str(name or "unknown"),
                error=error,
            )
        except Exception:
            logger.exception("[observability] failed to record tool completion for %s", self.run_id)

    def progress(self, event_type: str, tool_name: Any = None, result: Any = None) -> None:
        try:
            now = _now()
            if event_type in {"reasoning.available", "message.delta"} and now - self._last_progress_at >= 5:
                self._last_progress_at = now
                get_monitoring_store().record_progress(self.run_id, event_type, str(tool_name or ""))
            elif event_type == "tool.failed":
                get_monitoring_store().record_progress(
                    self.run_id,
                    event_type,
                    str(tool_name or "unknown"),
                    error=_tool_error(redact_trace_value(result)) or "工具调用失败",
                )
        except Exception:
            logger.exception("[observability] failed to record progress for %s", self.run_id)

    def finish(
        self,
        *,
        status: str,
        result: Any = None,
        usage: Optional[Mapping[str, Any]] = None,
        error_code: str = "",
        error_message: str = "",
        completed_at: Optional[float] = None,
    ) -> None:
        try:
            self._finish(
                status=status,
                result=result,
                usage=usage,
                error_code=error_code,
                error_message=error_message,
                completed_at=completed_at,
            )
        except Exception:
            logger.exception("[observability] failed to finish monitoring run %s", self.run_id)

    def _finish(
        self,
        *,
        status: str,
        result: Any = None,
        usage: Optional[Mapping[str, Any]] = None,
        error_code: str = "",
        error_message: str = "",
        completed_at: Optional[float] = None,
    ) -> None:
        end_at = float(completed_at or _now())
        safe_result = redact_trace_value(result if result is not None else {})
        safe_usage = redact_trace_value(dict(usage or {}))
        error = redact_trace_value(error_message) if error_message else None
        with self._lock:
            tools = [self._tools[key] for key in self._tool_order if key in self._tools]
            for tool in tools:
                if tool.completed_at is None:
                    tool.completed_at = end_at
                    tool.error = tool.error or "Run 在工具完成前结束"
        snapshot = TraceSnapshot(
            run_id=self.run_id,
            trace_id=self.trace_id,
            project_name=_langsmith_project_name(),
            entrypoint=self.entrypoint,
            name=f"TL-Agent {self.entrypoint}",
            started_at=self.started_at,
            completed_at=end_at,
            inputs=self.inputs,
            outputs={"result": safe_result, "usage": safe_usage, "status": status},
            metadata={
                "tl_agent_run_id": self.run_id,
                "session_id": self.session_id,
                "job_id": self.job_id,
                "user_id": anonymize_user_id(self.user_id),
                "model": self.model,
                "entrypoint": self.entrypoint,
                "error_code": str(error_code or ""),
            },
            tags=["tl-agent", self.entrypoint, status],
            tools=tools,
            error=str(error) if error else None,
        )
        get_monitoring_store().record_finished(
            self.run_id,
            status=status,
            completed_at=end_at,
            usage=usage or {},
            error_code=error_code,
            error_message=str(error or ""),
        )
        get_trace_exporter().submit(snapshot)


def _tool_error(result: Any) -> Optional[str]:
    if isinstance(result, Mapping):
        if result.get("success") is False or result.get("ok") is False or result.get("failed") is True:
            return str(result.get("error") or result.get("message") or "工具调用失败")[:1000]
        error = result.get("error")
        if error:
            return str(error)[:1000]
    text = str(result or "")
    if re.search(r"(?i)^(?:error|failed|exception)\s*[:：]", text.strip()):
        return text[:1000]
    return None


def _langsmith_enabled() -> bool:
    enabled = os.getenv("LANGSMITH_TRACING", "").strip().lower() in {"1", "true", "yes", "on"}
    return enabled and bool(os.getenv("LANGSMITH_API_KEY", "").strip())


def _langsmith_project_name() -> str:
    explicit = os.getenv("LANGSMITH_PROJECT", "").strip()
    if explicit:
        return explicit
    environment = os.getenv("TL_AGENT_ENV", "production").strip().lower()
    try:
        settings = get_monitoring_store().get_settings()
        return str((settings.get("projects") or {}).get(environment) or settings["projects"]["production"])
    except Exception:
        logger.exception("[observability] failed to read project settings; using defaults")
        projects = DEFAULT_SETTINGS["projects"]
        return str(projects.get(environment) or projects["production"])


class MonitoringStore:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or (_hermes_home() / "web_observability.sqlite3")
        self._init_lock = threading.Lock()
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        self._ensure_schema()
        conn = sqlite3.connect(str(self.path), timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def _ensure_schema(self) -> None:
        if self._initialized:
            return
        with self._init_lock:
            if self._initialized:
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.path), timeout=10)
            try:
                conn.executescript(
                    """
                    PRAGMA journal_mode=WAL;
                    PRAGMA synchronous=NORMAL;
                    CREATE TABLE IF NOT EXISTS monitoring_runs (
                        run_id TEXT PRIMARY KEY,
                        trace_id TEXT NOT NULL,
                        trace_url TEXT NOT NULL DEFAULT '',
                        entrypoint TEXT NOT NULL,
                        session_id TEXT NOT NULL DEFAULT '',
                        job_id TEXT NOT NULL DEFAULT '',
                        user_id TEXT NOT NULL DEFAULT '',
                        anonymous_user_id TEXT NOT NULL DEFAULT '',
                        model TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL,
                        started_at REAL NOT NULL,
                        completed_at REAL,
                        last_event_at REAL NOT NULL,
                        duration_ms INTEGER NOT NULL DEFAULT 0,
                        input_tokens INTEGER NOT NULL DEFAULT 0,
                        output_tokens INTEGER NOT NULL DEFAULT 0,
                        total_tokens INTEGER NOT NULL DEFAULT 0,
                        tool_count INTEGER NOT NULL DEFAULT 0,
                        error_code TEXT NOT NULL DEFAULT '',
                        error_message TEXT NOT NULL DEFAULT ''
                    );
                    CREATE INDEX IF NOT EXISTS idx_monitoring_runs_started ON monitoring_runs(started_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_monitoring_runs_status ON monitoring_runs(status, started_at DESC);
                    CREATE TABLE IF NOT EXISTS monitoring_alerts (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        fingerprint TEXT NOT NULL,
                        kind TEXT NOT NULL,
                        severity TEXT NOT NULL,
                        status TEXT NOT NULL,
                        title TEXT NOT NULL,
                        detail TEXT NOT NULL DEFAULT '',
                        run_id TEXT NOT NULL DEFAULT '',
                        first_seen_at REAL NOT NULL,
                        last_seen_at REAL NOT NULL,
                        occurrences INTEGER NOT NULL DEFAULT 1,
                        acknowledged_by TEXT NOT NULL DEFAULT '',
                        acknowledged_at REAL,
                        resolved_at REAL
                    );
                    CREATE INDEX IF NOT EXISTS idx_monitoring_alerts_status ON monitoring_alerts(status, last_seen_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_monitoring_alerts_fingerprint ON monitoring_alerts(fingerprint, status);
                    CREATE TABLE IF NOT EXISTS monitoring_settings (
                        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                        value_json TEXT NOT NULL,
                        updated_at REAL NOT NULL,
                        updated_by TEXT NOT NULL DEFAULT ''
                    );
                    """
                )
                conn.commit()
            finally:
                conn.close()
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
            self._initialized = True

    def start_run(
        self,
        *,
        run_id: str,
        trace_id: str,
        entrypoint: str,
        session_id: str,
        job_id: str,
        user_id: str,
        model: str,
        started_at: float,
    ) -> None:
        entrypoint = entrypoint if entrypoint in _ENTRYPOINTS else "conversation"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO monitoring_runs (
                    run_id, trace_id, entrypoint, session_id, job_id, user_id,
                    anonymous_user_id, model, status, started_at, last_event_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    trace_id=excluded.trace_id,
                    status='queued',
                    last_event_at=excluded.last_event_at
                """,
                (
                    run_id,
                    trace_id,
                    entrypoint,
                    session_id,
                    job_id,
                    user_id,
                    anonymize_user_id(user_id),
                    model,
                    started_at,
                    started_at,
                ),
            )

    def record_progress(self, run_id: str, event_type: str, tool_name: str = "", *, error: Optional[str] = None) -> None:
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE monitoring_runs
                SET status=CASE WHEN status='queued' THEN 'running' ELSE status END,
                    last_event_at=?,
                    tool_count=tool_count + CASE WHEN ?='tool.started' THEN 1 ELSE 0 END
                WHERE run_id=?
                """,
                (now, event_type, run_id),
            )
        if event_type == "tool.failed":
            kind = "knowledge_failure" if _is_knowledge_tool(tool_name) else "tool_failure"
            label = "知识库检索异常" if kind == "knowledge_failure" else "工具或 MCP 调用失败"
            self.upsert_alert(
                fingerprint=f"{kind}:{tool_name}",
                kind=kind,
                severity="high",
                title=label,
                detail=f"{tool_name or 'unknown'}：{error or '调用失败'}",
                run_id=run_id,
            )
        elif event_type == "tool.completed":
            kind = "knowledge_failure" if _is_knowledge_tool(tool_name) else "tool_failure"
            self.resolve_alert(f"{kind}:{tool_name}")

    def record_finished(
        self,
        run_id: str,
        *,
        status: str,
        completed_at: float,
        usage: Mapping[str, Any],
        error_code: str,
        error_message: str,
    ) -> None:
        status = status if status in _TERMINAL_STATUSES else "failed"
        with self._connect() as conn:
            row = conn.execute(
                "SELECT entrypoint, started_at FROM monitoring_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if row is None:
                return
            duration_ms = max(0, int((completed_at - float(row["started_at"])) * 1000))
            conn.execute(
                """
                UPDATE monitoring_runs SET
                    status=?, completed_at=?, last_event_at=?, duration_ms=?,
                    input_tokens=?, output_tokens=?, total_tokens=?,
                    error_code=?, error_message=?
                WHERE run_id=?
                """,
                (
                    status,
                    completed_at,
                    completed_at,
                    duration_ms,
                    max(0, int(usage.get("input_tokens") or 0)),
                    max(0, int(usage.get("output_tokens") or 0)),
                    max(0, int(usage.get("total_tokens") or 0)),
                    str(error_code or "")[:120],
                    str(error_message or "")[:2000],
                    run_id,
                ),
            )
        self.resolve_alert(f"stuck:{run_id}")
        if status == "failed":
            self.upsert_alert(
                fingerprint=f"run_failure:{run_id}",
                kind="run_failure",
                severity="high",
                title="Run 执行失败",
                detail=str(error_message or error_code or "运行失败")[:1000],
                run_id=run_id,
            )
        self._evaluate_error_rate(str(row["entrypoint"]))
        threshold = self.get_settings()["thresholds"][str(row["entrypoint"])]["slow_seconds"]
        if duration_ms >= int(threshold) * 1000:
            self.upsert_alert(
                fingerprint=f"slow:{run_id}",
                kind="model_slow",
                severity="medium",
                title="模型调用或 Agent 运行过慢",
                detail=f"{row['entrypoint']} Run 耗时 {duration_ms / 1000:.1f} 秒",
                run_id=run_id,
            )
        self.cleanup()

    def set_trace_url(self, run_id: str, url: str) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE monitoring_runs SET trace_url=? WHERE run_id=?", (str(url or "")[:2000], run_id))

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM monitoring_runs WHERE run_id=?", (str(run_id or ""),)).fetchone()
        return dict(row) if row is not None else None

    def upsert_alert(
        self,
        *,
        fingerprint: str,
        kind: str,
        severity: str,
        title: str,
        detail: str,
        run_id: str = "",
    ) -> None:
        now = _now()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT id FROM monitoring_alerts
                WHERE fingerprint=? AND status IN ('open', 'acknowledged')
                ORDER BY id DESC LIMIT 1
                """,
                (fingerprint,),
            ).fetchone()
            if row:
                conn.execute(
                    """
                    UPDATE monitoring_alerts
                    SET last_seen_at=?, occurrences=occurrences+1, detail=?, run_id=?
                    WHERE id=?
                    """,
                    (now, str(detail or "")[:2000], str(run_id or "")[:160], int(row["id"])),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO monitoring_alerts (
                        fingerprint, kind, severity, status, title, detail, run_id,
                        first_seen_at, last_seen_at
                    ) VALUES (?, ?, ?, 'open', ?, ?, ?, ?, ?)
                    """,
                    (
                        str(fingerprint)[:240],
                        str(kind)[:80],
                        severity if severity in {"low", "medium", "high", "critical"} else "medium",
                        str(title)[:240],
                        str(detail or "")[:2000],
                        str(run_id or "")[:160],
                        now,
                        now,
                    ),
                )

    def resolve_alert(self, fingerprint: str) -> None:
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE monitoring_alerts SET status='resolved', resolved_at=?, last_seen_at=?
                WHERE fingerprint=? AND status IN ('open', 'acknowledged')
                """,
                (now, now, fingerprint),
            )

    def acknowledge_alert(self, alert_id: int, admin_id: str) -> Optional[Dict[str, Any]]:
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE monitoring_alerts
                SET status='acknowledged', acknowledged_by=?, acknowledged_at=?
                WHERE id=? AND status='open'
                """,
                (admin_id, now, alert_id),
            )
            row = conn.execute("SELECT * FROM monitoring_alerts WHERE id=?", (alert_id,)).fetchone()
        return dict(row) if row else None

    def get_settings(self) -> Dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT value_json, updated_at, updated_by FROM monitoring_settings WHERE singleton=1").fetchone()
        if not row:
            result = _deep_copy(DEFAULT_SETTINGS)
            result["updated_at"] = None
            result["updated_by"] = ""
            return result
        try:
            loaded = json.loads(row["value_json"])
            result = validate_settings(loaded)
        except (json.JSONDecodeError, TypeError, ValueError):
            logger.warning("[observability] invalid monitoring settings; using defaults", exc_info=True)
            result = _deep_copy(DEFAULT_SETTINGS)
        result["updated_at"] = row["updated_at"]
        result["updated_by"] = row["updated_by"]
        return result

    def update_settings(self, value: Mapping[str, Any], admin_id: str) -> Dict[str, Any]:
        normalized = validate_settings(value)
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO monitoring_settings(singleton, value_json, updated_at, updated_by)
                VALUES (1, ?, ?, ?)
                ON CONFLICT(singleton) DO UPDATE SET
                    value_json=excluded.value_json,
                    updated_at=excluded.updated_at,
                    updated_by=excluded.updated_by
                """,
                (json.dumps(normalized, ensure_ascii=False), now, admin_id),
            )
        return self.get_settings()

    def sweep_stuck_runs(self) -> None:
        settings = self.get_settings()
        now = _now()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT run_id, entrypoint, last_event_at FROM monitoring_runs WHERE status IN ('queued', 'running')"
            ).fetchall()
        for row in rows:
            entrypoint = str(row["entrypoint"])
            threshold = int(settings["thresholds"][entrypoint]["no_progress_seconds"])
            idle = now - float(row["last_event_at"])
            if idle >= threshold:
                self.upsert_alert(
                    fingerprint=f"stuck:{row['run_id']}",
                    kind="run_stuck",
                    severity="critical",
                    title="Run 长时间无进展",
                    detail=f"{entrypoint} Run 已 {int(idle)} 秒没有新事件",
                    run_id=str(row["run_id"]),
                )

    def _evaluate_error_rate(self, entrypoint: str) -> None:
        settings = self.get_settings()["error_rate"]
        cutoff = _now() - int(settings["window_seconds"])
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed
                FROM monitoring_runs WHERE entrypoint=? AND started_at>=?
                """,
                (entrypoint, cutoff),
            ).fetchone()
        total = int(row["total"] or 0)
        failed = int(row["failed"] or 0)
        fingerprint = f"error_rate:{entrypoint}"
        if total >= int(settings["minimum_runs"]) and failed * 100 >= total * int(settings["percent"]):
            self.upsert_alert(
                fingerprint=fingerprint,
                kind="error_rate",
                severity="critical",
                title="Run 错误率升高",
                detail=f"{entrypoint} 最近窗口失败 {failed}/{total}",
            )
        else:
            self.resolve_alert(fingerprint)

    def summary(self, range_key: str) -> Dict[str, Any]:
        self.sweep_stuck_runs()
        seconds = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400}.get(range_key, 7 * 86400)
        cutoff = _now() - seconds
        with self._connect() as conn:
            rows = [dict(row) for row in conn.execute(
                "SELECT * FROM monitoring_runs WHERE started_at>=? ORDER BY started_at",
                (cutoff,),
            ).fetchall()]
            open_alerts = int(conn.execute(
                "SELECT COUNT(*) FROM monitoring_alerts WHERE status IN ('open', 'acknowledged')"
            ).fetchone()[0])
        durations = sorted(int(row["duration_ms"] or 0) for row in rows if int(row["duration_ms"] or 0) > 0)
        p95 = durations[min(len(durations) - 1, max(0, int(len(durations) * 0.95)))] if durations else 0
        total = len(rows)
        completed = sum(row["status"] == "completed" for row in rows)
        failed = sum(row["status"] == "failed" for row in rows)
        running = sum(row["status"] in {"queued", "running"} for row in rows)
        bucket_count = 12 if range_key == "24h" else (7 if range_key == "7d" else 10)
        bucket_seconds = seconds / bucket_count
        buckets = [{"started_at": 0, "completed": 0, "failed": 0} for _ in range(bucket_count)]
        for row in rows:
            index = min(bucket_count - 1, max(0, int((float(row["started_at"]) - cutoff) // bucket_seconds)))
            buckets[index]["started_at"] += 1
            if row["status"] == "completed":
                buckets[index]["completed"] += 1
            elif row["status"] == "failed":
                buckets[index]["failed"] += 1
        points = []
        for index, bucket in enumerate(buckets):
            timestamp = cutoff + (index + 1) * bucket_seconds
            label_format = "%H:%M" if range_key == "24h" else "%m/%d"
            points.append({"label": datetime.fromtimestamp(timestamp).strftime(label_format), **bucket})
        return {
            "range": range_key if range_key in {"24h", "7d", "30d"} else "7d",
            "total": total,
            "completed": completed,
            "failed": failed,
            "running": running,
            "success_rate": round(completed * 100 / total, 1) if total else 0,
            "p95_duration_ms": p95,
            "total_tokens": sum(int(row["total_tokens"] or 0) for row in rows),
            "open_alerts": open_alerts,
            "points": points,
            "exporter": get_trace_exporter().status(),
        }

    def list_runs(
        self,
        *,
        page: int,
        page_size: int,
        status: str = "",
        entrypoint: str = "",
        search: str = "",
    ) -> Dict[str, Any]:
        self.sweep_stuck_runs()
        clauses: List[str] = []
        params: List[Any] = []
        if status:
            clauses.append("status=?")
            params.append(status)
        if entrypoint:
            clauses.append("entrypoint=?")
            params.append(entrypoint)
        if search:
            clauses.append("(run_id LIKE ? OR user_id LIKE ? OR model LIKE ? OR error_message LIKE ?)")
            needle = f"%{search[:120]}%"
            params.extend([needle, needle, needle, needle])
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        offset = (page - 1) * page_size
        with self._connect() as conn:
            total = int(conn.execute(f"SELECT COUNT(*) FROM monitoring_runs{where}", params).fetchone()[0])
            rows = [dict(row) for row in conn.execute(
                f"SELECT * FROM monitoring_runs{where} ORDER BY started_at DESC LIMIT ? OFFSET ?",
                [*params, page_size, offset],
            ).fetchall()]
        return {"items": rows, "page": page, "page_size": page_size, "total": total}

    def list_alerts(self, *, status: str = "", limit: int = 200) -> List[Dict[str, Any]]:
        self.sweep_stuck_runs()
        clauses = " WHERE status=?" if status in _ALERT_STATUSES else ""
        params: List[Any] = [status] if clauses else []
        with self._connect() as conn:
            return [dict(row) for row in conn.execute(
                f"SELECT * FROM monitoring_alerts{clauses} ORDER BY CASE status WHEN 'open' THEN 0 WHEN 'acknowledged' THEN 1 ELSE 2 END, last_seen_at DESC LIMIT ?",
                [*params, max(1, min(limit, 500))],
            ).fetchall()]

    def cleanup(self) -> None:
        settings = self.get_settings()
        now = _now()
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM monitoring_runs WHERE started_at<? AND status IN ('completed', 'failed', 'cancelled')",
                (now - int(settings["run_retention_days"]) * 86400,),
            )
            conn.execute(
                "DELETE FROM monitoring_alerts WHERE last_seen_at<? AND status='resolved'",
                (now - int(settings["alert_retention_days"]) * 86400,),
            )


def _is_knowledge_tool(name: str) -> bool:
    normalized = str(name or "").lower()
    return any(token in normalized for token in ("knowledge", "kb_", "rag", "retriev"))


class TraceExporter:
    def __init__(self) -> None:
        self._queue: "queue.Queue[TraceSnapshot]" = queue.Queue(maxsize=256)
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._last_success_at: Optional[float] = None
        self._last_error_at: Optional[float] = None
        self._last_error = ""
        self._dropped = 0

    def submit(self, snapshot: TraceSnapshot) -> None:
        if not _langsmith_enabled():
            return
        self._ensure_thread()
        try:
            self._queue.put_nowait(snapshot)
        except queue.Full:
            self._dropped += 1
            self._last_error_at = _now()
            self._last_error = "LangSmith 上传队列已满"
            try:
                get_monitoring_store().upsert_alert(
                    fingerprint="trace_exporter",
                    kind="trace_export",
                    severity="critical",
                    title="LangSmith Trace 上报异常",
                    detail=self._last_error,
                )
            except Exception:
                logger.exception("[observability] failed to persist exporter queue alert")

    def _ensure_thread(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._worker, name="langsmith-export", daemon=True)
            self._thread.start()

    def _worker(self) -> None:
        while True:
            snapshot = self._queue.get()
            try:
                self._export_with_retry(snapshot)
            except Exception:
                logger.exception("[observability] unexpected exporter failure for %s", snapshot.run_id)
            finally:
                self._queue.task_done()

    def _export_with_retry(self, snapshot: TraceSnapshot) -> None:
        last_exc: Optional[Exception] = None
        for attempt in range(3):
            try:
                url = self._export(snapshot)
                self._last_success_at = _now()
                self._last_error = ""
                try:
                    store = get_monitoring_store()
                    store.set_trace_url(snapshot.run_id, url)
                    store.resolve_alert("trace_exporter")
                except Exception:
                    logger.exception("[observability] trace exported but local state update failed")
                return
            except Exception as exc:  # exporter must never affect the agent run
                last_exc = exc
                time.sleep(1 + attempt * 2)
        self._last_error_at = _now()
        self._last_error = f"{type(last_exc).__name__}: {last_exc}"[:500] if last_exc else "Trace 上报失败"
        logger.warning("[observability] LangSmith export failed for %s: %s", snapshot.run_id, self._last_error)
        try:
            get_monitoring_store().upsert_alert(
                fingerprint="trace_exporter",
                kind="trace_export",
                severity="critical",
                title="LangSmith Trace 上报异常",
                detail=self._last_error,
                run_id=snapshot.run_id,
            )
        except Exception:
            logger.exception("[observability] failed to persist exporter error alert")

    @staticmethod
    def _export(snapshot: TraceSnapshot) -> str:
        from langsmith import Client
        from langsmith.run_trees import RunTree

        client = Client(auto_batch_tracing=False)
        root = RunTree(
            name=snapshot.name,
            run_type="chain",
            id=uuid.UUID(snapshot.trace_id),
            inputs=snapshot.inputs,
            start_time=datetime.fromtimestamp(snapshot.started_at, tz=timezone.utc),
            project_name=snapshot.project_name,
            client=client,
            extra={"metadata": snapshot.metadata},
            tags=snapshot.tags,
        )
        root.end(
            outputs=snapshot.outputs,
            error=snapshot.error,
            end_time=datetime.fromtimestamp(snapshot.completed_at, tz=timezone.utc),
        )
        for tool in snapshot.tools:
            child = root.create_child(
                name=tool.name,
                run_type="retriever" if _is_knowledge_tool(tool.name) else "tool",
                run_id=uuid.UUID(tool.call_id) if _is_uuid(tool.call_id) else uuid.uuid4(),
                inputs={"arguments": tool.inputs},
                start_time=datetime.fromtimestamp(tool.started_at, tz=timezone.utc),
                tags=[snapshot.entrypoint, "tool"],
            )
            child.end(
                outputs={"result": tool.outputs},
                error=tool.error,
                end_time=datetime.fromtimestamp(tool.completed_at or snapshot.completed_at, tz=timezone.utc),
            )
        root.post(exclude_child_runs=False)
        return root.get_url()

    def status(self) -> Dict[str, Any]:
        tracing_requested = os.getenv("LANGSMITH_TRACING", "").strip().lower() in {"1", "true", "yes", "on"}
        return {
            "enabled": _langsmith_enabled(),
            "configured": bool(os.getenv("LANGSMITH_API_KEY", "").strip()),
            "tracing_requested": tracing_requested,
            "project": _langsmith_project_name(),
            "queue_size": self._queue.qsize(),
            "queue_capacity": self._queue.maxsize,
            "dropped": self._dropped,
            "last_success_at": self._last_success_at,
            "last_error_at": self._last_error_at,
            "last_error": self._last_error,
        }


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except (TypeError, ValueError, AttributeError):
        return False


_STORE: Optional[MonitoringStore] = None
_STORE_LOCK = threading.Lock()
_EXPORTER: Optional[TraceExporter] = None
_EXPORTER_LOCK = threading.Lock()
_PROJECT_ID_CACHE: Dict[str, tuple[str, float]] = {}
_PROJECT_ID_CACHE_LOCK = threading.Lock()


def get_monitoring_store() -> MonitoringStore:
    global _STORE
    if _STORE is None:
        with _STORE_LOCK:
            if _STORE is None:
                _STORE = MonitoringStore()
    return _STORE


def get_trace_exporter() -> TraceExporter:
    global _EXPORTER
    if _EXPORTER is None:
        with _EXPORTER_LOCK:
            if _EXPORTER is None:
                _EXPORTER = TraceExporter()
    return _EXPORTER


def _trace_timestamp(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _trace_token_count(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _trace_project_id(trace_url: str) -> str:
    match = re.search(r"/projects/p/([0-9a-fA-F-]{36})(?:/|$)", str(trace_url or ""))
    if not match or not _is_uuid(match.group(1)):
        return ""
    return str(uuid.UUID(match.group(1)))


async def _resolve_langsmith_project_id(client: Any, project_name: str, timeout_seconds: float) -> str:
    cached = _PROJECT_ID_CACHE.get(project_name)
    if cached and _now() - cached[1] < 600:
        return cached[0]
    project = await asyncio.wait_for(
        asyncio.to_thread(client.read_project, project_name=project_name),
        timeout=max(0.5, timeout_seconds),
    )
    project_id = str(getattr(project, "id", "") or "")
    if not _is_uuid(project_id):
        raise LookupError("LangSmith Project 不存在")
    project_id = str(uuid.UUID(project_id))
    with _PROJECT_ID_CACHE_LOCK:
        _PROJECT_ID_CACHE[project_name] = (project_id, _now())
    return project_id


def _serialize_langsmith_run(run: Any) -> Dict[str, Any]:
    started_at = _trace_timestamp(getattr(run, "start_time", None))
    completed_at = _trace_timestamp(getattr(run, "end_time", None))
    latency = getattr(run, "latency_seconds", None)
    try:
        duration_ms = max(0, int(float(latency) * 1000)) if latency is not None else 0
    except (TypeError, ValueError):
        duration_ms = 0
    if not duration_ms and started_at is not None and completed_at is not None:
        duration_ms = max(0, int((completed_at - started_at) * 1000))
    parents = list(getattr(run, "parent_run_ids", None) or [])
    parent_id = str(parents[-1]) if parents else str(getattr(run, "parent_run_id", "") or "")
    tags = [str(item)[:120] for item in list(getattr(run, "tags", None) or [])[:50]]
    status = getattr(run, "status", "")
    status = str(getattr(status, "value", status) or "")
    outputs = compact_trace_value(getattr(run, "outputs", None))
    usage = outputs.get("usage") if isinstance(outputs, Mapping) and isinstance(outputs.get("usage"), Mapping) else {}
    input_tokens = _trace_token_count(
        getattr(run, "prompt_tokens", 0) or usage.get("input_tokens") or usage.get("prompt_tokens")
    )
    output_tokens = _trace_token_count(
        getattr(run, "completion_tokens", 0) or usage.get("output_tokens") or usage.get("completion_tokens")
    )
    total_tokens = _trace_token_count(getattr(run, "total_tokens", 0) or usage.get("total_tokens"))
    if not total_tokens:
        total_tokens = input_tokens + output_tokens
    return {
        "id": str(getattr(run, "id", "") or ""),
        "parent_run_id": parent_id,
        "name": str(getattr(run, "name", "") or "Run")[:200],
        "run_type": str(getattr(run, "run_type", "") or "chain")[:80],
        "status": status[:80],
        "started_at": started_at,
        "completed_at": completed_at,
        "duration_ms": duration_ms,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "inputs": compact_trace_value(getattr(run, "inputs", None)),
        "outputs": outputs,
        "error": compact_trace_value(getattr(run, "error", None)),
        "tags": tags,
        "is_root": bool(getattr(run, "is_root", False)),
        "dotted_order": str(getattr(run, "dotted_order", "") or "")[:2000],
    }


def _add_trace_depth(nodes: List[Dict[str, Any]]) -> None:
    node_map = {node["id"]: node for node in nodes if node.get("id")}
    for node in nodes:
        depth = 0
        parent_id = node.get("parent_run_id")
        visited = set()
        while parent_id and parent_id in node_map and parent_id not in visited and depth < 20:
            visited.add(parent_id)
            depth += 1
            parent_id = node_map[parent_id].get("parent_run_id")
        node["depth"] = depth


def _apply_local_root_usage(nodes: List[Dict[str, Any]], local_run: Mapping[str, Any]) -> None:
    if not nodes:
        return
    root = next((node for node in nodes if node.get("is_root")), nodes[0])
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        if not _trace_token_count(root.get(key)):
            root[key] = _trace_token_count(local_run.get(key))
    if not _trace_token_count(root.get("total_tokens")):
        root["total_tokens"] = _trace_token_count(root.get("input_tokens")) + _trace_token_count(root.get("output_tokens"))


async def fetch_langsmith_trace(local_run: Mapping[str, Any], *, timeout_seconds: float = 8.0) -> Dict[str, Any]:
    """Read one exported trace from LangSmith without exposing credentials."""
    if not os.getenv("LANGSMITH_API_KEY", "").strip():
        raise RuntimeError("LangSmith API Key 未配置")
    trace_id = str(local_run.get("trace_id") or "")
    if not _is_uuid(trace_id):
        raise LookupError("Trace ID 无效")

    from langsmith import Client

    started = time.monotonic()
    client = Client(auto_batch_tracing=False, timeout_ms=max(1000, int(timeout_seconds * 1000)))
    project_name = _langsmith_project_name()
    project_id = _trace_project_id(str(local_run.get("trace_url") or ""))
    if not project_id:
        project_id = await _resolve_langsmith_project_id(client, project_name, min(3.0, timeout_seconds))
    remaining = max(0.5, timeout_seconds - (time.monotonic() - started))
    fields = [
        "ID", "NAME", "RUN_TYPE", "STATUS", "START_TIME", "END_TIME", "LATENCY_SECONDS",
        "ERROR", "INPUTS", "OUTPUTS", "PARENT_RUN_IDS", "TRACE_ID", "DOTTED_ORDER",
        "IS_ROOT", "TOTAL_TOKENS", "PROMPT_TOKENS", "COMPLETION_TOKENS", "TAGS",
    ]
    nodes: List[Dict[str, Any]] = []
    truncated = False
    async for run in client.runs.query(
        project_ids=[project_id],
        trace_id=trace_id,
        selects=fields,
        page_size=100,
        timeout=remaining,
    ):
        if len(nodes) >= _TRACE_DETAIL_MAX_RUNS:
            truncated = True
            break
        nodes.append(_serialize_langsmith_run(run))
    if not nodes:
        raise LookupError("LangSmith Trace 不存在或已过期")
    nodes.sort(key=lambda item: (item.get("dotted_order") or "", item.get("started_at") or 0))
    _add_trace_depth(nodes)
    _apply_local_root_usage(nodes, local_run)
    return {
        "run_id": str(local_run.get("run_id") or ""),
        "trace_id": trace_id,
        "trace_url": str(local_run.get("trace_url") or ""),
        "project": project_name,
        "nodes": nodes,
        "truncated": truncated,
    }


def start_observed_run(
    *,
    run_id: str,
    entrypoint: str,
    user_id: str,
    session_id: str,
    model: str,
    inputs: Mapping[str, Any],
    job_id: str = "",
    started_at: Optional[float] = None,
) -> TraceCapture:
    capture = TraceCapture(
        run_id=run_id,
        entrypoint=entrypoint,
        user_id=user_id,
        session_id=session_id,
        model=model,
        inputs=inputs,
        job_id=job_id,
        started_at=started_at,
    )
    try:
        get_monitoring_store().start_run(
            run_id=run_id,
            trace_id=capture.trace_id,
            entrypoint=capture.entrypoint,
            session_id=session_id,
            job_id=job_id,
            user_id=user_id,
            model=model,
            started_at=capture.started_at,
        )
    except Exception:
        logger.exception("[observability] failed to start monitoring run %s", run_id)
    return capture
