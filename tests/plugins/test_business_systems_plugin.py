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
        self._json({"error": "not found"}, status=404)


def _call(plugin, **args):
    return json.loads(plugin._handle(args))


def test_register_exposes_business_action_schema():
    plugin = _load_plugin()
    captured = {}

    class _Context:
        def register_tool(self, **kwargs):
            captured.update(kwargs)

    plugin.register(_Context())

    schema = captured["schema"]
    assert schema["name"] == "business_system"
    assert schema["parameters"]["required"] == ["action"]
    assert "register_system" in schema["parameters"]["properties"]["action"]["enum"]
    assert schema["parameters"]["properties"]["connector_type"]["enum"] == ["rest_json"]
    assert schema["parameters"]["properties"]["replace_existing"]["type"] == "boolean"
    assert "function" not in schema


def test_models_round_trip_without_secret_fields():
    plugin = _load_plugin()
    recipe = plugin.WorkflowRecipe(
        id="cross-system-summary",
        name="Cross-system summary",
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
    assert "access_token" not in serialized
    assert restored.connector_type == "rest_json"
    assert restored.operation_catalog.get("listRecords").path == "/records"
    assert restored.workflow_recipes[0].steps[0].parameter_bindings == {"date": "{{date}}"}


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
    assert stored["schema_version"] == 1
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


def test_heterogeneous_system_discovery_query_and_excel(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _BusinessHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    session_tokens = set_session_vars(user_id="u1001", session_id="session-business")
    try:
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
