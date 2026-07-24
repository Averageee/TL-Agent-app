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


def _rows_at(payload, path):
    current = payload
    for part in path.split("."):
        current = current[part]
    return current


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


def test_lab_water_plants_each_expose_three_read_only_operations():
    lab = BusinessLab()
    plants = {
        "water": {
            "credentials": ("water_reader", "LabWater-2026!"),
            "operations": {
                "levels": ("data.series", 7),
                "pump-stations": ("data.pumpStations", 3),
                "flows": ("data.flowReadings", 7),
            },
        },
        "water-b": {
            "credentials": ("water_b_reader", "LabWaterB-2026!"),
            "operations": {
                "levels": ("payload.levelHistory", 7),
                "pump-stations": ("payload.stations", 4),
                "quality": ("payload.qualitySamples", 7),
            },
        },
        "water-c": {
            "credentials": ("water_c_reader", "LabWaterC-2026!"),
            "operations": {
                "reservoir-levels": ("result.reservoirLevels", 7),
                "flows": ("result.flowSeries", 7),
                "energy": ("result.energyMeters", 7),
            },
        },
        "water-d": {
            "credentials": ("water_d_reader", "LabWaterD-2026!"),
            "operations": {
                "tank-levels": ("metrics.waterLevelDaily", 7),
                "pressures": ("data.pressureHistory", 7),
                "alarms": ("records", 4),
            },
        },
    }

    for system, plant in plants.items():
        username, password = plant["credentials"]
        login = asyncio.run(lab.handle(
            _Request(
                f"{system}/login",
                method="POST",
                body={"username": username, "password": password},
            ),
            _allow_admin,
        ))
        assert login.status == 200
        token = _json(login)["access_token"]
        for operation, (rows_path, expected_count) in plant["operations"].items():
            response = asyncio.run(lab.handle(
                _Request(
                    f"{system}/{operation}",
                    headers={"Authorization": f"Bearer {token}"},
                    query={"startTime": "2026-07-15", "endTime": "2026-07-21", "pageSize": "50"},
                ),
                _allow_admin,
            ))
            assert response.status == 200
            assert len(_rows_at(_json(response), rows_path)) == expected_count

    assert _rows_at(_json(asyncio.run(lab.handle(
        _Request(
            "water/levels",
            headers={"Authorization": "Bearer lab-water-token-2026"},
        ),
        _allow_admin,
    ))), "data.series")[0]["waterLevel"] == 2.31


def test_lab_complex_system_exposes_dictionary_post_query_and_detail():
    lab = BusinessLab()
    login = asyncio.run(lab.handle(
        _Request(
            "complex/login",
            method="POST",
            body={"username": "complex_reader", "password": "LabComplex-2026!"},
        ),
        _allow_admin,
    ))
    token = _json(login)["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    departments = asyncio.run(lab.handle(
        _Request("complex/departments", headers=headers),
        _allow_admin,
    ))
    equipment = asyncio.run(lab.handle(
        _Request(
            "complex/equipment-search",
            method="POST",
            headers=headers,
            body={"departmentId": "D-OPS", "keyword": "", "pageNo": 1, "pageSize": 1},
        ),
        _allow_admin,
    ))
    equipment_id = _json(equipment)["payload"]["records"][0]["equipmentId"]
    detail = asyncio.run(lab.handle(
        _Request(
            "complex/equipment-detail",
            headers=headers,
            query={"equipmentId": equipment_id},
        ),
        _allow_admin,
    ))

    assert login.status == 200
    assert len(_json(departments)["data"]["departments"]) == 2
    assert _json(equipment)["pagination"] == {"pageNo": 1, "pageSize": 1, "total": 2}
    assert _json(detail)["data"]["records"][0]["equipmentId"] == equipment_id


def test_lab_water_plants_expose_thirty_days_of_comparable_level_data():
    lab = BusinessLab()
    plants = {
        "water": ("water_reader", "LabWater-2026!", "levels", "data.series", "waterLevel"),
        "water-b": ("water_b_reader", "LabWaterB-2026!", "levels", "payload.levelHistory", "levelMeters"),
        "water-c": ("water_c_reader", "LabWaterC-2026!", "reservoir-levels", "result.reservoirLevels", "level"),
        "water-d": ("water_d_reader", "LabWaterD-2026!", "tank-levels", "metrics.waterLevelDaily", "currentDepthMeters"),
    }

    for system, (username, password, operation, rows_path, value_field) in plants.items():
        login = asyncio.run(lab.handle(
            _Request(f"{system}/login", method="POST", body={"username": username, "password": password}),
            _allow_admin,
        ))
        token = _json(login)["access_token"]
        response = asyncio.run(lab.handle(
            _Request(
                f"{system}/{operation}",
                headers={"Authorization": f"Bearer {token}"},
                query={"startTime": "2026-06-23", "endTime": "2026-07-22", "pageSize": "50"},
            ),
            _allow_admin,
        ))
        rows = _rows_at(_json(response), rows_path)
        assert len(rows) == 30
        assert all(isinstance(row[value_field], float) for row in rows)

    d_rows = _rows_at(_json(asyncio.run(lab.handle(
        _Request(
            "water-d/tank-levels",
            headers={"Authorization": "Bearer lab-water-d-token-2026"},
        ),
        _allow_admin,
    ))), "metrics.waterLevelDaily")
    assert min(row["currentDepthMeters"] for row in d_rows) < d_rows[0]["lowerControlMeters"]


def test_lab_water_control_summary_uses_nginx_spa_origin():
    lab = BusinessLab()
    summary = asyncio.run(lab.handle(_Request("control/summary"), _allow_admin))

    water_systems = [item for item in _json(summary)["systems"] if item["id"].startswith("lab-water")]
    assert [item["id"] for item in water_systems] == ["lab-water", "lab-water-b", "lab-water-c", "lab-water-d"]
    assert [item["agentBaseUrl"] for item in water_systems] == [
        "http://127.0.0.1/lab/water",
        "http://127.0.0.1/lab/water-b",
        "http://127.0.0.1/lab/water-c",
        "http://127.0.0.1/lab/water-d",
    ]
    assert all(len(item["operations"]) == 3 for item in water_systems)
    assert water_systems[-1]["operations"][0] == {
        "label": "调蓄池水位",
        "path": "/lab-api/water-d/tank-levels",
        "rowsPath": "metrics.waterLevelDaily",
    }


def test_lab_control_requires_admin():
    lab = BusinessLab()
    unauthorized = web.json_response({"error": "admin required"}, status=401)

    response = asyncio.run(lab.handle(
        _Request("control/summary"),
        lambda _request: (None, unauthorized),
    ))

    assert response.status == 401
