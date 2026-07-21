"""In-memory heterogeneous business-system lab for development acceptance."""

from __future__ import annotations

import asyncio
import base64
import hmac
import threading
from collections import deque
from datetime import datetime, timezone
from typing import Any, Callable, Dict

from aiohttp import web


_CRM_USER = "crm_reader"
_CRM_PASSWORD = "LabCrm-2026!"
_INVENTORY_USER = "inventory_reader"
_INVENTORY_PASSWORD = "LabInventory-2026!"
_INVENTORY_TOKEN = "lab-inventory-token-2026"
_ASSETS_API_KEY = "lab-assets-key-2026"
_WATER_USER = "water_reader"
_WATER_PASSWORD = "LabWater-2026!"
_WATER_TOKEN = "lab-water-token-2026"
_FAULT_MODES = {"healthy", "slow", "unauthorized", "server_error"}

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

_WATER_LEVELS = [
    {"stationName": "进水泵房", "collectTime": "2026-07-15 08:00:00", "waterLevel": 2.31, "unit": "m"},
    {"stationName": "进水泵房", "collectTime": "2026-07-16 08:00:00", "waterLevel": 2.42, "unit": "m"},
    {"stationName": "进水泵房", "collectTime": "2026-07-17 08:00:00", "waterLevel": 2.38, "unit": "m"},
    {"stationName": "进水泵房", "collectTime": "2026-07-18 08:00:00", "waterLevel": 2.55, "unit": "m"},
    {"stationName": "进水泵房", "collectTime": "2026-07-19 08:00:00", "waterLevel": 2.61, "unit": "m"},
    {"stationName": "进水泵房", "collectTime": "2026-07-20 08:00:00", "waterLevel": 2.47, "unit": "m"},
    {"stationName": "进水泵房", "collectTime": "2026-07-21 08:00:00", "waterLevel": 2.52, "unit": "m"},
]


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
            "crm": "healthy", "inventory": "healthy", "assets": "healthy", "water": "healthy",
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

    @staticmethod
    def _water_bearer_ok(request: web.Request) -> bool:
        raw = str(request.headers.get("Authorization") or "")
        return hmac.compare_digest(raw, f"Bearer {_WATER_TOKEN}")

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

    async def _water(self, request: web.Request, operation: str) -> web.Response:
        if operation == "login" and request.method == "POST":
            try:
                body = await request.json()
            except (ValueError, TypeError):
                body = {}
            valid = hmac.compare_digest(str(body.get("username") or ""), _WATER_USER)
            valid = valid and hmac.compare_digest(str(body.get("password") or ""), _WATER_PASSWORD)
            status = 200 if valid else 401
            self._record("water", operation, status, "form-to-bearer")
            if not valid:
                return web.json_response({"error": "invalid water-system login"}, status=401)
            return web.json_response({"access_token": _WATER_TOKEN, "token_type": "bearer"})
        fault = await self._fault_response("water", operation, "bearer")
        if fault is not None:
            return fault
        if not self._water_bearer_ok(request):
            self._record("water", operation, 401, "bearer")
            return web.json_response({"error": "invalid water-system token"}, status=401)
        if operation == "levels":
            start_time = str(request.query.get("startTime") or "")[:10]
            end_time = str(request.query.get("endTime") or "")[:10]
            rows = [
                item for item in _WATER_LEVELS
                if (not start_time or item["collectTime"][:10] >= start_time)
                and (not end_time or item["collectTime"][:10] <= end_time)
            ]
            page = int(request.query.get("page") or 1)
            page_size = int(request.query.get("pageSize") or 50)
            selected, total = _page(rows, page, page_size)
            self._record("water", operation, 200, "bearer")
            return web.json_response({
                "data": {"series": selected},
                "paging": {"page": page, "pageSize": page_size, "total": total},
            })
        return web.json_response({"error": "not found"}, status=404)

    def _control_summary(self) -> Dict[str, Any]:
        with self._lock:
            faults = dict(self._faults)
            log_count = len(self._logs)
        return {
            "systems": [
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
                    "id": "lab-water",
                    "name": "A 水厂液位监测系统",
                    "page": "/lab/water",
                    "agentBaseUrl": "http://127.0.0.1/lab/water",
                    "authType": "form",
                    "username": _WATER_USER,
                    "password": _WATER_PASSWORD,
                    "operation": "auto-water-levels",
                    "rowsPath": "data.series",
                    "faultMode": faults["water"],
                },
            ],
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
                    "crm": "healthy", "inventory": "healthy", "assets": "healthy", "water": "healthy",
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
            if system == "water" and request.method in {"GET", "POST"}:
                return await self._water(request, operation)
            if system == "control":
                return await self._control(request, operation, require_admin)
        except (TypeError, ValueError):
            return web.json_response({"error": "invalid lab request"}, status=400)
        return web.json_response({"error": "not found"}, status=404)


_LAB = BusinessLab()


def get_business_lab() -> BusinessLab:
    return _LAB
