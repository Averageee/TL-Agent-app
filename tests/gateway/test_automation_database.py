import json

import pytest

from gateway import automation_database
from gateway.automation_database import (
    AutomationDatabaseError,
    normalize_database_scopes,
    prepare_job_database_binding,
    scopes_are_subset,
)
from gateway.db_scope_guard import (
    database_run_failure,
    record_database_tool_result,
    validate_database_tool_call,
)
from gateway.session_context import clear_session_vars, set_session_vars


def _scope(profile_id="primary", table="daily_metrics"):
    return [{
        "profile_id": profile_id,
        "tables": [{"database": "water", "schema": "public", "table": table}],
    }]


def test_scope_normalization_is_explicit_and_deduplicated():
    scopes = normalize_database_scopes([
        {"profileId": "primary", "tables": [
            {"database_name": "water", "schema_name": "public", "table_name": "daily_metrics"},
            {"database": "water", "schema": "public", "table": "daily_metrics"},
            {"database": "water", "schema": "public", "table": ""},
        ]},
    ])

    assert scopes == _scope()
    assert scopes_are_subset(scopes, scopes)
    assert not scopes_are_subset(_scope(table="future_table"), scopes)


def test_prepare_binding_rechecks_current_user_grant(tmp_path, monkeypatch):
    (tmp_path / "web_users.json").write_text(json.dumps([{
        "employee_id": "u1001",
        "automation_database_scopes": _scope(),
    }]), encoding="utf-8")
    (tmp_path / "web_database_profiles.json").write_text(json.dumps([{
        "id": "primary", "label": "生产库", "type": "postgres",
    }]), encoding="utf-8")
    monkeypatch.setattr(automation_database, "get_hermes_home", lambda: tmp_path)

    binding = prepare_job_database_binding({
        "owner": "u1001",
        "database_scopes": _scope(),
    })

    assert binding is not None
    assert binding.toolsets == ["db-profile-primary"]
    assert binding.profile_types == {"primary": "postgres"}
    assert "10,000" in binding.preamble

    with pytest.raises(AutomationDatabaseError) as exc_info:
        prepare_job_database_binding({
            "owner": "u1001",
            "database_scopes": _scope(table="revoked_table"),
        })
    assert exc_info.value.contract["error_code"] == "automation_database_scope_revoked"
    assert "恢复动作" in exc_info.value.contract["error_message"]


def test_guard_blocks_unlisted_table_and_records_cumulative_row_overflow():
    pytest.importorskip("sqlglot")
    scope = json.dumps({
        "source": "automation",
        "run_id": "run-row-budget",
        "row_limit": 2,
        "profile_types": {"primary": "postgres"},
        "scopes": _scope(),
    }, ensure_ascii=False)
    tokens = set_session_vars(db_scope=scope)
    try:
        denied = validate_database_tool_call(
            "mcp_db_profile_primary_query",
            {"database": "primary", "query": "SELECT * FROM public.secret_table"},
        )
        assert "未被当前运行授权" in denied

        args = {
            "database": "primary",
            "query": "SELECT * FROM public.daily_metrics",
        }
        assert validate_database_tool_call("mcp_db_profile_primary_query", args) is None
        assert "3" in args["query"]

        replacement = record_database_tool_result(
            "mcp_db_profile_primary_query",
            "Results:\n\nid\n1\n2\n3\n\nTotal rows: 3",
        )
        assert "database_row_limit_exceeded" in replacement
        failure = database_run_failure()
        assert failure["error_code"] == "database_row_limit_exceeded"
        assert "原因" in failure["error_message"]
        assert "影响" in failure["error_message"]
        assert "恢复动作" in failure["error_message"]
    finally:
        clear_session_vars(tokens)
