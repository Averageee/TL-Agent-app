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
