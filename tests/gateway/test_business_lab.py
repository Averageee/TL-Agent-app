import asyncio
import base64
import json

from aiohttp import web

from gateway.business_lab import BusinessLab


class _Request:
    def __init__(self, tail, *, method="GET", headers=None, query=None, body=None):
        self.match_info = {"tail": tail}
        self.method = method
        self.headers = headers or {}
        self.query = query or {}
        self._body = body or {}

    async def json(self):
        return self._body


def _json(response):
    return json.loads(response.text)


def _allow_admin(_request):
    return "admin", None


def test_lab_crm_basic_openapi_and_pagination():
    lab = BusinessLab()
    authorization = "Basic " + base64.b64encode(b"crm_reader:LabCrm-2026!").decode("ascii")
    openapi = asyncio.run(lab.handle(
        _Request("crm/openapi.json", headers={"Authorization": authorization}),
        _allow_admin,
    ))
    customers = asyncio.run(lab.handle(
        _Request(
            "crm/customers",
            headers={"Authorization": authorization},
            query={"region": "华东", "page": "1", "page_size": "1"},
        ),
        _allow_admin,
    ))

    assert openapi.status == 200
    assert "/customers" in _json(openapi)["paths"]
    assert customers.status == 200
    assert len(_json(customers)["data"]["customers"]) == 1
    assert _json(customers)["pagination"]["total"] == 2


def test_lab_inventory_login_and_bearer_query():
    lab = BusinessLab()
    login = asyncio.run(lab.handle(
        _Request(
            "inventory/login",
            method="POST",
            body={"username": "inventory_reader", "password": "LabInventory-2026!"},
        ),
        _allow_admin,
    ))
    token = _json(login)["access_token"]
    items = asyncio.run(lab.handle(
        _Request(
            "inventory/items",
            headers={"Authorization": f"Bearer {token}"},
            query={"warehouse": "广州中心仓"},
        ),
        _allow_admin,
    ))

    assert login.status == 200
    assert items.status == 200
    assert len(_json(items)["payload"]["stock"]) == 2


def test_lab_assets_api_key_and_fault_control():
    lab = BusinessLab()
    devices = asyncio.run(lab.handle(
        _Request(
            "assets/devices",
            headers={"X-Lab-API-Key": "lab-assets-key-2026"},
            query={"status": "running"},
        ),
        _allow_admin,
    ))
    fault = asyncio.run(lab.handle(
        _Request(
            "control/fault",
            method="POST",
            body={"system": "assets", "mode": "server_error"},
        ),
        _allow_admin,
    ))
    failed = asyncio.run(lab.handle(
        _Request("assets/devices", headers={"X-Lab-API-Key": "lab-assets-key-2026"}),
        _allow_admin,
    ))
    logs = asyncio.run(lab.handle(_Request("control/logs"), _allow_admin))

    assert devices.status == 200
    assert len(_json(devices)["result"]["devices"]) == 3
    assert fault.status == 200
    assert failed.status == 500
    serialized_logs = json.dumps(_json(logs))
    assert "lab-assets-key-2026" not in serialized_logs
    assert "Authorization" not in serialized_logs


def test_lab_water_form_login_and_date_range_query():
    lab = BusinessLab()
    login = asyncio.run(lab.handle(
        _Request(
            "water/login",
            method="POST",
            body={"username": "water_reader", "password": "LabWater-2026!"},
        ),
        _allow_admin,
    ))
    token = _json(login)["access_token"]
    levels = asyncio.run(lab.handle(
        _Request(
            "water/levels",
            headers={"Authorization": f"Bearer {token}"},
            query={"startTime": "2026-07-15", "endTime": "2026-07-21", "pageSize": "50"},
        ),
        _allow_admin,
    ))

    assert login.status == 200
    assert levels.status == 200
    assert len(_json(levels)["data"]["series"]) == 7
    assert _json(levels)["data"]["series"][0]["waterLevel"] == 2.31


def test_lab_water_control_summary_uses_nginx_spa_origin():
    lab = BusinessLab()
    summary = asyncio.run(lab.handle(_Request("control/summary"), _allow_admin))

    water = next(item for item in _json(summary)["systems"] if item["id"] == "lab-water")
    assert water["page"] == "/lab/water"
    assert water["agentBaseUrl"] == "http://127.0.0.1/lab/water"


def test_lab_control_requires_admin():
    lab = BusinessLab()
    unauthorized = web.json_response({"error": "admin required"}, status=401)

    response = asyncio.run(lab.handle(
        _Request("control/summary"),
        lambda _request: (None, unauthorized),
    ))

    assert response.status == 401
