import importlib.util
import json
import sys
import threading
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from gateway.session_context import clear_session_vars, set_session_vars
from tools.browser_tool import _chromium_installed


PLUGIN_DIR = Path(__file__).parents[2] / "deploy" / "hermes-home" / "plugins" / "business-systems"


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

    def log_message(self, _format, *_args):
        pass

    def _send(self, body, *, status=200, content_type="application/json"):
        encoded = body.encode("utf-8") if isinstance(body, str) else json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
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
        self._send({"error": "not found"}, status=404)

    def do_POST(self):
        if urlsplit(self.path).path != "/api/login":
            self._send({"error": "not found"}, status=404)
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        if body != {"username": "water-user", "password": "water-pass"}:
            self._send({"error": "unauthorized"}, status=401)
            return
        self._send({"access_token": self.token, "token_type": "bearer"})


@pytest.mark.integration
def test_real_browser_learns_form_login_and_water_level_request(tmp_path, monkeypatch):
    if not _chromium_installed():
        pytest.skip("Chromium is not installed")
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
        }))
        assert registered["success"] is True

        discovered = json.loads(plugin._handle({
            "action": "discover_openapi",
            "system_id": "water-spa",
        }))
        assert discovered["success"] is True
        assert discovered["source"] == "browser-network"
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
