"""Durable, secret-free lifecycle for automatic business discovery jobs."""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict

from hermes_constants import get_hermes_home


logger = logging.getLogger("plugins.business-systems.jobs")
_LOCK = threading.Lock()
_RUN_SLOT = threading.Semaphore(1)
_CANCEL_EVENTS: Dict[str, threading.Event] = {}
_TERMINAL = {"completed", "partial", "failed", "cancelled"}
_ACTIVE = {"queued", "running", "cancelling"}
_MAX_JOBS = 100


class DiscoveryCancelled(RuntimeError):
    """Raised when an administrator stops an automatic discovery job."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _store_path() -> Path:
    return get_hermes_home() / "business_discovery_jobs.json"


def _read_store() -> Dict[str, Dict[str, Any]]:
    path = _store_path()
    try:
        loaded = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, json.JSONDecodeError):
        logger.warning("Could not read business discovery job store", exc_info=True)
        return {}
    jobs = loaded.get("jobs") if isinstance(loaded, dict) else None
    return jobs if isinstance(jobs, dict) else {}


def _write_store(jobs: Dict[str, Dict[str, Any]]) -> None:
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(
        jobs.values(),
        key=lambda item: str(item.get("created_at") or ""),
        reverse=True,
    )[:_MAX_JOBS]
    temp = path.with_suffix(".json.tmp")
    temp.write_text(
        json.dumps({"jobs": {item["id"]: item for item in ordered}}, ensure_ascii=False),
        encoding="utf-8",
    )
    temp.replace(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _sanitize_metrics(value: Any) -> Dict[str, int]:
    if not isinstance(value, dict):
        return {}
    result: Dict[str, int] = {}
    for key, item in list(value.items())[:30]:
        try:
            result[str(key)[:64]] = max(0, int(item))
        except (TypeError, ValueError):
            continue
    return result


def _sanitize_report(value: Any) -> Dict[str, Any]:
    report = value if isinstance(value, dict) else {}
    result: Dict[str, Any] = {
        key: max(0, int(report.get(key) or 0))
        for key in (
            "visited_pages", "captured_requests", "script_candidates",
            "candidate_operations",
            "candidate_count", "rejected_candidates",
            "skipped_unsafe_actions", "validated_operations", "rejected_operations",
            "login_confirmed", "login_requests", "menu_actions", "safe_actions",
            "cross_origin_api_candidates", "trusted_api_origins",
            "mislabeled_json_responses", "rejected_content_types",
        )
    }
    ledger = []
    raw_ledger = [item for item in (report.get("candidate_ledger") or []) if isinstance(item, dict)]
    selected_ledger = [item for item in raw_ledger if item.get("source") != "script"][:160]
    selected_ledger.extend(item for item in raw_ledger if item.get("source") == "script")
    for raw in selected_ledger[:200]:
        if not isinstance(raw, dict):
            continue
        ledger.append({
            key: str(raw.get(key) or "")[:limit]
            for key, limit in {
                "candidate_id": 40,
                "source": 24,
                "method": 12,
                "path": 500,
                "page": 160,
                "action": 120,
                "status": 24,
                "reason": 64,
                "operation_id": 96,
            }.items()
        })
    result["candidate_ledger"] = ledger
    coverage = []
    for raw in (report.get("module_coverage") or [])[:200]:
        if not isinstance(raw, dict):
            continue
        coverage.append({
            key: str(raw.get(key) or "")[:limit]
            for key, limit in {
                "module": 160,
                "route": 500,
                "source": 24,
                "status": 24,
                "reason": 64,
            }.items()
        })
    result["module_coverage"] = coverage
    return result


def _update_job(job_id: str, **changes: Any) -> Dict[str, Any]:
    with _LOCK:
        jobs = _read_store()
        job = dict(jobs.get(job_id) or {})
        if not job:
            raise ValueError("business discovery job not found")
        for key in ("status", "phase", "message", "source", "error"):
            if key in changes:
                job[key] = str(changes[key] or "")[:1000]
        if "progress" in changes:
            try:
                job["progress"] = max(0, min(100, int(changes["progress"])))
            except (TypeError, ValueError):
                pass
        if "metrics" in changes:
            job["metrics"] = _sanitize_metrics(changes["metrics"])
        if "operation_count" in changes:
            job["operation_count"] = max(0, int(changes["operation_count"] or 0))
        if "report" in changes and isinstance(changes["report"], dict):
            job["report"] = _sanitize_report(changes["report"])
        job["updated_at"] = _now()
        if job.get("status") in _TERMINAL:
            job["finished_at"] = job["updated_at"]
        jobs[job_id] = job
        _write_store(jobs)
        return dict(job)


def _recover_interrupted_jobs() -> None:
    with _LOCK:
        jobs = _read_store()
        changed = False
        for job_id, raw in list(jobs.items()):
            job = dict(raw) if isinstance(raw, dict) else {}
            if job.get("status") not in _ACTIVE or job_id in _CANCEL_EVENTS:
                continue
            job.update({
                "status": "failed",
                "phase": "interrupted",
                "error": "发现任务因服务进程重启而中断，请重新发现。",
                "message": "发现任务已中断",
                "updated_at": _now(),
                "finished_at": _now(),
            })
            jobs[job_id] = job
            changed = True
        if changed:
            _write_store(jobs)


def start_job(
    system_id: str,
    runner: Callable[[Callable[..., None], Callable[[], bool]], Dict[str, Any]],
    on_terminal: Callable[[str], None] | None = None,
) -> Dict[str, Any]:
    """Start one bounded worker thread and return its persisted public state."""
    _recover_interrupted_jobs()
    with _LOCK:
        jobs = _read_store()
        active = next((
            item for item in jobs.values()
            if item.get("system_id") == system_id and item.get("status") in _ACTIVE
        ), None)
        if active is not None:
            return dict(active)
        job_id = f"discovery-{uuid.uuid4().hex}"
        job = {
            "id": job_id,
            "system_id": system_id,
            "status": "queued",
            "phase": "queued",
            "progress": 0,
            "message": "等待自动发现",
            "metrics": {},
            "operation_count": 0,
            "source": "",
            "error": "",
            "report": {},
            "created_at": _now(),
            "updated_at": _now(),
            "finished_at": "",
        }
        jobs[job_id] = job
        _write_store(jobs)
        cancel_event = threading.Event()
        _CANCEL_EVENTS[job_id] = cancel_event

    def update(**changes: Any) -> None:
        if cancel_event.is_set():
            raise DiscoveryCancelled("business discovery cancelled")
        _update_job(job_id, **changes)

    def run() -> None:
        acquired = False
        terminal_status = "failed"
        try:
            _RUN_SLOT.acquire()
            acquired = True
            if cancel_event.is_set():
                raise DiscoveryCancelled("business discovery cancelled")
            _update_job(
                job_id,
                status="running",
                phase="authenticating",
                progress=3,
                message="正在建立只读发现会话",
            )
            result = runner(update, cancel_event.is_set)
            terminal_status = str(result.get("status") or "completed")
            if terminal_status not in {"completed", "partial"}:
                terminal_status = "completed"
            _update_job(
                job_id,
                status=terminal_status,
                phase="completed",
                progress=100,
                message=str(result.get("message") or "自动发现完成"),
                source=str(result.get("source") or ""),
                operation_count=result.get("operation_count") or 0,
                report=result.get("report") or {},
            )
        except DiscoveryCancelled:
            terminal_status = "cancelled"
            _update_job(
                job_id,
                status="cancelled",
                phase="cancelled",
                message="自动发现已停止",
                error="",
            )
        except Exception as exc:
            terminal_status = "failed"
            logger.warning(
                "Business discovery job failed system=%s job=%s",
                system_id,
                job_id,
                exc_info=True,
            )
            _update_job(
                job_id,
                status="failed",
                phase="failed",
                message="自动发现失败",
                error=str(exc)[:1000],
            )
        finally:
            if on_terminal is not None:
                try:
                    on_terminal(terminal_status)
                except Exception:
                    logger.error(
                        "Business discovery terminal callback failed system=%s job=%s",
                        system_id,
                        job_id,
                        exc_info=True,
                    )
            _CANCEL_EVENTS.pop(job_id, None)
            if acquired:
                _RUN_SLOT.release()

    threading.Thread(
        target=run,
        name=f"business-discovery-{system_id[:32]}",
        daemon=True,
    ).start()
    return dict(job)


def get_job(job_id: str) -> Dict[str, Any]:
    _recover_interrupted_jobs()
    job = _read_store().get(job_id)
    if not isinstance(job, dict):
        raise ValueError("business discovery job not found")
    return dict(job)


def list_jobs(*, system_id: str = "") -> list[Dict[str, Any]]:
    _recover_interrupted_jobs()
    jobs = [
        dict(item) for item in _read_store().values()
        if isinstance(item, dict) and (not system_id or item.get("system_id") == system_id)
    ]
    jobs.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return jobs[:_MAX_JOBS]


def latest_job(system_id: str) -> Dict[str, Any] | None:
    jobs = list_jobs(system_id=system_id)
    return jobs[0] if jobs else None


def cancel_job(job_id: str) -> Dict[str, Any]:
    job = get_job(job_id)
    if job.get("status") not in _ACTIVE:
        return job
    event = _CANCEL_EVENTS.get(job_id)
    if event is not None:
        event.set()
    return _update_job(
        job_id,
        status="cancelling",
        phase="cancelling",
        message="正在停止自动发现",
    )
