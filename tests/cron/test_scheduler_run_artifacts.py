"""Focused contracts for persisted automation run artifacts."""

import json
from unittest.mock import MagicMock, patch

from cron.scheduler import CronRunResult, run_job, tick


def test_run_job_captures_owned_source_artifacts(tmp_path):
    job = {
        "id": "artifact-job",
        "name": "artifact test",
        "prompt": "create a file",
        "owner": "u1001",
    }
    fake_db = MagicMock()

    class FakeAgent:
        def __init__(self, **kwargs):
            self.callback = kwargs["tool_progress_callback"]

        def run_conversation(self, *_args, **_kwargs):
            self.callback(
                "tool.completed",
                "file_tool",
                result={"artifact": {"id": "artifact-1"}},
            )
            return {"final_response": "created", "completed": True}

        def close(self):
            return None

    artifact = {
        "id": "artifact-1",
        "owner": "u1001",
        "filename": "report.csv",
        "path": str(tmp_path / "report.csv"),
        "bytes": 12,
    }
    public = {
        "id": "artifact-1",
        "filename": "report.csv",
        "download_url": "/api/business-artifacts/artifact-1/download",
        "bytes": 12,
    }

    with patch("cron.scheduler._hermes_home", tmp_path), \
         patch("cron.scheduler._resolve_origin", return_value=None), \
         patch("dotenv.load_dotenv"), \
         patch("hermes_state.SessionDB", return_value=fake_db), \
         patch(
             "hermes_cli.runtime_provider.resolve_runtime_provider",
             return_value={
                 "api_key": "test-key",
                 "base_url": "https://example.invalid/v1",
                 "provider": "openrouter",
                 "api_mode": "chat_completions",
             },
         ), \
         patch("run_agent.AIAgent", FakeAgent), \
         patch("gateway.business_artifacts.get_artifact", return_value=artifact), \
         patch("gateway.business_artifacts.public_artifact", return_value=public):
        result = run_job(job)

    assert result.success is True
    assert result.artifacts == [public]


def test_tick_persists_structured_run_metadata(tmp_path):
    job = {
        "id": "artifact-job",
        "name": "artifact test",
        "prompt": "create a file",
        "deliver": "local",
    }
    output_root = tmp_path / "output"
    output_file = output_root / job["id"] / "2026-08-06_09-07-56.md"
    output_file.parent.mkdir(parents=True)

    def save_output(_job_id, content):
        output_file.write_text(content, encoding="utf-8")
        return output_file

    result = CronRunResult(
        True,
        "# Cron Job: artifact test",
        "created",
        None,
        artifacts=[{"id": "artifact-1", "filename": "report.csv"}],
    )
    with patch("cron.jobs.OUTPUT_DIR", output_root), \
         patch("cron.scheduler._get_lock_paths", return_value=(tmp_path, tmp_path / "tick.lock")), \
         patch("cron.scheduler.get_due_jobs", return_value=[job]), \
         patch("cron.scheduler.advance_next_run"), \
         patch("cron.scheduler.load_config", return_value={}), \
         patch("cron.scheduler.run_job", return_value=result), \
         patch("cron.scheduler.save_job_output", side_effect=save_output), \
         patch("cron.scheduler._deliver_result", return_value=None), \
         patch("cron.scheduler.mark_job_run"):
        assert tick(verbose=False) == 1

    metadata = json.loads(output_file.with_suffix(".run.json").read_text(encoding="utf-8"))
    assert metadata["status"] == "completed"
    assert metadata["prompt"] == "create a file"
    assert metadata["result"] == "created"
    assert metadata["artifacts"] == [{"id": "artifact-1", "filename": "report.csv"}]
