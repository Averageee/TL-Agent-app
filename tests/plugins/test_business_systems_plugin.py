import base64
import importlib.util
import json
import sys
import threading
import time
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
    return json.loads(plugin._handle(
        args,
        admin_authorized=str(args.get("action") or "") in plugin._MANAGEMENT_ACTIONS,
    ))


def _model_call(plugin, **args):
    return json.loads(plugin._handle(args))


def _wait_for_discovery_job(plugin, job_id: str):
    jobs = sys.modules[f"{plugin.__name__}.jobs"]
    deadline = time.time() + 3
    while time.time() < deadline:
        job = jobs.get_job(job_id)
        if job["status"] in {"completed", "partial", "failed", "cancelled"}:
            return job
        time.sleep(0.02)
    raise AssertionError("business discovery job did not finish")


def test_browser_navigation_timeout_is_separate_from_api_timeout():
    plugin = _load_plugin()
    common = sys.modules[f"{plugin.__name__}.discovery_common"]
    models = sys.modules[f"{plugin.__name__}.models"]
    profile = models.SystemProfile(
        id="slow-spa",
        name="Slow SPA",
        connector_type="rest_json",
        base_url="https://example.com/login",
        credential=models.CredentialRef(provider="shared:slow-spa", auth_type="form"),
        timeout_seconds=20,
    )

    assert common.browser_navigation_timeout_ms(profile) == 60_000
    assert common.browser_app_ready_timeout_ms(profile) == 20_000
    assert common.browser_navigation_timeout_ms(
        models.SystemProfile(**{**profile.__dict__, "timeout_seconds": 90})
    ) == 90_000
    assert common.browser_app_ready_timeout_ms(
        models.SystemProfile(**{**profile.__dict__, "timeout_seconds": 90})
    ) == 30_000


def test_discovery_candidate_ledger_explains_acceptance_and_rejection():
    plugin = _load_plugin()
    inference = sys.modules[f"{plugin.__name__}.discovery_inference"]
    models = sys.modules[f"{plugin.__name__}.models"]
    profile = models.SystemProfile(
        id="ledger-system",
        name="Ledger System",
        connector_type="rest_json",
        base_url="https://system.internal/app",
        credential=models.CredentialRef(provider="custom:ledger", auth_type="none"),
    )
    captures = [
        {
            "method": "GET",
            "url": "https://system.internal/api/records?page=1",
            "status": 200,
            "body": {},
            "response_body": {"data": {"rows": [{"id": 1, "name": "A"}]}},
            "label": "查询列表",
            "page_title": "库存管理",
        },
        {
            "method": "POST",
            "url": "https://system.internal/api/records/search",
            "status": 200,
            "body": {"page": 1},
            "response_body": {"data": {"rows": [{"id": 1}]}},
            "label": "",
            "page_title": "库存管理",
        },
        {
            "method": "PUT",
            "url": "https://system.internal/api/records/12345",
            "status": 200,
            "body": {},
            "response_body": {"success": True},
            "label": "保存",
            "page_title": "库存管理",
        },
    ]

    operations, ledger = inference.analyze_operations(profile, captures)

    assert [item.id for item in operations] == ["auto-get-api-records"]
    assert [item["reason"] for item in ledger] == [
        "awaiting_validation",
        "post_missing_safe_action",
        "unsafe_method",
    ]
    assert ledger[2]["path"] == "/api/records/{id}"
    assert all("response_body" not in item for item in ledger)


def test_permission_routes_extract_nested_menu_without_response_values():
    plugin = _load_plugin()
    navigation = sys.modules[f"{plugin.__name__}.discovery_navigation"]
    captures = [{
        "response_body": {
            "data": {
                "menus": [{
                    "name": "现场监控",
                    "path": "/monitor",
                    "children": [{
                        "meta": {"title": "水位数据"},
                        "route": "levels",
                        "secret": "must-not-persist",
                    }],
                }],
            },
        },
    }]

    routes = navigation.permission_routes(captures, "https://example.com/factory/login")

    assert {item["module"] for item in routes} == {"现场监控", "水位数据"}
    assert {item["route"] for item in routes} == {
        "https://example.com/factory/monitor",
        "https://example.com/factory/monitor/levels",
    }
    assert "must-not-persist" not in json.dumps(routes, ensure_ascii=False)


def test_script_candidates_support_large_chunks_source_maps_and_prefixed_api_paths():
    plugin = _load_plugin()
    capture = sys.modules[f"{plugin.__name__}.discovery_capture"]

    class _Response:
        ok = True

        def __init__(self, body):
            self._body = body
            self.headers = {"content-length": str(len(body))}

        def body(self):
            return self._body

    source_map = json.dumps({
        "version": 3,
        "sourcesContent": ["const endpoint='/factory/admin-api/report/list';"],
    }).encode("utf-8")
    responses = {
        "https://example.com/assets/index.js": _Response(
            b"x" * 1_100_000 + b"\n//# sourceMappingURL=index.js.map"
        ),
        "https://example.com/assets/index.js.map": _Response(source_map),
        "https://example.com/assets/energy.js": _Response(
            b"x" * 1_100_000 + b";const u='/factory/admin-api/energy/trend';"
        ),
    }

    class _Request:
        @staticmethod
        def get(url, timeout):
            assert timeout == 8000
            return responses[url]

    class _Context:
        request = _Request()

    candidates = capture.script_candidates(
        _Context(),
        {"https://example.com/assets/index.js", "https://example.com/assets/energy.js"},
        "https://example.com/factory/login",
    )

    assert candidates == {
        "/factory/admin-api/report/list",
        "/factory/admin-api/energy/trend",
    }


def test_discovery_preserves_record_metrics_series_and_tree_shapes():
    plugin = _load_plugin()
    inference = sys.modules[f"{plugin.__name__}.discovery_inference"]
    models = sys.modules[f"{plugin.__name__}.models"]
    profile = models.SystemProfile(
        id="shape-system",
        name="Shape System",
        connector_type="rest_json",
        base_url="https://shape.internal/app",
        credential=models.CredentialRef(provider="custom:shape", auth_type="none"),
    )
    captures = [
        {"method": "GET", "url": "https://shape.internal/api/detail", "status": 200,
         "body": {}, "response_body": {"data": {"id": 1, "name": "pump"}}, "label": "查看详情"},
        {"method": "GET", "url": "https://shape.internal/api/statistics", "status": 200,
         "body": {}, "response_body": {"data": {"onlineCount": 8, "offlineCount": 2}}, "label": "查询统计"},
        {"method": "GET", "url": "https://shape.internal/api/trend", "status": 200,
         "body": {}, "response_body": {"data": {"series": [{"time": "08:00", "value": 3.2}]}}, "label": "查询趋势"},
        {"method": "GET", "url": "https://shape.internal/api/tree", "status": 200,
         "body": {}, "response_body": {"data": [{"id": 1, "children": [{"id": 2}]}]}, "label": "查询树"},
    ]

    operations, _ledger = inference.analyze_operations(profile, captures)

    assert [item.response_shape for item in operations] == ["record", "metrics", "series", "tree"]
    restored = models.OperationDefinition.from_dict(operations[1].to_dict())
    assert restored.response_shape == "metrics"
    assert restored.rows_path == "data"


def test_post_discovery_requires_all_read_only_confidence_signals():
    plugin = _load_plugin()
    inference = sys.modules[f"{plugin.__name__}.discovery_inference"]
    models = sys.modules[f"{plugin.__name__}.models"]
    profile = models.SystemProfile(
        id="post-system",
        name="POST System",
        connector_type="rest_json",
        base_url="https://post.internal/app",
        credential=models.CredentialRef(provider="custom:post", auth_type="none"),
    )
    captures = [
        {"method": "POST", "url": "https://post.internal/admin-api/report/page", "status": 200,
         "request_encoding": "json", "body": {"pageNo": 1, "pageSize": 20, "startTime": "2026-07-01"},
         "response_body": {"data": {"records": [{"id": 1, "value": 3.2}]}}, "label": "查询报表"},
        {"method": "POST", "url": "https://post.internal/admin-api/device/save", "status": 200,
         "request_encoding": "json", "body": {"pageNo": 1},
         "response_body": {"data": {"records": [{"id": 1}]}}, "label": "查询设备"},
        {"method": "POST", "url": "https://post.internal/admin-api/device/process", "status": 200,
         "request_encoding": "json", "body": {"deviceName": "pump"},
         "response_body": {"data": {"records": [{"id": 1}]}}, "label": "查询设备"},
        {"method": "POST", "url": "https://post.internal/admin-api/report/page-preview", "status": 200,
         "request_encoding": "multipart", "body": {},
         "response_body": {"data": {"records": [{"id": 1}]}}, "label": "查询报表"},
    ]

    operations, ledger = inference.analyze_operations(profile, captures)

    assert len(operations) == 1
    assert operations[0].path.endswith("/admin-api/report/page")
    assert [item["reason"] for item in ledger] == [
        "awaiting_validation",
        "unsafe_path",
        "post_unsafe_parameters",
        "post_unsupported_encoding",
    ]


def test_login_capture_ignores_auxiliary_post_and_redacts_credentials():
    plugin = _load_plugin()
    capture = sys.modules[f"{plugin.__name__}.discovery_capture"]
    models = sys.modules[f"{plugin.__name__}.models"]
    profile = models.SystemProfile(
        id="complex-login",
        name="Complex Login",
        connector_type="rest_json",
        base_url="https://example.com/login",
        credential=models.CredentialRef(provider="shared:complex-login", auth_type="form"),
    )
    recorder = capture.NetworkRecorder(profile, {"label": "login", "page_title": "Login"})

    class _Request:
        method = "POST"
        resource_type = "xhr"
        headers = {"content-type": "application/json"}

        def __init__(self, url, body):
            self.url = url
            self.post_data_json = body
            self.post_data = json.dumps(body)

    recorder._capture_request(_Request("https://example.com/captcha", {"captchaType": "blockPuzzle"}))
    recorder._capture_request(_Request("https://example.com/session", {
        "username": "operator",
        "password": "private",
        "tenantName": "",
        "rememberMe": True,
    }))

    assert len(recorder.login_requests) == 1
    stored = recorder.login_requests[0]["body"]
    assert stored == {
        "username": "***",
        "password": "***",
        "tenantName": "",
        "rememberMe": True,
    }

    recorder.set_login_fields("employeeId", "secretValue")
    recorder._capture_request(_Request("https://example.com/traditional-session", {
        "employeeId": "operator",
        "secretValue": "private",
    }))
    assert len(recorder.login_requests) == 2
    assert recorder.login_requests[1]["body"] == {
        "employeeId": "***",
        "secretValue": "***",
    }


def test_login_configuration_prefers_credentials_and_replays_safe_extra_fields():
    plugin = _load_plugin()
    discovery = sys.modules[f"{plugin.__name__}.discovery"]
    connectors = sys.modules[f"{plugin.__name__}.connectors"]
    models = sys.modules[f"{plugin.__name__}.models"]
    profile = models.SystemProfile(
        id="complex-login",
        name="Complex Login",
        connector_type="rest_json",
        base_url="https://example.com/login",
        credential=models.CredentialRef(provider="shared:complex-login", auth_type="form"),
    )
    config = discovery._login_configuration(profile, {}, [
        {
            "label": "login",
            "url": "https://example.com/captcha",
            "request_encoding": "json",
            "body": {"captchaType": "***"},
            "response_body": {"repData": {"token": "***"}},
        },
        {
            "label": "login",
            "url": "https://example.com/session",
            "request_encoding": "json",
            "body": {
                "username": "***",
                "password": "***",
                "tenantName": "",
                "rememberMe": True,
            },
            "response_body": {"data": {"access_token": "***"}},
        },
    ])

    assert config["login_path"] == "https://example.com/session"
    assert config["username_field"] == "username"
    assert config["password_field"] == "password"
    assert config["login_extra_fields"] == {"tenantName": "", "rememberMe": True}
    assert config["token_path"] == "data.access_token"

    class _Response:
        status_code = 200

        @staticmethod
        def json():
            return {"data": {"access_token": "runtime-token"}}

    class _Client:
        def __init__(self):
            self.headers = {}
            self.payload = None

        def post(self, _url, *, json=None, data=None):
            self.payload = json if json is not None else data
            return _Response()

    client = _Client()
    replay_profile = models.SystemProfile(**{**profile.__dict__, "connector_config": config})
    connectors.RestJsonConnector()._login_form(
        client,
        replay_profile,
        {"username": "operator", "password": "private"},
    )

    assert client.payload == {
        "tenantName": "",
        "rememberMe": True,
        "username": "operator",
        "password": "private",
    }
    assert client.headers["Authorization"] == "Bearer runtime-token"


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
    assert "refresh_discovery" not in schema["parameters"]["properties"]
    assert "function" not in schema


def test_management_actions_require_server_side_admin_authorization(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    tokens = set_session_vars(user_id="u1001")
    try:
        result = _model_call(
            plugin,
            action="register_system",
            system_id="forbidden-system",
            name="Forbidden System",
            base_url="https://system.internal",
            auth_type="none",
        )
    finally:
        clear_session_vars(tokens)

    assert result["success"] is False
    assert "administrator permission" in result["error"]
    assert not (tmp_path / "business_systems.json").exists()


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


def test_legacy_shared_profile_migrates_when_saved(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "business_systems.json").write_text(json.dumps({
        "$shared": {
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
    stored = migrated["$shared"]["legacy-system"]
    assert stored["schema_version"] == 3
    assert stored["status"] == "active"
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


def test_initial_async_registration_activates_only_after_discovery_succeeds(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    models = sys.modules[f"{plugin.__name__}.models"]
    connector = plugin.get_connector("rest_json")
    discovery_started = threading.Event()
    finish_discovery = threading.Event()
    operation = models.OperationDefinition(
        id="listRecords",
        method="GET",
        path="/records",
        summary="List records",
        source="playwright-network",
    )

    def discover(*_args, **_kwargs):
        discovery_started.set()
        assert finish_discovery.wait(timeout=2)
        return models.DiscoveryResult(
            source="playwright-network",
            catalog=models.OperationCatalog(
                operations=[operation],
                source="playwright-network",
            ),
        )

    monkeypatch.setattr(connector, "discover", discover)
    monkeypatch.setattr(
        connector,
        "call",
        lambda *_args, **_kwargs: models.ConnectorCallResult(
            data=[{"id": 1}],
            count=1,
            rows_path="",
            fields=("id",),
        ),
    )
    tokens = set_session_vars(user_id="u1001")
    try:
        started = _call(
            plugin,
            action="register_and_start_discovery",
            system_id="async-success",
            name="Async Success",
            base_url="https://system.internal",
            auth_type="none",
        )
        assert discovery_started.wait(timeout=1)
        listed = _call(plugin, action="list_systems")
        assert listed["systems"][0]["status"] == "provisioning"
        unavailable = _model_call(
            plugin,
            action="list_operations",
            system_id="async-success",
        )
        assert unavailable == {"success": False, "error": "business system is not active"}

        finish_discovery.set()
        completed = _wait_for_discovery_job(plugin, started["job"]["id"])
        listed = _call(plugin, action="list_systems")
    finally:
        finish_discovery.set()
        clear_session_vars(tokens)

    assert completed["status"] == "completed"
    assert listed["systems"][0]["status"] == "active"
    assert [item["id"] for item in listed["systems"][0]["operations"]] == ["listRecords"]


def test_initial_async_registration_failure_removes_profile_and_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    credential_events = []

    def fail_discovery(*_args, **_kwargs):
        raise plugin.ConnectorError("discovery failed")

    monkeypatch.setattr(plugin.get_connector("rest_json"), "discover", fail_discovery)
    monkeypatch.setattr(plugin, "_write_credentials", lambda *_args: credential_events.append("write"))
    monkeypatch.setattr(plugin, "_delete_credentials", lambda *_args: credential_events.append("delete"))
    tokens = set_session_vars(user_id="u1001")
    try:
        started = _call(
            plugin,
            action="register_and_start_discovery",
            system_id="async-failure",
            name="Async Failure",
            base_url="https://system.internal",
            auth_type="bearer",
            token="temporary-secret",
        )
        failed = _wait_for_discovery_job(plugin, started["job"]["id"])
        listed = _call(plugin, action="list_systems")
    finally:
        clear_session_vars(tokens)

    assert failed["status"] == "failed"
    assert listed == {"success": True, "systems": []}
    assert credential_events == ["write", "delete"]


def test_existing_system_survives_async_rediscovery_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    tokens = set_session_vars(user_id="u1001")
    try:
        registered = _call(
            plugin,
            action="register_system",
            system_id="existing-system",
            name="Existing System",
            base_url="https://system.internal",
            auth_type="none",
        )
        monkeypatch.setattr(
            plugin.get_connector("rest_json"),
            "discover",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(plugin.ConnectorError("discovery failed")),
        )
        started = _call(
            plugin,
            action="start_discovery",
            system_id="existing-system",
        )
        failed = _wait_for_discovery_job(plugin, started["job"]["id"])
        listed = _call(plugin, action="list_systems")
    finally:
        clear_session_vars(tokens)

    assert registered["system"]["status"] == "active"
    assert failed["status"] == "failed"
    assert [item["id"] for item in listed["systems"]] == ["existing-system"]
    assert listed["systems"][0]["status"] == "active"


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
            "response_shape": "rows",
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


def test_shared_systems_are_visible_to_all_web_users(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    first_tokens = set_session_vars(user_id="u1001")
    try:
        created = _call(
            plugin,
            action="register_system",
            system_id="shared-system",
            name="Shared System",
            base_url="https://system.internal",
            auth_type="none",
        )
        assert created["success"] is True
    finally:
        clear_session_vars(first_tokens)

    second_tokens = set_session_vars(user_id="u1002")
    try:
        listed = _call(plugin, action="list_systems")
        assert [item["id"] for item in listed["systems"]] == ["shared-system"]
        operations = _call(plugin, action="list_operations", system_id="shared-system")
        assert operations == {"success": True, "system_id": "shared-system", "operations": []}
    finally:
        clear_session_vars(second_tokens)

    stored = json.loads((tmp_path / "business_systems.json").read_text(encoding="utf-8"))
    assert set(stored) == {"$shared"}


def test_auto_query_never_rediscovers_shared_systems(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    tokens = set_session_vars(user_id="u1001")
    try:
        created = _call(
            plugin,
            action="register_system",
            system_id="empty-shared-system",
            name="Empty Shared System",
            base_url="https://system.internal",
            auth_type="none",
        )
        assert created["success"] is True
        discovery_calls = []
        monkeypatch.setattr(
            plugin.get_connector("rest_json"),
            "discover",
            lambda *_args, **_kwargs: discovery_calls.append(True),
        )

        empty = _call(
            plugin,
            action="auto_query",
            system_id="empty-shared-system",
            query="查询数据",
        )
        refresh = _call(
            plugin,
            action="auto_query",
            system_id="empty-shared-system",
            query="查询数据",
            refresh_discovery=True,
        )
    finally:
        clear_session_vars(tokens)

    assert empty["success"] is False
    assert "contact an administrator" in empty["error"]
    assert refresh["success"] is False
    assert "only administrators" in refresh["error"]
    assert discovery_calls == []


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
        assert "referenced by 1 personal workflow" in blocked_delete["error"]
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
        cross_user_delete = _call(plugin, action="delete_system", system_id="plant-a")
        assert cross_user_delete["success"] is False
        assert "1 personal workflow" in cross_user_delete["error"]
    finally:
        clear_session_vars(other_tokens)


def test_admin_can_list_and_purge_user_workflows(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    (tmp_path / "business_workflows.json").write_text(
        json.dumps({
            "u1001": {
                "workflow-a": {
                    "id": "workflow-a",
                    "name": "Daily Levels",
                    "skill_name": "business-workflow-a",
                    "description": "Read daily levels.",
                    "category_id": "reports",
                    "updated_at": "2026-07-30T10:00:00+08:00",
                },
            },
            "u1002": {
                "workflow-b": {
                    "id": "workflow-b",
                    "name": "Device Status",
                    "skill_name": "business-workflow-b",
                    "description": "Read device status.",
                    "updated_at": "2026-07-29T10:00:00+08:00",
                },
            },
        }),
        encoding="utf-8",
    )
    (tmp_path / "business_workflow_categories.json").write_text(
        json.dumps({
            "u1001": {
                "categories": [{"id": "reports", "name": "Reports"}],
                "default_category_id": "reports",
            },
            "u1002": {
                "categories": [{"id": "business-workflow", "name": "Business Workflow"}],
                "default_category_id": "business-workflow",
            },
        }),
        encoding="utf-8",
    )
    tokens = set_session_vars(user_id="admin")
    try:
        denied = _model_call(plugin, action="list_all_workflows")
        listed = _call(plugin, action="list_all_workflows")
        purged = _call(plugin, action="purge_user_workflows", employee_id="u1001")
    finally:
        clear_session_vars(tokens)

    assert denied["success"] is False
    assert {(item["owner_employee_id"], item["category_name"]) for item in listed["workflows"]} == {
        ("u1001", "Reports"),
        ("u1002", "Business Workflow"),
    }
    assert purged == {
        "success": True,
        "owner_employee_id": "u1001",
        "deleted_count": 1,
        "deleted_skill_names": ["business-workflow-a"],
        "category_deleted": True,
    }
    workflows = json.loads((tmp_path / "business_workflows.json").read_text(encoding="utf-8"))
    categories = json.loads((tmp_path / "business_workflow_categories.json").read_text(encoding="utf-8"))
    assert set(workflows) == {"u1002"}
    assert set(categories) == {"u1002"}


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
        elif "loginCaptured:" in str(expression):
            result = {
                "url": f"{origin}/app",
                "ready": "complete",
                "loginCaptured": True,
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
    discovery = sys.modules[f"{plugin.__name__}.discovery"]
    connectors = sys.modules[f"{plugin.__name__}.connectors"]
    models = sys.modules[f"{plugin.__name__}.models"]

    def playwright_discovery(profile, _credentials, **_kwargs):
        normalized = [{
            **capture,
            "body": {},
            "request_encoding": capture.get("requestEncoding") or "",
            "response_body": capture.get("responseBody"),
            "page_title": "A Water Plant",
        } for capture in captures]
        operations = discovery._build_operations(profile, normalized)
        return models.DiscoveryResult(
            source="playwright-network",
            catalog=models.OperationCatalog(operations=operations, source="playwright-network"),
            connector_config={
                "login_path": f"{origin}/api/login",
                "login_encoding": "json",
                "username_field": "username",
                "password_field": "password",
                "token_path": "access_token",
                "token_header": "Authorization",
                "token_prefix": "Bearer",
            },
            report={"visited_pages": 1, "captured_requests": 2},
        )

    monkeypatch.setattr(connectors, "discover_with_browser", playwright_discovery)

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
        assert discovered["source"] == "playwright-network"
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


def test_playwright_capture_accepts_read_only_post_without_retaining_values(monkeypatch):
    plugin = _load_plugin()
    discovery = sys.modules[f"{plugin.__name__}.discovery"]
    origin = "https://diagnostic.example"

    def browser_navigate(_url, task_id=None):
        return json.dumps({"success": True, "task_id": task_id})

    captures = [{
        "method": "POST",
        "url": f"{origin}/api/search",
        "requestBodyKeys": ["query"],
        "requestEncoding": "json",
        "requestHeaderNames": ["content-type"],
        "status": 200,
        "responseType": "application/json",
        "responseBody": {"items": [{"name": "hidden-value"}]},
        "label": "查询数据",
    }]

    def browser_console(*, expression=None, task_id=None, clear=False):
        del task_id, clear
        expression = str(expression)
        if expression == "location.href":
            result = f"{origin}/login"
        elif "loginForm:false" in expression:
            result = {
                "loginForm": True,
                "usernameField": "username",
                "passwordField": "password",
                "formAction": f"{origin}/session",
                "formMethod": "POST",
            }
        elif "loginCaptured:" in expression:
            result = {
                "url": f"{origin}/dashboard",
                "ready": "complete",
                "loginCaptured": False,
            }
        elif "querySelectorAll('a,button')" in expression:
            result = ["查询数据"]
        elif "requests.slice" in expression:
            result = captures
        else:
            result = True
        return json.dumps({"success": True, "result": result})

    import tools.browser_tool as browser_tool

    monkeypatch.setattr(browser_tool, "browser_navigate", browser_navigate)
    monkeypatch.setattr(browser_tool, "browser_console", browser_console)
    monkeypatch.setattr(browser_tool, "cleanup_browser", lambda _task_id: None)
    profile = plugin.SystemProfile(
        id="diagnostic-system",
        name="Diagnostic System",
        connector_type="rest_json",
        base_url=f"{origin}/login",
        credential=plugin.CredentialRef(provider="custom:diagnostic", auth_type="form"),
    )

    captures[0]["body"] = {"query": ""}
    captures[0]["request_encoding"] = "json"
    captures[0]["response_body"] = captures[0].pop("responseBody")
    captures[0]["page_title"] = "数据查询"
    operations = discovery._build_operations(profile, captures)

    assert len(operations) == 1
    assert operations[0].method == "POST"
    assert operations[0].request_encoding == "json"
    serialized = json.dumps(operations[0].to_dict(), ensure_ascii=False)
    assert "hidden-value" not in serialized
    assert "secret" not in serialized
