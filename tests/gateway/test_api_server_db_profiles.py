from gateway.platforms.api_server import APIServerAdapter


def test_oracle_profile_uses_freepeak_options_contract():
    connection = {"id": "oracle_test", "type": "oracle"}

    APIServerAdapter._apply_oracle_db_mcp_options(
        connection,
        {"service_name": "FREEPDB1", "sid": "FREE"},
    )

    assert connection["options"] == {
        "service_name": "FREEPDB1",
        "sid": "FREE",
    }
    assert "service_name" not in connection
    assert "sid" not in connection


def test_oracle_schema_query_uses_typed_null_placeholders():
    query = APIServerAdapter._oracle_db_schema_query()

    assert query.count("CAST(NULL AS VARCHAR2(1))") == 2
    assert "'' AS \"column_default\"" not in query
    assert "'' AS \"column_comment\"" not in query
    assert "FROM ALL_TAB_COLUMNS" in query


def test_oracle_schema_null_placeholders_are_normalized():
    assert APIServerAdapter._normalize_oracle_schema_placeholder("NULL") == ""
    assert APIServerAdapter._normalize_oracle_schema_placeholder("value") == "value"


def test_oracle_runtime_guidance_prevents_quoted_lowercase_columns():
    guidance = APIServerAdapter._oracle_runtime_query_guidance()

    assert "WHERE 1 = 0" in guidance
    assert "普通 Oracle 标识符不要加双引号" in guidance
    assert "DATE = DATE '2026-03-31'" in guidance
    assert '不要写成区分大小写的 "date"' in guidance


def test_database_profile_only_exposes_query_to_agents():
    assert APIServerAdapter._db_profile_mcp_tool_policy() == {
        "include": ["query"],
        "resources": False,
        "prompts": False,
    }
