import importlib.util
import json
import shutil
import sys
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from gateway.session_context import clear_session_vars, set_session_vars
PLUGIN_DIR = Path(__file__).parents[2] / "deploy" / "hermes-home" / "plugins" / "business-systems"


def _playwright_available() -> bool:
    return bool(importlib.util.find_spec("playwright") and shutil.which("google-chrome"))


def _load_plugin():
    spec = importlib.util.spec_from_file_location(
        "test_business_controlled_discovery_impl",
        PLUGIN_DIR / "__init__.py",
        submodule_search_locations=[str(PLUGIN_DIR)],
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _WaterSpaHandler(BaseHTTPRequestHandler):
    token = "integration-water-token"
    complex_token = "integration-complex-token"
    enterprise_token = "integration-enterprise-token"
    enterprise_api_origin = ""
    enterprise_page_origin = ""
    write_requests = 0

    def log_message(self, _format, *_args):
        pass

    def _send(self, body, *, status=200, content_type="application/json", headers=None):
        encoded = body.encode("utf-8") if isinstance(body, str) else json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self):
        parsed = urlsplit(self.path)
        if parsed.path == "/app":
            self._send(
                """<!doctype html><html><body>
                <nav><button onclick="location.href='/app'">水位系统</button></nav>
                <input id="username" name="username" autocomplete="username">
                <input id="password" name="password" type="password" autocomplete="current-password">
                <button id="login">登录</button>
                <button id="query" disabled>查询水位</button>
                <script>
                let token = "";
                document.querySelector("#login").onclick = async () => {
                  const response = await fetch("/api/login", {
                    method: "POST", headers: {"Content-Type":"application/json"},
                    body: JSON.stringify({username: username.value, password: password.value})
                  });
                  const body = await response.json(); token = body.access_token || "";
                  document.querySelector("#query").disabled = !token;
                };
                document.querySelector("#query").onclick = () => fetch(
                  "/api/levels?startTime=2026-07-15&endTime=2026-07-21&page=1&pageSize=50",
                  {headers: {Authorization: `Bearer ${token}`}}
                );
                </script></body></html>""",
                content_type="text/html; charset=utf-8",
            )
            return
        if parsed.path == "/complex":
            self._send(
                """<!doctype html><html><body>
                <input id="username" name="username" autocomplete="username">
                <input id="password" name="password" type="password" autocomplete="current-password">
                <button id="login">登录</button>
                <button id="departments" disabled>查询部门</button>
                <select id="department"><option value="">全部部门</option></select>
                <button id="equipment" disabled>查询设备</button>
                <div id="results"></div>
                <script>
                let token = "";
                const usernameEl = document.querySelector("#username");
                const passwordEl = document.querySelector("#password");
                const loginButton = document.querySelector("#login");
                const departmentsButton = document.querySelector("#departments");
                const departmentSelect = document.querySelector("#department");
                const equipmentButton = document.querySelector("#equipment");
                const resultsBox = document.querySelector("#results");
                loginButton.onclick = async () => {
                  const response = await fetch("/api/complex-login", {
                    method:"POST", headers:{"Content-Type":"application/json"},
                    body:JSON.stringify({username:usernameEl.value,password:passwordEl.value})
                  });
                  const body = await response.json(); token = body.access_token || "";
                  departmentsButton.disabled = !token; equipmentButton.disabled = !token;
                };
                departmentsButton.onclick = async () => {
                  const response = await fetch("/api/departments", {headers:{Authorization:`Bearer ${token}`}});
                  const body = await response.json();
                  body.data.departments.forEach(item => departmentSelect.add(new Option(item.departmentName, item.departmentId)));
                };
                equipmentButton.onclick = async () => {
                  const response = await fetch("/api/equipment-search", {
                    method:"POST", headers:{Authorization:`Bearer ${token}`,"Content-Type":"application/json"},
                    body:JSON.stringify({departmentId:departmentSelect.value,keyword:"",pageNo:1,pageSize:1})
                  });
                  const body = await response.json(); const item = body.payload.records[0];
                  resultsBox.innerHTML = `<button id="detail">查看详情</button><button id="delete">删除设备</button><button id="next">下一页</button>`;
                  document.querySelector("#detail").onclick = () => fetch(`/api/equipment-detail?equipmentId=${item.equipmentId}`, {headers:{Authorization:`Bearer ${token}`}});
                  document.querySelector("#next").onclick = () => fetch("/api/equipment-search", {method:"POST",headers:{Authorization:`Bearer ${token}`,"Content-Type":"application/json"},body:JSON.stringify({departmentId:departmentSelect.value,keyword:"",pageNo:2,pageSize:1})});
                  document.querySelector("#delete").onclick = () => fetch(`/api/equipment-delete?equipmentId=${item.equipmentId}`, {method:"DELETE",headers:{Authorization:`Bearer ${token}`}});
                };
                </script></body></html>""",
                content_type="text/html; charset=utf-8",
            )
            return
        if parsed.path == "/enterprise":
            self._send(
                """<!doctype html><html><body>
                <section id="login-panel">
                  <input id="enterprise-user" type="text" autocomplete="off">
                  <input id="enterprise-password" type="password" autocomplete="off">
                  <button id="enterprise-login" type="button">登录</button>
                </section>
                <section id="application" hidden>
                  <aside role="navigation">
                    <ul role="menu"><li id="monitor-menu" class="el-submenu__title">水系监控</li></ul>
                    <div id="level-tree" role="treeitem" hidden>水位数据</div>
                  </aside>
                  <main id="enterprise-result"></main>
                </section>
                <script>
                let enterpriseToken = "";
                document.querySelector("#enterprise-login").onclick = async () => {
                  const response = await fetch("__API_ORIGIN__/api/enterprise-login", {
                    method: "POST", headers: {"Content-Type":"application/json"},
                    body: JSON.stringify({
                      loginAccount: document.querySelector("#enterprise-user").value,
                      userPwd: document.querySelector("#enterprise-password").value
                    })
                  });
                  const body = await response.json();
                  enterpriseToken = body.data?.token || "";
                  if (enterpriseToken) {
                    await fetch("/api/permission-info");
                    document.querySelector("#login-panel").remove();
                    document.querySelector("#application").hidden = false;
                  }
                };
                document.querySelector("#monitor-menu").onclick = () => {
                  history.pushState({}, "", "#/monitor");
                  document.querySelector("#level-tree").hidden = false;
                };
                document.querySelector("#level-tree").onclick = () => fetch(
                  "__API_ORIGIN__/api/enterprise-levels",
                  {headers: {Authorization: `Bearer ${enterpriseToken}`}}
                );
                </script></body></html>""".replace(
                    "__API_ORIGIN__",
                    type(self).enterprise_api_origin,
                ),
                content_type="text/html; charset=utf-8",
            )
            return
        if parsed.path == "/api/permission-info":
            self._send({"data": {"menus": [{
                "name": "现场监控",
                "path": "/monitor",
                "children": [{"menuName": "水位数据", "route": "/monitor/levels"}],
            }]}})
            return
        if parsed.path == "/api/levels":
            if self.headers.get("Authorization") != f"Bearer {self.token}":
                self._send({"error": "unauthorized"}, status=401)
                return
            query = parse_qs(parsed.query)
            self._send({
                "data": {"series": [{
                    "stationName": "intake",
                    "collectTime": query.get("startTime", [""])[0],
                    "waterLevel": 2.52,
                    "unit": "m",
                }]},
                "paging": {"total": 1},
            })
            return
        if parsed.path == "/api/departments":
            if self.headers.get("Authorization") != f"Bearer {self.complex_token}":
                self._send({"error": "unauthorized"}, status=401)
                return
            self._send({"data": {"departments": [
                {"departmentId": "D-OPS", "departmentName": "Operations"},
                {"departmentId": "D-MNT", "departmentName": "Maintenance"},
            ]}})
            return
        if parsed.path == "/api/equipment-detail":
            if self.headers.get("Authorization") != f"Bearer {self.complex_token}":
                self._send({"error": "unauthorized"}, status=401)
                return
            equipment_id = parse_qs(parsed.query).get("equipmentId", [""])[0]
            self._send({"data": {"records": [{
                "equipmentId": equipment_id,
                "equipmentName": "Lift Pump",
                "status": "running",
            }]}})
            return
        if parsed.path == "/api/enterprise-levels":
            if self.headers.get("Authorization") != f"Bearer {self.enterprise_token}":
                self._send(
                    {"error": "unauthorized"},
                    status=401,
                    headers={"Access-Control-Allow-Origin": type(self).enterprise_page_origin},
                )
                return
            self._send(
                {"data": {"records": [{
                    "stationName": "Xiangjiang Gate",
                    "waterLevel": 31.26,
                    "collectTime": "2026-07-24 14:30:00",
                }]}},
                headers={"Access-Control-Allow-Origin": type(self).enterprise_page_origin},
            )
            return
        if parsed.path == "/traditional-login":
            self._send(
                """<!doctype html><html><body>
                <form method="post" action="/traditional-session">
                  <input name="employeeId" autocomplete="username">
                  <input name="secretValue" type="password" autocomplete="current-password">
                  <button type="submit">登录</button>
                </form></body></html>""",
                content_type="text/html; charset=utf-8",
            )
            return
        if parsed.path == "/api/traditional-items":
            if self.headers.get("Cookie") != "session=traditional-user":
                self._send({"error": "unauthorized"}, status=401)
                return
            self._send({"payload": {"items": [{"name": "pump-1", "status": "running"}]}})
            return
        self._send({"error": "not found"}, status=404)

    def do_POST(self):
        path = urlsplit(self.path).path
        if path == "/api/enterprise-login":
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            if body != {"loginAccount": "enterprise-user", "userPwd": "enterprise-pass"}:
                self._send(
                    {"code": 401, "message": "账号或密码错误"},
                    status=401,
                    headers={"Access-Control-Allow-Origin": type(self).enterprise_page_origin},
                )
                return
            self._send(
                {"code": 200, "data": {"token": self.enterprise_token}},
                content_type="text/plain; charset=utf-8",
                headers={"Access-Control-Allow-Origin": type(self).enterprise_page_origin},
            )
            return
        if path == "/traditional-session":
            length = int(self.headers.get("Content-Length") or 0)
            body = parse_qs(self.rfile.read(length).decode("utf-8")) if length else {}
            if body != {"employeeId": ["traditional-user"], "secretValue": ["traditional-pass"]}:
                self._send({"error": "unauthorized"}, status=401)
                return
            self._send(
                """<!doctype html><html><body>
                <button id="query">查询数据</button>
                <script>document.querySelector("#query").onclick = () => fetch("/api/traditional-items");</script>
                </body></html>""",
                content_type="text/html; charset=utf-8",
                headers={"Set-Cookie": "session=traditional-user; HttpOnly; SameSite=Lax"},
            )
            return
        if path == "/api/complex-login":
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            if body != {"username": "complex-user", "password": "complex-pass"}:
                self._send({"error": "unauthorized"}, status=401)
                return
            self._send({"access_token": self.complex_token, "token_type": "bearer"})
            return
        if path == "/api/equipment-search":
            if self.headers.get("Authorization") != f"Bearer {self.complex_token}":
                self._send({"error": "unauthorized"}, status=401)
                return
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            page = int(body.get("pageNo") or 1)
            rows = [{
                "equipmentId": f"EQ-{page}",
                "equipmentName": f"Lift Pump {page}",
                "departmentId": str(body.get("departmentId") or "D-OPS"),
                "status": "running",
            }]
            self._send({"payload": {"records": rows}, "pagination": {"pageNo": page, "pageSize": 1, "total": 2}})
            return
        if path != "/api/login":
            self._send({"error": "not found"}, status=404)
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        if body != {"username": "water-user", "password": "water-pass"}:
            self._send({"error": "unauthorized"}, status=401)
            return
        self._send({"access_token": self.token, "token_type": "bearer"})

    def do_OPTIONS(self):
        if urlsplit(self.path).path in {"/api/enterprise-login", "/api/enterprise-levels"}:
            self._send(
                "",
                status=204,
                content_type="text/plain; charset=utf-8",
                headers={
                    "Access-Control-Allow-Origin": type(self).enterprise_page_origin,
                    "Access-Control-Allow-Headers": "Content-Type, Authorization",
                    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                },
            )
            return
        self._send({"error": "not found"}, status=404)

    def do_DELETE(self):
        if urlsplit(self.path).path == "/api/equipment-delete":
            type(self).write_requests += 1
            self._send({"deleted": True})
            return
        self._send({"error": "not found"}, status=404)


@pytest.mark.integration
def test_real_browser_learns_form_login_and_water_level_request(tmp_path, monkeypatch):
    if not _playwright_available():
        pytest.skip("Playwright or system Chrome is not installed")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _WaterSpaHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}/app"
    tokens = set_session_vars(user_id="u1001", session_id="browser-integration")
    try:
        registered = json.loads(plugin._handle({
            "action": "register_system",
            "system_id": "water-spa",
            "name": "A Water Plant",
            "base_url": base_url,
            "auth_type": "form",
            "username": "water-user",
            "password": "water-pass",
        }, admin_authorized=True))
        assert registered["success"] is True

        discovered = json.loads(plugin._handle({
            "action": "discover_openapi",
            "system_id": "water-spa",
        }, admin_authorized=True))
        assert discovered["success"] is True
        assert discovered["source"] == "playwright-network"
        assert discovered["operations"][0]["rows_path"] == "data.series"

        queried = json.loads(plugin._handle({
            "action": "auto_query",
            "system_id": "water-spa",
            "query": "把近七天水位数据以表格形式列举出来",
        }))
        assert queried["success"] is True
        assert queried["data"][0]["waterLevel"] == 2.52
        expected_start = (datetime.now().astimezone().date() - timedelta(days=6)).isoformat()
        assert queried["resolved_params"]["startTime"] == expected_start
        assert "integration-water-token" not in (
            tmp_path / "business_systems.json"
        ).read_text(encoding="utf-8")
    finally:
        clear_session_vars(tokens)
        server.shutdown()
        server.server_close()


@pytest.mark.integration
def test_playwright_confirms_login_and_explores_spa_menu_items(tmp_path, monkeypatch):
    if not _playwright_available():
        pytest.skip("Playwright or system Chrome is not installed")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    _WaterSpaHandler.write_requests = 0
    page_server = ThreadingHTTPServer(("127.0.0.1", 0), _WaterSpaHandler)
    api_server = ThreadingHTTPServer(("127.0.0.1", 0), _WaterSpaHandler)
    page_thread = threading.Thread(target=page_server.serve_forever, daemon=True)
    api_thread = threading.Thread(target=api_server.serve_forever, daemon=True)
    page_thread.start()
    api_thread.start()
    page_origin = f"http://127.0.0.1:{page_server.server_port}"
    api_origin = f"http://127.0.0.1:{api_server.server_port}"
    _WaterSpaHandler.enterprise_page_origin = page_origin
    _WaterSpaHandler.enterprise_api_origin = api_origin
    base_url = f"{page_origin}/enterprise"
    tokens = set_session_vars(user_id="u1001", session_id="enterprise-playwright-integration")
    try:
        registered = json.loads(plugin._handle({
            "action": "register_system",
            "system_id": "enterprise-spa",
            "name": "Enterprise SPA",
            "base_url": base_url,
            "auth_type": "form",
            "username": "enterprise-user",
            "password": "enterprise-pass",
        }, admin_authorized=True))
        assert registered["success"] is True

        discovered = json.loads(plugin._handle({
            "action": "discover_openapi",
            "system_id": "enterprise-spa",
        }, admin_authorized=True))
        assert discovered["success"] is True
        assert discovered["source"] == "playwright-network"
        assert discovered["operations"][0]["path"].endswith("/api/enterprise-levels")
        coverage = discovered["report"]["module_coverage"]
        assert any(item["source"] == "permission" and item["module"] == "现场监控" for item in coverage)
        assert any(item["source"] == "dom" and item["module"] == "水系监控" for item in coverage)

        stored = plugin._shared_profiles()["enterprise-spa"]
        assert stored.connector_config["login_path"].endswith("/api/enterprise-login")
        assert stored.connector_config["login_encoding"] == "json"
        assert stored.connector_config["username_field"] == "loginAccount"
        assert stored.connector_config["password_field"] == "userPwd"
        assert stored.connector_config["token_path"] == "data.token"
        assert stored.connector_config["api_origins"] == [api_origin]

        queried = json.loads(plugin._handle({
            "action": "auto_query",
            "system_id": "enterprise-spa",
            "query": "查询水位数据",
        }))
        assert queried["success"] is True
        assert queried["data"][0]["waterLevel"] == 31.26
        assert _WaterSpaHandler.write_requests == 0
    finally:
        clear_session_vars(tokens)
        page_server.shutdown()
        page_server.server_close()
        api_server.shutdown()
        api_server.server_close()


@pytest.mark.integration
def test_real_browser_reinstalls_capture_after_traditional_form_navigation(tmp_path, monkeypatch):
    if not _playwright_available():
        pytest.skip("Playwright or system Chrome is not installed")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _WaterSpaHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}/traditional-login"
    tokens = set_session_vars(user_id="u1001", session_id="traditional-form-integration")
    try:
        registered = json.loads(plugin._handle({
            "action": "register_system",
            "system_id": "traditional-form",
            "name": "Traditional Form",
            "base_url": base_url,
            "auth_type": "form",
            "username": "traditional-user",
            "password": "traditional-pass",
        }, admin_authorized=True))
        assert registered["success"] is True

        discovered = json.loads(plugin._handle({
            "action": "discover_openapi",
            "system_id": "traditional-form",
        }, admin_authorized=True))
        assert discovered["success"] is True
        assert discovered["source"] == "playwright-network"
        assert discovered["operations"][0]["rows_path"] == "payload.items"

        queried = json.loads(plugin._handle({
            "action": "auto_query",
            "system_id": "traditional-form",
            "query": "查询数据",
        }))
        assert queried["success"] is True
        assert queried["data"] == [{"name": "pump-1", "status": "running"}]
    finally:
        clear_session_vars(tokens)
        server.shutdown()
        server.server_close()


@pytest.mark.integration
def test_playwright_discovers_post_query_dependencies_and_skips_write_actions(tmp_path, monkeypatch):
    if not _playwright_available():
        pytest.skip("Playwright or system Chrome is not installed")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plugin = _load_plugin()
    _WaterSpaHandler.write_requests = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), _WaterSpaHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}/complex"
    tokens = set_session_vars(user_id="u1001", session_id="complex-playwright-integration")
    try:
        registered = json.loads(plugin._handle({
            "action": "register_system",
            "system_id": "complex-spa",
            "name": "Complex SPA",
            "base_url": base_url,
            "auth_type": "form",
            "username": "complex-user",
            "password": "complex-pass",
        }, admin_authorized=True))
        assert registered["success"] is True

        started = json.loads(plugin._handle({
            "action": "start_discovery",
            "system_id": "complex-spa",
        }, admin_authorized=True))
        assert started["success"] is True
        job_id = started["job"]["id"]
        deadline = time.time() + 25
        job = started["job"]
        while time.time() < deadline and job["status"] in {"queued", "running", "cancelling"}:
            time.sleep(0.1)
            job = json.loads(plugin._handle({
                "action": "get_discovery_job",
                "job_id": job_id,
            }, admin_authorized=True))["job"]
        assert job["status"] == "completed"
        assert job["operation_count"] == 3
        listed = json.loads(plugin._handle({
            "action": "list_operations",
            "system_id": "complex-spa",
        }))
        operations = listed["operations"]
        search = next(item for item in operations if "equipment-search" in item["path"])
        detail = next(item for item in operations if "equipment-detail" in item["path"])
        departments = next(item for item in operations if "departments" in item["path"])
        assert search["method"] == "POST"
        assert search["request_encoding"] == "json"
        assert departments["id"] in search["dependencies"]
        assert search["id"] in detail["dependencies"]

        queried = json.loads(plugin._handle({
            "action": "auto_query",
            "system_id": "complex-spa",
            "query": "查询设备台账",
        }))
        assert queried["success"] is True
        assert queried["selected_operation"]["method"] == "POST"
        assert len(queried["data"]) == 2
        assert _WaterSpaHandler.write_requests == 0
    finally:
        clear_session_vars(tokens)
        server.shutdown()
        server.server_close()
