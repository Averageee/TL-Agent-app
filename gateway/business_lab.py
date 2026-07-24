"""In-memory heterogeneous business-system lab for development acceptance."""

from __future__ import annotations

import asyncio
import base64
import hmac
import threading
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict

from aiohttp import web


_CRM_USER = "crm_reader"
_CRM_PASSWORD = "LabCrm-2026!"
_INVENTORY_USER = "inventory_reader"
_INVENTORY_PASSWORD = "LabInventory-2026!"
_INVENTORY_TOKEN = "lab-inventory-token-2026"
_ASSETS_API_KEY = "lab-assets-key-2026"
_COMPLEX_USER = "complex_reader"
_COMPLEX_PASSWORD = "LabComplex-2026!"
_COMPLEX_TOKEN = "lab-complex-token-2026"
_FAULT_MODES = {"healthy", "slow", "unauthorized", "server_error"}
_WATER_DATES = [f"2026-07-{day:02d} 08:00:00" for day in range(15, 22)]
_WATER_MONTH_DATES = [
    (datetime(2026, 6, 23, 8) + timedelta(days=offset)).strftime("%Y-%m-%d %H:%M:%S")
    for offset in range(30)
]

_CRM_CUSTOMERS = [
    {"customerId": "C-1001", "customerName": "北辰制造", "region": "华东", "accountHealth": "healthy", "annualValue": 128.5},
    {"customerId": "C-1002", "customerName": "远航物流", "region": "华南", "accountHealth": "watch", "annualValue": 86.2},
    {"customerId": "C-1003", "customerName": "青岚科技", "region": "华东", "accountHealth": "healthy", "annualValue": 156.8},
    {"customerId": "C-1004", "customerName": "恒信零售", "region": "华北", "accountHealth": "risk", "annualValue": 48.3},
    {"customerId": "C-1005", "customerName": "澄川能源", "region": "西南", "accountHealth": "healthy", "annualValue": 201.4},
    {"customerId": "C-1006", "customerName": "星港食品", "region": "华南", "accountHealth": "watch", "annualValue": 73.9},
]

_INVENTORY_ITEMS = [
    {"sku": "SKU-AX12", "displayName": "工业网关", "warehouse": "上海一仓", "stockState": "normal", "availableQty": 84},
    {"sku": "SKU-BP30", "displayName": "压力传感器", "warehouse": "上海一仓", "stockState": "low", "availableQty": 12},
    {"sku": "SKU-CT08", "displayName": "控制模块", "warehouse": "广州中心仓", "stockState": "normal", "availableQty": 46},
    {"sku": "SKU-DV44", "displayName": "电动阀执行器", "warehouse": "广州中心仓", "stockState": "out", "availableQty": 0},
    {"sku": "SKU-EP16", "displayName": "边缘计算终端", "warehouse": "成都备件仓", "stockState": "normal", "availableQty": 25},
    {"sku": "SKU-FL09", "displayName": "流量计", "warehouse": "成都备件仓", "stockState": "low", "availableQty": 7},
]

_ASSET_DEVICES = [
    {"assetCode": "A-001", "assetName": "空压机组", "siteName": "东区工厂", "lifecycleState": "running", "utilizationRate": 82.4},
    {"assetCode": "A-002", "assetName": "冷却塔", "siteName": "东区工厂", "lifecycleState": "maintenance", "utilizationRate": 61.2},
    {"assetCode": "A-003", "assetName": "配电柜", "siteName": "南区基地", "lifecycleState": "running", "utilizationRate": 76.9},
    {"assetCode": "A-004", "assetName": "循环水泵", "siteName": "南区基地", "lifecycleState": "alarm", "utilizationRate": 94.1},
    {"assetCode": "A-005", "assetName": "蒸汽锅炉", "siteName": "西区园区", "lifecycleState": "running", "utilizationRate": 68.7},
    {"assetCode": "A-006", "assetName": "除尘风机", "siteName": "西区园区", "lifecycleState": "idle", "utilizationRate": 14.6},
]

_WATER_A_LEVELS = [
    {"stationName": "进水泵房", "collectTime": time, "waterLevel": level, "unit": "m"}
    for time, level in zip(_WATER_MONTH_DATES, [
        2.31, 2.34, 2.29, 2.36, 2.41, 2.38, 2.43, 2.46, 2.44, 2.49,
        2.52, 2.48, 2.55, 2.58, 2.54, 2.60, 2.63, 2.59, 2.66, 2.61,
        2.57, 2.64, 2.68, 2.62, 2.58, 2.53, 2.56, 2.60, 2.57, 2.59,
    ])
]
_WATER_A_PUMPS = [
    {"stationId": "A-PS-01", "stationName": "取水泵站", "pumpCount": 5, "runningPumpCount": 3, "status": "running"},
    {"stationId": "A-PS-02", "stationName": "送水泵房", "pumpCount": 6, "runningPumpCount": 4, "status": "running"},
    {"stationId": "A-PS-03", "stationName": "加压泵站", "pumpCount": 4, "runningPumpCount": 2, "status": "standby"},
]
_WATER_A_FLOWS = [
    {"collectTime": time, "inletFlow": inlet, "outletFlow": outlet, "unit": "m3/h"}
    for time, inlet, outlet in zip(
        _WATER_DATES,
        [1280, 1325, 1308, 1362, 1410, 1388, 1396],
        [1218, 1261, 1247, 1295, 1342, 1321, 1328],
    )
]

_WATER_B_LEVELS = [
    {
        "site": "北区清水池",
        "sampledAt": time,
        "levelMeters": level,
        "capacityPercent": round(level / 5.2 * 100),
    }
    for time, level in zip(_WATER_MONTH_DATES, [
        3.82, 3.78, 3.75, 3.80, 3.86, 3.89, 3.85, 3.91, 3.95, 3.92,
        3.98, 4.02, 3.99, 4.05, 4.08, 4.03, 3.97, 3.94, 3.90, 3.88,
        3.84, 3.87, 3.91, 3.96, 4.00, 3.98, 3.93, 3.89, 3.92, 3.95,
    ])
]
_WATER_B_PUMPS = [
    {"code": "B-P01", "name": "东城加压站", "pumpTotal": 4, "pumpsOnline": 3, "serviceArea": "东城片区"},
    {"code": "B-P02", "name": "高新加压站", "pumpTotal": 5, "pumpsOnline": 4, "serviceArea": "高新区"},
    {"code": "B-P03", "name": "滨河加压站", "pumpTotal": 3, "pumpsOnline": 2, "serviceArea": "滨河片区"},
    {"code": "B-P04", "name": "南城加压站", "pumpTotal": 4, "pumpsOnline": 2, "serviceArea": "南城片区"},
]
_WATER_B_QUALITY = [
    {"sampledAt": time, "turbidityNTU": turbidity, "phValue": ph, "residualChlorineMgL": chlorine, "qualified": True}
    for time, turbidity, ph, chlorine in zip(
        _WATER_DATES,
        [0.24, 0.22, 0.27, 0.25, 0.21, 0.23, 0.26],
        [7.31, 7.28, 7.35, 7.33, 7.29, 7.32, 7.34],
        [0.48, 0.45, 0.46, 0.50, 0.47, 0.49, 0.51],
    )
]

_WATER_C_LEVELS = [
    {"reservoir": "二期清水池", "timestamp": time, "level": level, "highLimit": 5.2, "lowLimit": 2.4}
    for time, level in zip(_WATER_MONTH_DATES, [
        4.05, 4.08, 4.12, 4.09, 4.15, 4.18, 4.22, 4.19, 4.25, 4.29,
        4.27, 4.33, 4.37, 4.35, 4.41, 4.45, 4.42, 4.48, 4.52, 4.49,
        4.55, 4.58, 4.54, 4.60, 4.62, 4.57, 4.53, 4.56, 4.59, 4.61,
    ])
]
_WATER_C_FLOWS = [
    {"timestamp": time, "rawWaterM3h": raw, "supplyWaterM3h": supply, "recoveryRate": recovery}
    for time, raw, supply, recovery in zip(
        _WATER_DATES,
        [980, 1015, 1002, 1040, 1068, 1052, 1076],
        [936, 968, 956, 993, 1019, 1004, 1027],
        [95.5, 95.4, 95.4, 95.5, 95.4, 95.4, 95.4],
    )
]
_WATER_C_ENERGY = [
    {"station": "原水提升泵房", "meterTime": time, "electricityKwh": electricity, "specificEnergyKwhPerM3": specific}
    for time, electricity, specific in zip(
        _WATER_DATES,
        [4120, 4215, 4188, 4306, 4372, 4328, 4395],
        [0.184, 0.185, 0.184, 0.186, 0.185, 0.185, 0.186],
    )
]

_WATER_D_LEVELS = [
    {
        "tankLabel": "西郊调蓄池",
        "recordedAt": time,
        "currentDepthMeters": level,
        "upperControlMeters": 3.6,
        "lowerControlMeters": 2.8,
    }
    for time, level in zip(_WATER_MONTH_DATES, [
        3.18, 3.14, 3.09, 3.12, 3.20, 3.24, 3.19, 3.27, 3.31, 3.28,
        3.35, 3.38, 3.33, 3.29, 3.22, 3.16, 3.10, 3.04, 2.98, 2.92,
        2.68, 2.88, 2.96, 3.05, 3.12, 3.20, 3.26, 3.31, 3.37, 3.42,
    ])
]
_WATER_D_PRESSURES = [
    {"monitorPoint": "西郊主干管", "measuredAt": time, "pressureMpa": pressure, "targetMpa": 0.36}
    for time, pressure in zip(_WATER_DATES, [0.35, 0.36, 0.34, 0.37, 0.36, 0.35, 0.36])
]
_WATER_D_ALARMS = [
    {"alarmId": "D-AL-101", "alarmTime": "2026-07-18 03:12:00", "alarmType": "pressure_low", "severity": "warning", "status": "resolved"},
    {"alarmId": "D-AL-102", "alarmTime": "2026-07-19 14:35:00", "alarmType": "pump_temperature", "severity": "warning", "status": "resolved"},
    {"alarmId": "D-AL-103", "alarmTime": "2026-07-20 09:06:00", "alarmType": "frequency_converter", "severity": "critical", "status": "processing"},
    {"alarmId": "D-AL-104", "alarmTime": "2026-07-21 06:48:00", "alarmType": "reservoir_level_high", "severity": "info", "status": "open"},
]

_COMPLEX_DEPARTMENTS = [
    {"departmentId": "D-OPS", "departmentName": "运行管理部"},
    {"departmentId": "D-MNT", "departmentName": "设备维修部"},
]
_COMPLEX_EQUIPMENT = [
    {"equipmentId": "EQ-1001", "equipmentName": "一号提升泵", "departmentId": "D-OPS", "status": "running", "lastInspectionDate": "2026-07-21"},
    {"equipmentId": "EQ-1002", "equipmentName": "二号提升泵", "departmentId": "D-OPS", "status": "maintenance", "lastInspectionDate": "2026-07-20"},
    {"equipmentId": "EQ-2001", "equipmentName": "高压配电柜", "departmentId": "D-MNT", "status": "running", "lastInspectionDate": "2026-07-19"},
    {"equipmentId": "EQ-2002", "equipmentName": "备用发电机", "departmentId": "D-MNT", "status": "standby", "lastInspectionDate": "2026-07-18"},
]

_WATER_PLANTS = {
    "water": {
        "id": "lab-water",
        "name": "A 水厂运行监测系统",
        "page": "/lab/water",
        "username": "water_reader",
        "password": "LabWater-2026!",
        "token": "lab-water-token-2026",
        "operations": {
            "levels": {"label": "水位历史", "rows_path": "data.series", "rows": _WATER_A_LEVELS, "time_field": "collectTime"},
            "pump-stations": {"label": "泵站清单", "rows_path": "data.pumpStations", "rows": _WATER_A_PUMPS},
            "flows": {"label": "进出厂流量", "rows_path": "data.flowReadings", "rows": _WATER_A_FLOWS, "time_field": "collectTime"},
        },
    },
    "water-b": {
        "id": "lab-water-b",
        "name": "B 水厂运行监测系统",
        "page": "/lab/water-b",
        "username": "water_b_reader",
        "password": "LabWaterB-2026!",
        "token": "lab-water-b-token-2026",
        "operations": {
            "levels": {"label": "清水池水位", "rows_path": "payload.levelHistory", "rows": _WATER_B_LEVELS, "time_field": "sampledAt"},
            "pump-stations": {"label": "泵站数量", "rows_path": "payload.stations", "rows": _WATER_B_PUMPS},
            "quality": {"label": "出厂水质", "rows_path": "payload.qualitySamples", "rows": _WATER_B_QUALITY, "time_field": "sampledAt"},
        },
    },
    "water-c": {
        "id": "lab-water-c",
        "name": "C 水厂运行监测系统",
        "page": "/lab/water-c",
        "username": "water_c_reader",
        "password": "LabWaterC-2026!",
        "token": "lab-water-c-token-2026",
        "operations": {
            "reservoir-levels": {"label": "清水池液位", "rows_path": "result.reservoirLevels", "rows": _WATER_C_LEVELS, "time_field": "timestamp"},
            "flows": {"label": "产供水流量", "rows_path": "result.flowSeries", "rows": _WATER_C_FLOWS, "time_field": "timestamp"},
            "energy": {"label": "泵房能耗", "rows_path": "result.energyMeters", "rows": _WATER_C_ENERGY, "time_field": "meterTime"},
        },
    },
    "water-d": {
        "id": "lab-water-d",
        "name": "D 水厂运行监测系统",
        "page": "/lab/water-d",
        "username": "water_d_reader",
        "password": "LabWaterD-2026!",
        "token": "lab-water-d-token-2026",
        "operations": {
            "tank-levels": {"label": "调蓄池水位", "rows_path": "metrics.waterLevelDaily", "rows": _WATER_D_LEVELS, "time_field": "recordedAt"},
            "pressures": {"label": "管网压力", "rows_path": "data.pressureHistory", "rows": _WATER_D_PRESSURES, "time_field": "measuredAt"},
            "alarms": {"label": "运行告警", "rows_path": "records", "rows": _WATER_D_ALARMS, "time_field": "alarmTime"},
        },
    },
}


def _page(items: list[Dict[str, Any]], page: int, page_size: int) -> tuple[list[Dict[str, Any]], int]:
    safe_page = max(1, page)
    safe_size = max(1, min(100, page_size))
    start = (safe_page - 1) * safe_size
    return items[start:start + safe_size], len(items)


class BusinessLab:
    """Fixed, fake systems used to validate connectors without customer data."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._logs: deque[Dict[str, Any]] = deque(maxlen=200)
        self._faults = {
            **{system: "healthy" for system in ("crm", "inventory", "assets", "complex")},
            **{system: "healthy" for system in _WATER_PLANTS},
        }

    def _record(self, system: str, operation: str, status: int, auth_type: str) -> None:
        with self._lock:
            self._logs.appendleft({
                "time": datetime.now(timezone.utc).isoformat(),
                "system": system,
                "operation": operation,
                "status": status,
                "authType": auth_type,
            })

    async def _fault_response(self, system: str, operation: str, auth_type: str):
        with self._lock:
            mode = self._faults.get(system, "healthy")
        if mode == "slow":
            await asyncio.sleep(1.2)
            return None
        if mode == "unauthorized":
            self._record(system, operation, 401, auth_type)
            return web.json_response({"error": "lab fault: unauthorized"}, status=401)
        if mode == "server_error":
            self._record(system, operation, 500, auth_type)
            return web.json_response({"error": "lab fault: server error"}, status=500)
        return None

    @staticmethod
    def _basic_ok(request: web.Request) -> bool:
        raw = str(request.headers.get("Authorization") or "")
        if not raw.startswith("Basic "):
            return False
        try:
            decoded = base64.b64decode(raw[6:], validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return False
        expected = f"{_CRM_USER}:{_CRM_PASSWORD}"
        return hmac.compare_digest(decoded, expected)

    @staticmethod
    def _bearer_ok(request: web.Request) -> bool:
        raw = str(request.headers.get("Authorization") or "")
        return hmac.compare_digest(raw, f"Bearer {_INVENTORY_TOKEN}")

    @staticmethod
    def _api_key_ok(request: web.Request) -> bool:
        return hmac.compare_digest(str(request.headers.get("X-Lab-API-Key") or ""), _ASSETS_API_KEY)

    async def _crm(self, request: web.Request, operation: str) -> web.Response:
        fault = await self._fault_response("crm", operation, "basic")
        if fault is not None:
            return fault
        if not self._basic_ok(request):
            self._record("crm", operation, 401, "basic")
            return web.json_response({"error": "invalid CRM credentials"}, status=401)
        if operation == "openapi.json":
            self._record("crm", operation, 200, "basic")
            return web.json_response({
                "openapi": "3.0.0",
                "info": {"title": "Lab CRM API", "version": "1.0.0"},
                "paths": {
                    "/customers": {
                        "get": {
                            "operationId": "listCustomers",
                            "summary": "查询客户列表",
                            "parameters": [
                                {"name": "region", "in": "query", "required": False},
                                {"name": "page", "in": "query", "required": False},
                                {"name": "page_size", "in": "query", "required": False},
                            ],
                        }
                    }
                },
            })
        if operation == "customers":
            items = list(_CRM_CUSTOMERS)
            region = str(request.query.get("region") or "").strip()
            if region:
                items = [item for item in items if item["region"] == region]
            page = int(request.query.get("page") or 1)
            page_size = int(request.query.get("page_size") or 20)
            selected, total = _page(items, page, page_size)
            self._record("crm", operation, 200, "basic")
            return web.json_response({"data": {"customers": selected}, "pagination": {"page": page, "pageSize": page_size, "total": total}})
        return web.json_response({"error": "not found"}, status=404)

    async def _inventory(self, request: web.Request, operation: str) -> web.Response:
        if operation == "login" and request.method == "POST":
            try:
                body = await request.json()
            except (ValueError, TypeError):
                body = {}
            valid = hmac.compare_digest(str(body.get("username") or ""), _INVENTORY_USER)
            valid = valid and hmac.compare_digest(str(body.get("password") or ""), _INVENTORY_PASSWORD)
            status = 200 if valid else 401
            self._record("inventory", operation, status, "form-to-bearer")
            if not valid:
                return web.json_response({"error": "invalid inventory login"}, status=401)
            return web.json_response({"access_token": _INVENTORY_TOKEN, "token_type": "bearer"})
        fault = await self._fault_response("inventory", operation, "bearer")
        if fault is not None:
            return fault
        if not self._bearer_ok(request):
            self._record("inventory", operation, 401, "bearer")
            return web.json_response({"error": "invalid inventory token"}, status=401)
        if operation == "items":
            items = list(_INVENTORY_ITEMS)
            warehouse = str(request.query.get("warehouse") or "").strip()
            if warehouse:
                items = [item for item in items if item["warehouse"] == warehouse]
            page = int(request.query.get("page") or 1)
            page_size = int(request.query.get("page_size") or 20)
            selected, total = _page(items, page, page_size)
            self._record("inventory", operation, 200, "bearer")
            return web.json_response({"payload": {"stock": selected, "totalCount": total, "currentPage": page}})
        return web.json_response({"error": "not found"}, status=404)

    async def _assets(self, request: web.Request, operation: str) -> web.Response:
        fault = await self._fault_response("assets", operation, "api_key")
        if fault is not None:
            return fault
        if not self._api_key_ok(request):
            self._record("assets", operation, 401, "api_key")
            return web.json_response({"error": "invalid assets API key"}, status=401)
        if operation == "devices":
            items = list(_ASSET_DEVICES)
            status_filter = str(request.query.get("status") or "").strip()
            if status_filter:
                items = [item for item in items if item["lifecycleState"] == status_filter]
            page = int(request.query.get("page") or 1)
            page_size = int(request.query.get("page_size") or 20)
            selected, total = _page(items, page, page_size)
            self._record("assets", operation, 200, "api_key")
            return web.json_response({"result": {"devices": selected}, "meta": {"pageNo": page, "pageLimit": page_size, "recordTotal": total}})
        return web.json_response({"error": "not found"}, status=404)

    async def _water(self, request: web.Request, system: str, operation: str) -> web.Response:
        plant = _WATER_PLANTS[system]
        if operation == "login" and request.method == "POST":
            try:
                body = await request.json()
            except (ValueError, TypeError):
                body = {}
            valid = hmac.compare_digest(str(body.get("username") or ""), plant["username"])
            valid = valid and hmac.compare_digest(str(body.get("password") or ""), plant["password"])
            status = 200 if valid else 401
            self._record(system, operation, status, "form-to-bearer")
            if not valid:
                return web.json_response({"error": "invalid water-system login"}, status=401)
            return web.json_response({"access_token": plant["token"], "token_type": "bearer"})
        fault = await self._fault_response(system, operation, "bearer")
        if fault is not None:
            return fault
        raw_authorization = str(request.headers.get("Authorization") or "")
        if not hmac.compare_digest(raw_authorization, f"Bearer {plant['token']}"):
            self._record(system, operation, 401, "bearer")
            return web.json_response({"error": "invalid water-system token"}, status=401)
        operation_config = plant["operations"].get(operation)
        if operation_config is not None:
            start_time = str(request.query.get("startTime") or "")[:10]
            end_time = str(request.query.get("endTime") or "")[:10]
            time_field = operation_config.get("time_field")
            rows = list(operation_config["rows"])
            if time_field:
                rows = [
                    item for item in rows
                    if (not start_time or str(item[time_field])[:10] >= start_time)
                    and (not end_time or str(item[time_field])[:10] <= end_time)
                ]
            page = int(request.query.get("page") or 1)
            page_size = int(request.query.get("pageSize") or request.query.get("page_size") or 50)
            selected, total = _page(rows, page, page_size)
            payload: Dict[str, Any] = {}
            target = payload
            path_parts = str(operation_config["rows_path"]).split(".")
            for path_part in path_parts[:-1]:
                child: Dict[str, Any] = {}
                target[path_part] = child
                target = child
            target[path_parts[-1]] = selected
            payload["paging"] = {"page": page, "pageSize": page_size, "total": total}
            self._record(system, operation, 200, "bearer")
            return web.json_response(payload)
        return web.json_response({"error": "not found"}, status=404)

    async def _complex(self, request: web.Request, operation: str) -> web.Response:
        if operation == "login" and request.method == "POST":
            try:
                body = await request.json()
            except (ValueError, TypeError):
                body = {}
            valid = hmac.compare_digest(str(body.get("username") or ""), _COMPLEX_USER)
            valid = valid and hmac.compare_digest(str(body.get("password") or ""), _COMPLEX_PASSWORD)
            status = 200 if valid else 401
            self._record("complex", operation, status, "form-to-bearer")
            if not valid:
                return web.json_response({"error": "invalid complex-system login"}, status=401)
            return web.json_response({"access_token": _COMPLEX_TOKEN, "token_type": "bearer"})
        fault = await self._fault_response("complex", operation, "bearer")
        if fault is not None:
            return fault
        raw_authorization = str(request.headers.get("Authorization") or "")
        if not hmac.compare_digest(raw_authorization, f"Bearer {_COMPLEX_TOKEN}"):
            self._record("complex", operation, 401, "bearer")
            return web.json_response({"error": "invalid complex-system token"}, status=401)
        if operation == "departments" and request.method == "GET":
            self._record("complex", operation, 200, "bearer")
            return web.json_response({"data": {"departments": list(_COMPLEX_DEPARTMENTS)}})
        if operation == "equipment-search" and request.method == "POST":
            try:
                body = await request.json()
            except (ValueError, TypeError):
                body = {}
            department_id = str(body.get("departmentId") or "").strip()
            keyword = str(body.get("keyword") or "").strip().lower()
            page = int(body.get("pageNo") or 1)
            page_size = int(body.get("pageSize") or 2)
            items = [
                item for item in _COMPLEX_EQUIPMENT
                if (not department_id or item["departmentId"] == department_id)
                and (not keyword or keyword in item["equipmentName"].lower())
            ]
            selected, total = _page(items, page, page_size)
            self._record("complex", operation, 200, "bearer")
            return web.json_response({
                "payload": {"records": selected},
                "pagination": {"pageNo": page, "pageSize": page_size, "total": total},
            })
        if operation == "equipment-detail" and request.method == "GET":
            equipment_id = str(request.query.get("equipmentId") or "").strip()
            rows = [item for item in _COMPLEX_EQUIPMENT if item["equipmentId"] == equipment_id]
            self._record("complex", operation, 200, "bearer")
            return web.json_response({"data": {"records": rows}})
        if operation == "equipment-delete" and request.method == "DELETE":
            self._record("complex", operation, 409, "bearer")
            return web.json_response({"error": "write operation blocked in lab"}, status=409)
        return web.json_response({"error": "not found"}, status=404)

    def _control_summary(self) -> Dict[str, Any]:
        with self._lock:
            faults = dict(self._faults)
            log_count = len(self._logs)
        systems = [
                {
                    "id": "lab-crm",
                    "name": "CRM 客户系统",
                    "page": "/lab/crm",
                    "agentBaseUrl": "http://127.0.0.1:8642/lab-api/crm",
                    "authType": "basic",
                    "username": _CRM_USER,
                    "password": _CRM_PASSWORD,
                    "openapiPath": "/openapi.json",
                    "operation": "listCustomers",
                    "rowsPath": "data.customers",
                    "faultMode": faults["crm"],
                },
                {
                    "id": "lab-inventory",
                    "name": "仓储库存系统",
                    "page": "/lab/inventory",
                    "agentBaseUrl": "http://127.0.0.1:8642/lab-api/inventory",
                    "authType": "bearer",
                    "username": _INVENTORY_USER,
                    "password": _INVENTORY_PASSWORD,
                    "token": _INVENTORY_TOKEN,
                    "operation": "listInventory",
                    "path": "/items",
                    "rowsPath": "payload.stock",
                    "faultMode": faults["inventory"],
                },
                {
                    "id": "lab-assets",
                    "name": "资产设备系统",
                    "page": "/lab/assets",
                    "agentBaseUrl": "http://127.0.0.1:8642/lab-api/assets",
                    "authType": "api_key",
                    "apiKeyHeader": "X-Lab-API-Key",
                    "apiKey": _ASSETS_API_KEY,
                    "operation": "listAssets",
                    "path": "/devices",
                    "rowsPath": "result.devices",
                    "faultMode": faults["assets"],
                },
                {
                    "id": "lab-complex",
                    "name": "复杂设备管理系统",
                    "page": "/lab/complex",
                    "agentBaseUrl": "http://127.0.0.1/lab/complex",
                    "authType": "form",
                    "username": _COMPLEX_USER,
                    "password": _COMPLEX_PASSWORD,
                    "operations": [
                        {"label": "查询部门", "path": "/lab-api/complex/departments", "rowsPath": "data.departments"},
                        {"label": "查询设备", "path": "/lab-api/complex/equipment-search", "rowsPath": "payload.records"},
                        {"label": "设备详情", "path": "/lab-api/complex/equipment-detail", "rowsPath": "data.records"},
                    ],
                    "faultMode": faults["complex"],
                },
            ]
        systems.extend({
            "id": plant["id"],
            "name": plant["name"],
            "page": plant["page"],
            "agentBaseUrl": f"http://127.0.0.1{plant['page']}",
            "authType": "form",
            "username": plant["username"],
            "password": plant["password"],
            "operations": [
                {
                    "label": operation["label"],
                    "path": f"/lab-api/{system}/{operation_name}",
                    "rowsPath": operation["rows_path"],
                }
                for operation_name, operation in plant["operations"].items()
            ],
            "rowsPath": next(iter(plant["operations"].values()))["rows_path"],
            "faultMode": faults[system],
        } for system, plant in _WATER_PLANTS.items())
        return {
            "systems": systems,
            "requestLogCount": log_count,
        }

    async def _control(
        self,
        request: web.Request,
        operation: str,
        require_admin: Callable[[web.Request], tuple[str | None, web.Response | None]],
    ) -> web.Response:
        _admin, error = require_admin(request)
        if error is not None:
            return error
        if operation == "summary" and request.method == "GET":
            return web.json_response(self._control_summary())
        if operation == "logs" and request.method == "GET":
            with self._lock:
                logs = list(self._logs)
            return web.json_response({"logs": logs})
        if operation == "reset" and request.method == "POST":
            with self._lock:
                self._logs.clear()
                self._faults = {
                    **{system: "healthy" for system in ("crm", "inventory", "assets", "complex")},
                    **{system: "healthy" for system in _WATER_PLANTS},
                }
            return web.json_response({"reset": True})
        if operation == "fault" and request.method == "POST":
            try:
                body = await request.json()
            except (ValueError, TypeError):
                body = {}
            system = str(body.get("system") or "").strip()
            mode = str(body.get("mode") or "").strip()
            if system not in self._faults or mode not in _FAULT_MODES:
                return web.json_response({"error": "invalid fault setting"}, status=400)
            with self._lock:
                self._faults[system] = mode
            return web.json_response({"system": system, "mode": mode})
        return web.json_response({"error": "not found"}, status=404)

    async def handle(
        self,
        request: web.Request,
        require_admin: Callable[[web.Request], tuple[str | None, web.Response | None]],
    ) -> web.Response:
        tail = str(request.match_info.get("tail") or "").strip("/")
        parts = [part for part in tail.split("/") if part]
        if len(parts) != 2:
            return web.json_response({"error": "not found"}, status=404)
        system, operation = parts
        try:
            if system == "crm" and request.method == "GET":
                return await self._crm(request, operation)
            if system == "inventory" and request.method in {"GET", "POST"}:
                return await self._inventory(request, operation)
            if system == "assets" and request.method == "GET":
                return await self._assets(request, operation)
            if system in _WATER_PLANTS and request.method in {"GET", "POST"}:
                return await self._water(request, system, operation)
            if system == "complex" and request.method in {"GET", "POST", "DELETE"}:
                return await self._complex(request, operation)
            if system == "control":
                return await self._control(request, operation, require_admin)
        except (TypeError, ValueError):
            return web.json_response({"error": "invalid lab request"}, status=400)
        return web.json_response({"error": "not found"}, status=404)


_LAB = BusinessLab()


def get_business_lab() -> BusinessLab:
    return _LAB
