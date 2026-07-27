import importlib.util
import json
import sys
import time
from pathlib import Path


PLUGIN_DIR = Path(__file__).parents[2] / "deploy" / "hermes-home" / "plugins" / "business-systems"


def _load_plugin():
    spec = importlib.util.spec_from_file_location(
        "test_business_discovery_jobs_impl",
        PLUGIN_DIR / "__init__.py",
        submodule_search_locations=[str(PLUGIN_DIR)],
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _wait_for_terminal(jobs, job_id: str):
    deadline = time.time() + 3
    while time.time() < deadline:
        job = jobs.get_job(job_id)
        if job["status"] in {"completed", "partial", "failed", "cancelled"}:
            return job
        time.sleep(0.02)
    raise AssertionError("discovery job did not finish")


def test_discovery_job_persists_secret_free_progress(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    jobs = sys.modules[f"{plugin.__name__}.jobs"]

    def runner(update, _cancelled):
        update(
            phase="validating",
            progress=80,
            message="正在验证",
            metrics={"captured_requests": 4},
        )
        return {
            "status": "completed",
            "source": "playwright-network",
            "operation_count": 3,
            "report": {
                "visited_pages": 2,
                "captured_requests": 4,
                "validated_operations": 3,
                "candidate_ledger": [{
                    "candidate_id": "candidate-1",
                    "source": "network",
                    "method": "GET",
                    "path": "/api/records",
                    "page": "库存管理",
                    "action": "查询",
                    "status": "validated",
                    "reason": "validated_read_only",
                    "operation_id": "listRecords",
                    "response_value": "must-not-persist",
                }],
            },
            "message": "自动发现完成",
        }

    started = jobs.start_job("complex-system", runner)
    completed = _wait_for_terminal(jobs, started["id"])

    assert completed["status"] == "completed"
    assert completed["operation_count"] == 3
    assert completed["report"]["validated_operations"] == 3
    stored = (tmp_path / "business_discovery_jobs.json").read_text(encoding="utf-8")
    assert "playwright-network" in stored
    assert "password" not in stored.lower()
    assert "must-not-persist" not in stored
    assert completed["report"]["candidate_ledger"][0]["reason"] == "validated_read_only"
    assert json.loads(stored)["jobs"][started["id"]]["progress"] == 100


def test_discovery_job_can_be_cancelled_while_queued(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    jobs = sys.modules[f"{plugin.__name__}.jobs"]

    terminal_statuses = []
    jobs._RUN_SLOT.acquire()
    try:
        started = jobs.start_job(
            "cancelled-system",
            lambda _update, _cancelled: {},
            on_terminal=terminal_statuses.append,
        )
        cancelling = jobs.cancel_job(started["id"])
        assert cancelling["status"] == "cancelling"
    finally:
        jobs._RUN_SLOT.release()

    cancelled = _wait_for_terminal(jobs, started["id"])
    assert cancelled["status"] == "cancelled"
    assert terminal_statuses == ["cancelled"]
