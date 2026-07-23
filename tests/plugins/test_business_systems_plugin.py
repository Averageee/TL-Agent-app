import base64
import importlib.util
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from gateway.business_artifacts import get_artifact
from gateway.session_context import clear_session_vars, set_session_vars


PLUGIN_DIR = Path(__file__).parents[2] / "deploy" / "hermes-home" / "plugins" / "business-systems"


def _load_plugin():
    spec = importlib.util.spec_from_file_location(
        "test_business_systems_plugin_impl",
        PLUGIN_DIR / "__init__.py",
        submodule_search_locations=[str(PLUGIN_DIR)],
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _BusinessHandler(BaseHTTPRequestHandler):
    def log_message(self, _format, *_args):
        pass

    def _json(self, body, status=200):
        encoded = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self):
        parsed = urlsplit(self.path)
        if parsed.path == "/openapi.json":
            expected = "Basic " + base64.b64encode(b"basic-user:basic-pass").decode("ascii")
            if self.headers.get("Authorization") != expected:
                self._json({"error": "unauthorized"}, status=401)
                return
            self._json({
                "openapi": "3.0.0",
                "paths": {
                    "/levels/{plant}": {
                        "get": {
                            "operationId": "getPlantLevels",
                            "summary": "Query plant water levels",
                            "parameters": [
                                {"name": "plant", "in": "path", "required": True},
                                {"name": "date", "in": "query", "required": False},
                            ],
                        }
                    }
                },
            })
            return
        if parsed.path.startswith("/levels/"):
            if not self.headers.get("Authorization", "").startswith("Basic "):
                self._json({"error": "unauthorized"}, status=401)
                return
            plant = parsed.path.rsplit("/", 1)[-1]
            date = parse_qs(parsed.query).get("date", [""])[0]
            self._json({
                "payload": {
                    "records": [
                        {"plant": plant, "date": date, "waterLevel": 2.7, "token": "must-redact"}
                    ]
                }
            })
            return
        if parsed.path == "/manual-data":
            if self.headers.get("Authorization") != "Bearer bearer-secret":
                self._json({"error": "unauthorized"}, status=401)
                return
            self._json({"rows": [{"site": "plant-b", "value": 3.2}]})
            return
        if parsed.path == "/asset-data":
            if self.headers.get("X-Lab-API-Key") != "asset-secret":
                self._json({"error": "unauthorized"}, status=401)
                return
            self._json({"result": {"devices": [{"asset": "compressor-a", "utilization": 82.4}]}})
            return
        if parsed.path == "/api/levels":
            if self.headers.get("Authorization") != "Bearer discovered-water-token":
                self._json({"error": "unauthorized"}, status=401)
                return
            query = parse_qs(parsed.query)
            self._json({
                "data": {
                    "series": [{
                        "stationName": "intake",
                        "collectTime": query.get("startTime", [""])[0],
                        "waterLevel": 2.52,
                        "unit": "m",
                    }]
                }
            })
            return
        if parsed.path == "/paged":
            query = parse_qs(parsed.query)
            page = int(query.get("page", ["1"])[0])
            rows = [{"value": index} for index in range(1, 6)]
            start = (page - 1) * 2
            self._json({"data": {"rows": rows[start:start + 2]}, "paging": {"total": len(rows)}})
            return
        self._json({"error": "not found"}, status=404)

    def do_POST(self):
        parsed = urlsplit(self.path)
        if parsed.path == "/api/login":
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            if body != {"username": "water-user", "password": "water-pass"}:
                self._json({"error": "unauthorized"}, status=401)
                return
            self._json({"access_token": "discovered-water-token", "token_type": "bearer"})
            return
        self._json({"error": "not found"}, status=404)


def _call(plugin, **args):
    return json.loads(plugin._handle(args))


def test_tool_schema_exposes_safe_high_level_actions_only():
    plugin = _load_plugin()
    captured = {}

    class _Context:
        def register_tool(self, **kwargs):
            captured.update(kwargs)

    plugin.register(_Context())

    schema = captured["schema"]
    assert schema["name"] == "business_system"
    assert schema["parameters"]["required"] == ["action"]
    assert "register_system" not in schema["parameters"]["properties"]["action"]["enum"]
    assert "register_and_discover" not in schema["parameters"]["properties"]["action"]["enum"]
    assert "auto_query" in schema["parameters"]["properties"]["action"]["enum"]
    assert "run_workflow" in schema["parameters"]["properties"]["action"]["enum"]
    assert "save_workflow" not in schema["parameters"]["properties"]["action"]["enum"]
    assert "password" not in schema["parameters"]["properties"]
    assert "function" not in schema


def test_models_round_trip_without_secret_fields():
    plugin = _load_plugin()
    recipe = plugin.WorkflowRecipe(
        id="cross-system-summary",
        name="Cross-system summary",
        instructions_markdown="# Cross-system summary\n\nReadable instructions.",
        category_id="category-analysis",
        steps=(
            plugin.WorkflowStep(
                system_id="system-a",
                operation_id="listRecords",
                parameter_bindings={"date": "{{date}}"},
                field_mapping={"value": "metric"},
            ),
        ),
        columns=({"key": "metric", "label": "Metric"},),
    )
    profile = plugin.SystemProfile(
        id="system-a",
        name="System A",
        connector_type="rest_json",
        base_url="https://system.internal",
        credential=plugin.CredentialRef("custom:web-business-test", "bearer"),
        operation_catalog=plugin.OperationCatalog(operations=[
            plugin.OperationDefinition("listRecords", "GET", "/records")
        ]),
        workflow_recipes=[recipe],
    )

    stored = profile.to_storage_dict()
    serialized = json.dumps(stored)
    restored = plugin.SystemProfile.from_storage_dict(
        stored,
        default_credential_provider="unused",
    )

    assert "password" not in serialized
    assert restored.workflow_recipes[0].instructions_markdown.startswith("# Cross-system summary")
    assert restored.workflow_recipes[0].category_id == "category-analysis"
    assert "access_token" not in serialized
    assert restored.connector_type == "rest_json"
    assert restored.operation_catalog.get("listRecords").path == "/records"
    assert restored.workflow_recipes[0].steps[0].parameter_bindings == {"date": "{{date}}"}


def test_workflow_categories_are_user_scoped_and_protect_non_empty_categories(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    tokens = set_session_vars(user_id="u1001")
    try:
        initial = _call(plugin, action="list_workflow_categories")
        assert initial == {
            "success": True,
            "categories": [{
                "id": "business-workflow",
                "name": "业务工作流",
                "skill_count": 0,
                "is_default": True,
            }],
            "default_category_id": "business-workflow",
        }

        created = _call(plugin, action="create_workflow_category", name="液位分析")
        category = next(item for item in created["categories"] if item["name"] == "液位分析")
        renamed = _call(
            plugin,
            action="rename_workflow_category",
            category_id=category["id"],
            name="水位分析",
        )
        assert next(item for item in renamed["categories"] if item["id"] == category["id"])["name"] == "水位分析"

        plugin._save_user_workflows("u1001", {
            "workflow-level": plugin.WorkflowRecipe(
                id="workflow-level",
                name="四水厂水位汇总",
                category_id=category["id"],
            ),
        })
        categorized = _call(plugin, action="list_workflow_categories")
        assert next(item for item in categorized["categories"] if item["id"] == category["id"])["skill_count"] == 1
        blocked = _call(plugin, action="delete_workflow_category", category_id=category["id"])
        assert blocked["success"] is False
        assert "1 个技能" in blocked["error"]

        moved = _call(
            plugin,
            action="set_workflow_category",
            workflow_id="workflow-level",
            category_id="business-workflow",
        )
        assert moved["success"] is True
        assert moved["workflow"]["category_id"] == "business-workflow"
    finally:
        clear_session_vars(tokens)

    other_tokens = set_session_vars(user_id="u1002")
    try:
        other = _call(plugin, action="list_workflow_categories")
        assert [item["name"] for item in other["categories"]] == ["业务工作流"]
    finally:
        clear_session_vars(other_tokens)

    tokens = set_session_vars(user_id="u1001")
    try:
        deleted = _call(plugin, action="delete_workflow_category", category_id=category["id"])
        assert deleted["success"] is True
        removed_workflow = _call(plugin, action="delete_workflow", workflow_id="workflow-level")
        assert removed_workflow["success"] is True
        last_category = _call(
            plugin,
            action="delete_workflow_category",
            category_id="business-workflow",
        )
        assert last_category["success"] is False
        assert "至少需要保留" in last_category["error"]
    finally:
        clear_session_vars(tokens)


def test_legacy_profile_migrates_when_saved(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "business_systems.json").write_text(json.dumps({
        "u1001": {
            "legacy-system": {
                "id": "legacy-system",
                "name": "Legacy System",
                "base_url": "https://legacy.internal",
                "auth_type": "none",
                "credential": {
                    "provider": "custom:web-business-other-user",
                    "auth_type": "none",
                },
                "verify_tls": True,
                "timeout_seconds": 20,
                "operations": [{
                    "id": "legacyList",
                    "method": "GET",
                    "path": "/records",
                    "summary": "Legacy list",
                    "parameters": [],
                    "rows_path": "data.rows",
                }],
            }
        }
    }), encoding="utf-8")
    plugin = _load_plugin()
    tokens = set_session_vars(user_id="u1001")
    try:
        listed = _call(plugin, action="list_operations", system_id="legacy-system")
        assert listed["success"] is True
        assert listed["operations"][0]["id"] == "legacyList"

        saved = _call(
            plugin,
            action="register_system",
            system_id="legacy-system",
            name="Legacy System",
            base_url="https://legacy.internal",
            auth_type="none",
        )
        assert saved["success"] is True
    finally:
        clear_session_vars(tokens)

    migrated = json.loads((tmp_path / "business_systems.json").read_text(encoding="utf-8"))
    stored = migrated["u1001"]["legacy-system"]
    assert stored["schema_version"] == 2
    assert stored["connector_type"] == "rest_json"
    assert stored["credential"]["provider"] != "custom:web-business-other-user"
    assert stored["operation_catalog"]["operations"][0]["id"] == "legacyList"
    assert "operations" not in stored


def test_connector_registry_and_path_boundary():
    plugin = _load_plugin()
    profile = plugin.SystemProfile(
        id="system-a",
        name="System A",
        connector_type="rest_json",
        base_url="https://system.internal/api",
        credential=plugin.CredentialRef("custom:web-business-test", "none"),
    )
    connector = plugin.get_connector("rest_json")

    assert isinstance(connector, plugin.BusinessConnector)
    assert plugin.list_connector_types() == ["rest_json"]
    connector.validate_operation_path(profile, "/records")
    with pytest.raises(plugin.ConnectorError, match="traversal"):
        connector.validate_operation_path(profile, "/../admin")
    with pytest.raises(plugin.ConnectorError, match="unsupported"):
        plugin.get_connector("unknown")


def test_atomic_registration_failure_does_not_persist_profile_or_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    credential_writes = []

    def fail_discovery(*_args, **_kwargs):
        raise plugin.ConnectorError("discovery failed")

    monkeypatch.setattr(plugin.get_connector("rest_json"), "discover", fail_discovery)
    monkeypatch.setattr(plugin, "_write_credentials", lambda *_args: credential_writes.append(True))
    tokens = set_session_vars(user_id="u1001")
    try:
        result = _call(
            plugin,
            action="register_and_discover",
            system_id="atomic-failure",
            name="Atomic Failure",
            base_url="https://system.internal",
            auth_type="bearer",
            token="temporary-secret",
        )
        listed = _call(plugin, action="list_systems")
    finally:
        clear_session_vars(tokens)

    assert result == {"success": False, "error": "discovery failed"}
    assert listed == {"success": True, "systems": []}
    assert credential_writes == []
    assert not (tmp_path / "business_systems.json").exists()


def test_rest_connector_paginates_registered_read_operation():
    plugin = _load_plugin()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _BusinessHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        profile = plugin.SystemProfile(
            id="paged-system",
            name="Paged System",
            connector_type="rest_json",
            base_url=f"http://127.0.0.1:{server.server_port}",
            credential=plugin.CredentialRef("custom:web-business-test", "none"),
        )
        operation = plugin.OperationDefinition(
            id="listRows",
            method="GET",
            path="/paged",
            parameters=(
                plugin.OperationParameter("page"),
                plugin.OperationParameter("page_size"),
            ),
            rows_path="data.rows",
        )
        result = plugin.get_connector("rest_json").call(
            profile,
            {},
            operation,
            {"page": 1, "page_size": 2},
        )

        assert result.count == 5
        assert result.data[-1] == {"value": 5}
        assert result.truncated is False
    finally:
        server.shutdown()
        server.server_close()


def test_heterogeneous_system_discovery_query_and_excel(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _BusinessHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    session_tokens = set_session_vars(user_id="u1001", session_id="session-business")
    try:
        atomic = _call(
            plugin,
            action="register_and_discover",
            system_id="atomic-plant",
            name="Atomic Plant",
            base_url=base_url,
            auth_type="basic",
            username="basic-user",
            password="basic-pass",
        )
        assert atomic["success"] is True
        assert atomic["count"] == 1
        assert atomic["operations"][0]["id"] == "getPlantLevels"
        assert "basic-pass" not in json.dumps(atomic)

        first = _call(
            plugin,
            action="register_system",
            system_id="plant-a",
            name="Plant A",
            base_url=base_url,
            auth_type="basic",
            username="basic-user",
            password="basic-pass",
        )
        second = _call(
            plugin,
            action="register_system",
            system_id="plant-b",
            name="Plant B",
            base_url=base_url,
            auth_type="bearer",
            token="bearer-secret",
        )
        third = _call(
            plugin,
            action="register_system",
            system_id="asset-system",
            name="Asset System",
            base_url=base_url,
            auth_type="api_key",
            api_key_header="X-Lab-API-Key",
            api_key="asset-secret",
        )
        assert first["success"] is True
        assert second["success"] is True
        assert third["success"] is True
        assert "basic-pass" not in json.dumps(first)
        assert "bearer-secret" not in json.dumps(second)
        assert "asset-secret" not in json.dumps(third)

        profile_store = (tmp_path / "business_systems.json").read_text(encoding="utf-8")
        assert "basic-pass" not in profile_store
        assert "bearer-secret" not in profile_store
        assert "asset-secret" not in profile_store

        discovered = _call(plugin, action="discover_openapi", system_id="plant-a")
        assert discovered["success"] is True
        assert discovered["count"] == 1
        assert discovered["operations"][0]["id"] == "getPlantLevels"

        automatic = _call(
            plugin,
            action="auto_query",
            system_id="plant-a",
            query="把近七天水位数据以表格形式列举出来",
        )
        assert automatic["success"] is True
        assert automatic["selected_operation"]["id"] == "getPlantLevels"
        assert automatic["resolved_params"]["plant"] == "plant-a"
        assert automatic["data"][0]["waterLevel"] == 2.7
        assert automatic["rows_path"] == "payload.records"

        _call(
            plugin,
            action="save_operation",
            system_id="plant-a",
            operation_id="getPlantLevels",
            path="/levels/{plant}",
            parameter_names=["date"],
            rows_path="payload.records",
        )
        _call(
            plugin,
            action="save_operation",
            system_id="plant-b",
            operation_id="manualLevels",
            path="/manual-data",
            rows_path="rows",
        )
        _call(
            plugin,
            action="save_operation",
            system_id="asset-system",
            operation_id="listAssets",
            path="/asset-data",
            rows_path="result.devices",
        )

        tested = _call(plugin, action="test_connection", system_id="plant-b")
        assert tested == {
            "success": True,
            "system_id": "plant-b",
            "operation_id": "manualLevels",
            "reachable": True,
            "count": 1,
            "rows_path": "rows",
            "fields": ["site", "value"],
        }
        assert "data" not in tested

        result_a = _call(
            plugin,
            action="call_operation",
            system_id="plant-a",
            operation_id="getPlantLevels",
            params={"plant": "plant-a", "date": "2026-07-17"},
        )
        result_b = _call(
            plugin,
            action="call_operation",
            system_id="plant-b",
            operation_id="manualLevels",
        )
        result_c = _call(
            plugin,
            action="call_operation",
            system_id="asset-system",
            operation_id="listAssets",
        )
        assert result_a["data"] == [{
            "plant": "plant-a", "date": "2026-07-17", "waterLevel": 2.7, "token": "***"
        }]
        assert result_a["workflow_step"]["system_id"] == "plant-a"
        assert result_a["workflow_step"]["operation_id"] == "getPlantLevels"
        assert result_a["workflow_step"]["parameter_bindings"]["date"] == "{{date_start}}"
        assert result_b["data"] == [{"site": "plant-b", "value": 3.2}]
        assert result_c["data"] == [{"asset": "compressor-a", "utilization": 82.4}]

        exported = _call(
            plugin,
            action="export_xlsx",
            title="water-level-summary",
            columns=[
                {"key": "plant", "label": "Plant"},
                {"key": "level", "label": "Water Level"},
            ],
            rows=[
                {"plant": "plant-a", "level": 2.7},
                {"plant": "plant-b", "level": 3.2},
                {"plant": "compressor-a", "level": 82.4},
            ],
        )
        assert exported["success"] is True
        artifact = exported["artifact"]
        assert artifact["row_count"] == 3
        assert artifact["download_url"].endswith(f"/{artifact['id']}/download")
        assert get_artifact("u1001", artifact["id"])["path"].is_file()
        assert get_artifact("u1002", artifact["id"]) is None
    finally:
        clear_session_vars(session_tokens)
        server.shutdown()
        server.server_close()


def test_systems_are_isolated_by_web_user(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    first_tokens = set_session_vars(user_id="u1001")
    try:
        created = _call(
            plugin,
            action="register_system",
            system_id="private-system",
            name="Private System",
            base_url="https://system.internal",
            auth_type="none",
        )
        assert created["success"] is True
    finally:
        clear_session_vars(first_tokens)

    second_tokens = set_session_vars(user_id="u1002")
    try:
        listed = _call(plugin, action="list_systems")
        assert listed == {"success": True, "systems": []}
        missing = _call(plugin, action="list_operations", system_id="private-system")
        assert missing["success"] is False
    finally:
        clear_session_vars(second_tokens)


def test_user_workflow_saves_cross_system_steps_and_replays_with_inputs(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _BusinessHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    tokens = set_session_vars(user_id="u1001", session_id="workflow-session")
    try:
        first = _call(
            plugin,
            action="register_system",
            system_id="plant-a",
            name="A Water Plant",
            base_url=base_url,
            auth_type="basic",
            username="basic-user",
            password="basic-pass",
            operation_id="getPlantLevels",
            path="/levels/plant-a",
            parameter_names=["date"],
            rows_path="payload.records",
        )
        second = _call(
            plugin,
            action="register_system",
            system_id="plant-b",
            name="B Water Plant",
            base_url=base_url,
            auth_type="bearer",
            token="bearer-secret",
            operation_id="manualLevels",
            path="/manual-data",
            rows_path="rows",
        )
        assert first["success"] is True
        assert second["success"] is True

        queried_a = _call(
            plugin,
            action="auto_query",
            system_id="plant-a",
            query="查询近7天液位",
        )
        queried_b = _call(
            plugin,
            action="auto_query",
            system_id="plant-b",
            query="查询近7天液位",
        )
        saved = _call(
            plugin,
            action="save_workflow",
            name="Two Plant Levels",
            default_inputs={"days": 7, "output": "table"},
            steps=[queried_a["workflow_step"], queried_b["workflow_step"]],
        )
        assert saved["success"] is True
        assert saved["workflow"]["step_count"] == 2
        assert saved["workflow"]["instructions_markdown"].startswith("# Two Plant Levels")
        assert "A Water Plant" in saved["workflow"]["instructions_markdown"]
        assert "basic-pass" not in saved["workflow"]["instructions_markdown"]
        assert "bearer-secret" not in saved["workflow"]["instructions_markdown"]
        assert saved["skill"]["name"].startswith("business-workflow-")

        replayed = _call(
            plugin,
            action="run_workflow",
            workflow_id=saved["workflow"]["id"],
            workflow_inputs={"days": 30, "output": "table"},
        )
        assert replayed["success"] is True
        assert replayed["inputs"] == {"days": 30, "output": "table"}
        assert replayed["count"] == 2
        assert {item["source_system_id"] for item in replayed["data"]} == {"plant-a", "plant-b"}
        assert replayed["partial"] is False

        blocked_delete = _call(plugin, action="delete_system", system_id="plant-a")
        assert blocked_delete["success"] is False
        assert "referenced by workflows" in blocked_delete["error"]
        stored = (tmp_path / "business_workflows.json").read_text(encoding="utf-8")
        assert "basic-pass" not in stored
        assert "bearer-secret" not in stored
    finally:
        clear_session_vars(tokens)
        server.shutdown()
        server.server_close()

    other_tokens = set_session_vars(user_id="u1002")
    try:
        assert _call(plugin, action="list_workflows") == {"success": True, "workflows": []}
        forbidden = _call(
            plugin,
            action="run_workflow",
            workflow_id=saved["workflow"]["id"],
            workflow_inputs={"days": 7, "output": "table"},
        )
        assert forbidden["success"] is False
    finally:
        clear_session_vars(other_tokens)


def test_auth_type_change_requires_matching_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    tokens = set_session_vars(user_id="u1001")
    try:
        created = _call(
            plugin,
            action="register_system",
            system_id="changing-auth",
            name="Changing Auth",
            base_url="https://system.internal",
            auth_type="basic",
            username="basic-user",
            password="basic-pass",
        )
        assert created["success"] is True

        rejected = _call(
            plugin,
            action="register_system",
            system_id="changing-auth",
            name="Changing Auth",
            base_url="https://system.internal",
            auth_type="bearer",
            replace_existing=True,
        )
        assert rejected["success"] is False
        assert "credentials are required" in rejected["error"]

        updated = _call(
            plugin,
            action="register_system",
            system_id="changing-auth",
            name="Changing Auth",
            base_url="https://system.internal",
            auth_type="bearer",
            token="bearer-secret",
            replace_existing=True,
        )
        assert updated["success"] is True
    finally:
        clear_session_vars(tokens)


def test_register_known_operation_and_reset_stale_catalog_on_endpoint_change(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    tokens = set_session_vars(user_id="u1001")
    try:
        created = _call(
            plugin,
            action="register_system",
            system_id="lab-system",
            name="Lab Inventory",
            base_url="https://inventory.internal/api",
            auth_type="bearer",
            token="test-token",
            operation_id="listInventory",
            path="/items",
            parameter_names=["warehouse", "page", "page_size"],
            rows_path="payload.stock",
        )
        assert created["success"] is True
        assert created["operations_reset"] is False
        assert created["saved_operation"]["id"] == "listInventory"

        listed = _call(plugin, action="list_operations", system_id="lab-system")
        assert [item["id"] for item in listed["operations"]] == ["listInventory"]

        rejected = _call(
            plugin,
            action="register_system",
            system_id="lab-system",
            name="Lab CRM",
            base_url="https://crm.internal/api",
            auth_type="basic",
            username="test-user",
            password="test-pass",
        )
        assert rejected["success"] is False
        assert "replace_existing=true" in rejected["error"]

        unchanged = _call(plugin, action="list_systems")
        lab_system = next(item for item in unchanged["systems"] if item["id"] == "lab-system")
        assert lab_system["base_url"] == "https://inventory.internal/api"
        assert lab_system["auth_type"] == "bearer"
        assert [item["id"] for item in lab_system["operations"]] == ["listInventory"]

        changed = _call(
            plugin,
            action="register_system",
            system_id="lab-system",
            name="Lab CRM",
            base_url="https://crm.internal/api",
            auth_type="basic",
            username="test-user",
            password="test-pass",
            replace_existing=True,
        )
        assert changed["success"] is True
        assert changed["operations_reset"] is True
        assert changed["system"]["operations"] == []
    finally:
        clear_session_vars(tokens)


def test_controlled_browser_discovery_form_login_and_auto_query(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _BusinessHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"

    def browser_navigate(_url, task_id=None):
        return json.dumps({"success": True, "task_id": task_id})

    captures = [
        {
            "method": "POST",
            "url": f"{origin}/api/login",
            "requestBodyKeys": ["username", "password"],
            "requestEncoding": "json",
            "requestHeaderNames": ["content-type"],
            "status": 200,
            "responseType": "application/json",
            "responseBody": {"access_token": "***", "token_type": "bearer"},
            "label": "login",
        },
        {
            "method": "GET",
            "url": f"{origin}/api/levels?startTime=2026-07-15&endTime=2026-07-21&page=1&pageSize=50",
            "requestBodyKeys": [],
            "requestEncoding": "",
            "requestHeaderNames": ["authorization"],
            "status": 200,
            "responseType": "application/json",
            "responseBody": {
                "data": {
                    "series": [{
                        "stationName": "intake",
                        "collectTime": "2026-07-21 08:00:00",
                        "waterLevel": 2.52,
                        "unit": "m",
                    }]
                }
            },
            "label": "查询水位",
        },
    ]

    def browser_console(*, expression=None, task_id=None, clear=False):
        del task_id, clear
        if str(expression) == "location.href":
            result = f"{origin}/app"
        elif "loginForm:false" in str(expression):
            result = {
                "loginForm": True,
                "usernameField": "username",
                "passwordField": "password",
                "url": f"{origin}/app",
            }
        elif "querySelectorAll('a,button')" in str(expression):
            result = ["查询水位"]
        elif "requests.slice" in str(expression):
            result = captures
        else:
            result = True
        return json.dumps({"success": True, "result": result})

    import tools.browser_tool as browser_tool

    monkeypatch.setattr(browser_tool, "browser_navigate", browser_navigate)
    monkeypatch.setattr(browser_tool, "browser_console", browser_console)
    monkeypatch.setattr(browser_tool, "cleanup_browser", lambda _task_id: None)

    tokens = set_session_vars(user_id="u1001", session_id="session-water")
    try:
        registered = _call(
            plugin,
            action="register_system",
            system_id="plant-water",
            name="A Water Plant",
            base_url=f"{origin}/app",
            auth_type="form",
            username="water-user",
            password="water-pass",
        )
        assert registered["success"] is True

        discovered = _call(plugin, action="discover_openapi", system_id="plant-water")
        assert discovered["success"] is True
        assert discovered["source"] == "browser-network"
        assert discovered["operations"][0]["rows_path"] == "data.series"
        assert "water_level" in discovered["operations"][0]["tags"]

        queried = _call(
            plugin,
            action="auto_query",
            system_id="plant-water",
            query="列出近七天水位数据",
        )
        assert queried["success"] is True
        assert queried["data"][0]["waterLevel"] == 2.52
        assert queried["resolved_params"]["pageSize"] == 200

        store_text = (tmp_path / "business_systems.json").read_text(encoding="utf-8")
        assert "water-pass" not in store_text
        assert "discovered-water-token" not in store_text
        assert '"login_path"' in store_text
    finally:
        clear_session_vars(tokens)
        server.shutdown()
        server.server_close()
