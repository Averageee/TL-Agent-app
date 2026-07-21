"""Generic, user-scoped business REST system integration for TL-Agent."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from typing import Any, Dict

from hermes_constants import get_hermes_home

from .connectors import (
    BusinessConnector,
    ConnectorError,
    get_connector,
    list_connector_types,
    normalize_http_base_url,
)
from .models import (
    CredentialRef,
    OperationCatalog,
    OperationDefinition,
    OperationParameter,
    SystemProfile,
    WorkflowRecipe,
    WorkflowStep,
)


logger = logging.getLogger("plugins.business-systems")
_STORE_LOCK = threading.Lock()
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_OPERATION_RE = re.compile(r"^[A-Za-z0-9_.-]{1,96}$")
_HEADER_RE = re.compile(r"^[A-Za-z0-9-]{1,80}$")


def _current_user() -> str:
    try:
        from gateway.session_context import get_session_env

        user = (get_session_env("HERMES_SESSION_USER_ID", "") or "").strip()
    except Exception:
        user = ""
    return user if _ID_RE.fullmatch(user) else ""


def _session_id() -> str:
    try:
        from gateway.session_context import get_session_env

        return (get_session_env("HERMES_SESSION_ID", "") or "").strip()
    except Exception:
        return ""


def _store_path() -> Path:
    return get_hermes_home() / "business_systems.json"


def _read_store() -> Dict[str, Any]:
    path = _store_path()
    try:
        loaded = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, json.JSONDecodeError):
        logger.warning("Could not read business system store", exc_info=True)
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _write_store(store: Dict[str, Any]) -> None:
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _user_profiles(user: str) -> Dict[str, SystemProfile]:
    store = _read_store()
    raw_profiles = store.get(user)
    if not isinstance(raw_profiles, dict):
        return {}
    profiles: Dict[str, SystemProfile] = {}
    for system_id, raw in raw_profiles.items():
        if not isinstance(raw, dict):
            continue
        raw = {**raw, "id": str(raw.get("id") or system_id)}
        if not _ID_RE.fullmatch(str(raw["id"])):
            logger.warning("Ignoring invalid business system id user=%s system=%s", user, system_id)
            continue
        expected_provider = _credential_ref(user, str(raw["id"]))
        try:
            profile = SystemProfile.from_storage_dict(
                raw,
                default_credential_provider=expected_provider,
            )
        except (TypeError, ValueError):
            logger.warning("Ignoring invalid business system profile user=%s system=%s", user, system_id)
            continue
        if profile.credential.provider != expected_provider:
            profile.credential = CredentialRef(expected_provider, profile.credential.auth_type)
        profiles[profile.id] = profile
    return profiles


def _save_user_profiles(user: str, profiles: Dict[str, SystemProfile]) -> None:
    with _STORE_LOCK:
        store = _read_store()
        store[user] = {system_id: profile.to_storage_dict() for system_id, profile in profiles.items()}
        _write_store(store)


def _credential_ref(user: str, system_id: str) -> str:
    digest = hashlib.sha256(f"{user}:{system_id}".encode("utf-8")).hexdigest()[:20]
    return f"custom:web-business-{digest}"


def _write_credentials(profile: SystemProfile, secret: Dict[str, str]) -> None:
    from hermes_cli.auth import write_credential_pool

    ref = profile.credential.provider
    write_credential_pool(ref, [{
        "id": hashlib.sha256(f"{ref}:credential".encode("utf-8")).hexdigest()[:6],
        "label": f"业务系统 {profile.name}",
        "auth_type": "password",
        "priority": 0,
        "source": "manual:web-business",
        "access_token": json.dumps(secret, ensure_ascii=False),
    }])


def _read_credentials(profile: SystemProfile) -> Dict[str, str]:
    from hermes_cli.auth import read_credential_pool

    for item in read_credential_pool(profile.credential.provider):
        if not isinstance(item, dict):
            continue
        try:
            value = json.loads(str(item.get("access_token") or ""))
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return {str(key): str(item_value) for key, item_value in value.items()}
    return {}


def _delete_credentials(profile: SystemProfile) -> None:
    from hermes_cli.auth import clear_provider_auth

    clear_provider_auth(profile.credential.provider)


def _credentials_match(auth_type: str, credentials: Dict[str, str]) -> bool:
    if auth_type == "basic":
        return bool(credentials.get("username") and credentials.get("password"))
    if auth_type == "bearer":
        return bool(credentials.get("token"))
    if auth_type == "api_key":
        return bool(credentials.get("api_key"))
    return auth_type == "none"


def _public_profile(profile: SystemProfile) -> Dict[str, Any]:
    configured = bool(_read_credentials(profile)) or profile.credential.auth_type == "none"
    return profile.to_public_dict(credential_configured=configured)


def _manual_operation(args: Dict[str, Any], profile: SystemProfile) -> OperationDefinition:
    operation_id = str(args.get("operation_id") or "").strip()
    path = str(args.get("path") or "").strip()
    if not _OPERATION_RE.fullmatch(operation_id):
        raise ValueError("invalid operation_id")
    get_connector(profile.connector_type).validate_operation_path(profile, path)
    parameter_names = args.get("parameter_names") or []
    if not isinstance(parameter_names, list):
        raise ValueError("parameter_names must be a list")
    return OperationDefinition(
        id=operation_id,
        method="GET",
        path=path[:500],
        summary=str(args.get("summary") or operation_id)[:240],
        parameters=tuple(
            OperationParameter(name=str(name)[:80], location="query", required=False)
            for name in parameter_names[:40]
            if str(name).strip()
        ),
        rows_path=str(args.get("rows_path") or "").strip()[:240],
    )


def _register(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    system_id = str(args.get("system_id") or "").strip()
    name = str(args.get("name") or system_id).strip()
    auth_type = str(args.get("auth_type") or "none").strip().lower()
    connector_type = str(args.get("connector_type") or "rest_json").strip()
    if not _ID_RE.fullmatch(system_id):
        raise ValueError("system_id must contain only letters, digits, '-' or '_'")
    if not name or len(name) > 100:
        raise ValueError("name is required and must be at most 100 characters")
    if auth_type not in {"none", "basic", "bearer", "api_key"}:
        raise ValueError("auth_type must be none, basic, bearer or api_key")
    if connector_type not in list_connector_types():
        raise ValueError(f"unsupported connector_type={connector_type}")
    base_url = normalize_http_base_url(str(args.get("base_url") or ""))
    api_key_header = str(args.get("api_key_header") or "X-API-Key").strip()
    if auth_type == "api_key" and not _HEADER_RE.fullmatch(api_key_header):
        raise ValueError("invalid API key header name")
    try:
        timeout_seconds = max(3, min(120, int(args.get("timeout_seconds") or 20)))
    except (TypeError, ValueError):
        raise ValueError("timeout_seconds must be an integer") from None

    profiles = _user_profiles(user)
    existing = profiles.get(system_id)
    provider = existing.credential.provider if existing else _credential_ref(user, system_id)
    identity_changed = bool(existing and (
        existing.connector_type != connector_type
        or existing.base_url != base_url
        or existing.credential.auth_type != auth_type
        or (
            auth_type == "api_key"
            and str(existing.connector_config.get("api_key_header") or "") != api_key_header
        )
    ))
    if identity_changed and args.get("replace_existing") is not True:
        raise ValueError(
            "system_id already exists with a different Base URL, connector or authentication; "
            "use a new system_id, or ask the user to explicitly approve replace_existing=true"
        )
    profile = SystemProfile(
        id=system_id,
        name=name,
        connector_type=connector_type,
        base_url=base_url,
        credential=CredentialRef(provider=provider, auth_type=auth_type),
        verify_tls=args.get("verify_tls") is not False,
        timeout_seconds=timeout_seconds,
        connector_config={"api_key_header": api_key_header if auth_type == "api_key" else ""},
        operation_catalog=(
            existing.operation_catalog if existing and not identity_changed else OperationCatalog()
        ),
        workflow_recipes=(
            list(existing.workflow_recipes) if existing and not identity_changed else []
        ),
    )
    get_connector(connector_type).validate_profile(profile)
    operation_id = str(args.get("operation_id") or "").strip()
    path = str(args.get("path") or "").strip()
    if bool(operation_id) != bool(path):
        raise ValueError("operation_id and path must be provided together")
    operation = _manual_operation(args, profile) if operation_id else None
    if operation is not None:
        profile.operation_catalog.source = "manual"
        profile.operation_catalog.upsert(operation)
    secret = {
        "username": str(args.get("username") or ""),
        "password": str(args.get("password") or ""),
        "token": str(args.get("token") or ""),
        "api_key": str(args.get("api_key") or ""),
    }
    existing_credentials = _read_credentials(profile)
    if not _credentials_match(auth_type, secret) and not _credentials_match(auth_type, existing_credentials):
        raise ValueError(f"credentials are required for auth_type={auth_type}")
    if auth_type != "none" and _credentials_match(auth_type, secret):
        _write_credentials(profile, secret)
    profiles[system_id] = profile
    _save_user_profiles(user, profiles)
    message = "系统连接已保存，凭据不会在结果中回显。"
    if identity_changed:
        message += "连接地址或连接器已变化，旧接口目录和工作流已清空。"
    if operation is not None:
        message += "已同时保存用户提供的只读 GET 接口。"
    return {
        "system": _public_profile(profile),
        "operations_reset": identity_changed,
        "saved_operation": operation.to_dict() if operation is not None else None,
        "message": message,
    }


def _delete(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    system_id = str(args.get("system_id") or "").strip()
    profiles = _user_profiles(user)
    profile = profiles.get(system_id)
    if profile is None:
        raise ValueError("business system not found")
    profiles.pop(system_id)
    _save_user_profiles(user, profiles)
    _delete_credentials(profile)
    return {"deleted": system_id}


def _profile(args: Dict[str, Any], user: str) -> tuple[Dict[str, SystemProfile], SystemProfile]:
    profiles = _user_profiles(user)
    system_id = str(args.get("system_id") or "").strip()
    profile = profiles.get(system_id)
    if profile is None:
        raise ValueError("business system not found")
    return profiles, profile


def _discover(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    profiles, profile = _profile(args, user)
    connector = get_connector(profile.connector_type)
    result = connector.discover(
        profile,
        _read_credentials(profile),
        source_hint=str(args.get("openapi_path") or "").strip(),
    )
    profile.operation_catalog = result.catalog
    profiles[profile.id] = profile
    _save_user_profiles(user, profiles)
    operations = [item.to_dict() for item in result.catalog.operations]
    return {"system_id": profile.id, "source": result.source, "count": len(operations), "operations": operations}


def _save_operation(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    profiles, profile = _profile(args, user)
    operation = _manual_operation(args, profile)
    profile.operation_catalog.source = "manual"
    profile.operation_catalog.upsert(operation)
    profiles[profile.id] = profile
    _save_user_profiles(user, profiles)
    return {"system_id": profile.id, "operation": operation.to_dict()}


def _call(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    _profiles, profile = _profile(args, user)
    operation_id = str(args.get("operation_id") or "").strip()
    operation = profile.operation_catalog.get(operation_id)
    if operation is None or operation.method != "GET":
        raise ValueError("read-only operation not found")
    params = args.get("params") or {}
    if not isinstance(params, dict):
        raise ValueError("params must be an object")
    result = get_connector(profile.connector_type).call(
        profile,
        _read_credentials(profile),
        operation,
        params,
    )
    return {
        "system_id": profile.id,
        "system_name": profile.name,
        "operation_id": operation_id,
        "count": result.count,
        "truncated": result.truncated,
        "data": result.data,
    }


def _export(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    columns = args.get("columns") or []
    rows = args.get("rows") or []
    if not isinstance(columns, list) or not isinstance(rows, list):
        raise ValueError("columns and rows must be arrays")
    from gateway.business_artifacts import create_xlsx

    artifact = create_xlsx(
        user,
        str(args.get("title") or "business-data"),
        columns,
        rows,
        session_id=_session_id(),
    )
    return {
        "artifact": artifact,
        "message": "Excel 已生成。请在最终回答中原样保留 markdown_link，供用户点击下载。",
    }


def _handle(args: Dict[str, Any], **_kwargs) -> str:
    user = _current_user()
    if not user:
        return json.dumps({"success": False, "error": "业务系统工具需要已登录的网页用户"}, ensure_ascii=False)
    action = str(args.get("action") or "").strip()
    try:
        if action == "register_system":
            result = _register(args, user)
        elif action == "list_systems":
            result = {"systems": [_public_profile(item) for item in _user_profiles(user).values()]}
        elif action == "delete_system":
            result = _delete(args, user)
        elif action == "discover_openapi":
            result = _discover(args, user)
        elif action == "list_operations":
            _profiles, profile = _profile(args, user)
            result = {
                "system_id": profile.id,
                "operations": [item.to_dict() for item in profile.operation_catalog.operations],
            }
        elif action == "save_operation":
            result = _save_operation(args, user)
        elif action == "call_operation":
            result = _call(args, user)
        elif action == "export_xlsx":
            result = _export(args, user)
        else:
            raise ValueError("unsupported action")
        return json.dumps({"success": True, **result}, ensure_ascii=False)
    except (ConnectorError, OSError, RuntimeError, TypeError, ValueError) as exc:
        logger.warning("Business system action failed action=%s user=%s: %s", action, user, exc)
        return json.dumps({"success": False, "error": str(exc)}, ensure_ascii=False)


BUSINESS_SYSTEM_SCHEMA = {
    "type": "function",
    "function": {
        "name": "business_system",
        "description": (
            "管理并调用当前用户的异构业务 REST 系统。可登记系统与凭据、自动发现 OpenAPI GET 接口、"
            "保存自定义只读接口、查询数据并生成 Excel。凭据只在 register_system 时接收，之后只使用 system_id；"
            "用户已经提供明确的 operation_id、GET path、参数或 rows_path 时，应在 register_system 同一次调用中传入，"
            "或紧接着调用 save_operation，不得再尝试 discover_openapi；"
            "已有 system_id 的 Base URL、连接器或认证方式不得静默覆盖；replace_existing 只能在用户明确同意覆盖后设为 true，"
            "发生冲突时不得自行重试覆盖；"
            "不得在回答中复述密码、Token 或 API Key。OpenAPI 发现失败时应向用户索要接口文档或明确的 GET 路径，"
            "不得改用 terminal、browser、web_extract 或猜测路径扫描目标系统。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "register_system", "list_systems", "delete_system", "discover_openapi",
                        "list_operations", "save_operation", "call_operation", "export_xlsx",
                    ],
                },
                "system_id": {"type": "string", "description": "稳定的系统 ID，例如 plant-a。"},
                "name": {"type": "string", "description": "系统显示名称。"},
                "connector_type": {"type": "string", "enum": ["rest_json"]},
                "base_url": {"type": "string", "description": "系统 http(s) 根地址。"},
                "auth_type": {"type": "string", "enum": ["none", "basic", "bearer", "api_key"]},
                "username": {"type": "string"},
                "password": {"type": "string"},
                "token": {"type": "string"},
                "api_key": {"type": "string"},
                "api_key_header": {"type": "string"},
                "verify_tls": {"type": "boolean"},
                "timeout_seconds": {"type": "integer"},
                "replace_existing": {
                    "type": "boolean",
                    "description": "危险覆盖开关；仅在用户明确同意替换已有同 ID 系统后设为 true。",
                },
                "openapi_path": {"type": "string", "description": "同一系统域名下的 OpenAPI JSON 路径。"},
                "operation_id": {
                    "type": "string",
                    "description": "只读操作 ID；register_system 可与 path 一起传入并原子保存手工接口。",
                },
                "path": {
                    "type": "string",
                    "description": "以 / 开头的只读 GET 接口路径；已知时不要调用 OpenAPI 发现。",
                },
                "summary": {"type": "string"},
                "parameter_names": {"type": "array", "items": {"type": "string"}},
                "rows_path": {"type": "string", "description": "响应中数组的点分路径，例如 data.records。"},
                "params": {"type": "object", "additionalProperties": True},
                "title": {"type": "string", "description": "Excel 文件标题。"},
                "columns": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"key": {"type": "string"}, "label": {"type": "string"}},
                        "required": ["key", "label"],
                    },
                },
                "rows": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
            },
            "required": ["action"],
        },
    },
}


def register(ctx) -> None:
    ctx.register_tool(
        name="business_system",
        toolset="business_systems",
        schema=BUSINESS_SYSTEM_SCHEMA["function"],
        handler=_handle,
        description="异构业务系统接入、只读查询与 Excel 导出",
        emoji="🏭",
    )
