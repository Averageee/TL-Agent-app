"""Shared business REST system integration for TL-Agent."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any, Dict

from hermes_constants import get_hermes_home

from .connectors import (
    BusinessConnector,
    ConnectorError,
    get_connector,
    list_connector_types,
    normalize_http_base_url,
)
from .discovery import semantic_tags
from .jobs import cancel_job, get_job, latest_job, list_jobs, start_job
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
_WORKFLOW_STORE_LOCK = threading.Lock()
_WORKFLOW_CATEGORY_STORE_LOCK = threading.Lock()
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_OPERATION_RE = re.compile(r"^[A-Za-z0-9_.-]{1,96}$")
_HEADER_RE = re.compile(r"^[A-Za-z0-9-]{1,80}$")
_WORKFLOW_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,96}$")
_WORKFLOW_CATEGORY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_DEFAULT_WORKFLOW_CATEGORY_ID = "business-workflow"
_SHARED_PROFILE_KEY = "$shared"
_MANAGEMENT_ACTIONS = {
    "register_system",
    "register_and_discover",
    "register_and_start_discovery",
    "delete_system",
    "discover_openapi",
    "start_discovery",
    "list_discovery_jobs",
    "get_discovery_job",
    "cancel_discovery_job",
    "save_operation",
    "test_connection",
    "list_all_workflows",
    "purge_user_workflows",
}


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


def _shared_profiles() -> Dict[str, SystemProfile]:
    store = _read_store()
    raw_profiles = store.get(_SHARED_PROFILE_KEY)
    if not isinstance(raw_profiles, dict):
        return {}
    profiles: Dict[str, SystemProfile] = {}
    for system_id, raw in raw_profiles.items():
        if not isinstance(raw, dict):
            continue
        raw = {**raw, "id": str(raw.get("id") or system_id)}
        if not _ID_RE.fullmatch(str(raw["id"])):
            logger.warning("Ignoring invalid shared business system id system=%s", system_id)
            continue
        expected_provider = _credential_ref(str(raw["id"]))
        try:
            profile = SystemProfile.from_storage_dict(
                raw,
                default_credential_provider=expected_provider,
            )
        except (TypeError, ValueError):
            logger.warning("Ignoring invalid shared business system profile system=%s", system_id)
            continue
        if profile.credential.provider != expected_provider:
            profile.credential = CredentialRef(expected_provider, profile.credential.auth_type)
        profiles[profile.id] = profile
    return profiles


def _save_shared_profiles(profiles: Dict[str, SystemProfile]) -> None:
    with _STORE_LOCK:
        store = _read_store()
        store[_SHARED_PROFILE_KEY] = {
            system_id: profile.to_storage_dict()
            for system_id, profile in profiles.items()
        }
        _write_store(store)


def _workflow_store_path() -> Path:
    return get_hermes_home() / "business_workflows.json"


def _read_workflow_store() -> Dict[str, Any]:
    path = _workflow_store_path()
    try:
        loaded = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, json.JSONDecodeError):
        logger.warning("Could not read business workflow store", exc_info=True)
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _write_workflow_store(store: Dict[str, Any]) -> None:
    path = _workflow_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _user_workflows(user: str) -> Dict[str, WorkflowRecipe]:
    store = _read_workflow_store()
    raw_workflows = store.get(user)
    if not isinstance(raw_workflows, dict):
        return {}
    workflows: Dict[str, WorkflowRecipe] = {}
    for workflow_id, raw in raw_workflows.items():
        if not isinstance(raw, dict):
            continue
        raw = {**raw, "id": str(raw.get("id") or workflow_id)}
        if not _WORKFLOW_ID_RE.fullmatch(str(raw["id"])):
            continue
        try:
            workflow = WorkflowRecipe.from_dict(raw)
        except (TypeError, ValueError):
            logger.warning("Ignoring invalid business workflow user=%s workflow=%s", user, workflow_id)
            continue
        workflows[workflow.id] = workflow
    return workflows


def _save_user_workflows(user: str, workflows: Dict[str, WorkflowRecipe]) -> None:
    with _WORKFLOW_STORE_LOCK:
        store = _read_workflow_store()
        store[user] = {
            workflow_id: workflow.to_dict()
            for workflow_id, workflow in workflows.items()
        }
        _write_workflow_store(store)


def _all_workflows_public() -> list[Dict[str, Any]]:
    workflow_store = _read_workflow_store()
    category_store = _read_workflow_category_store()
    workflows = []
    for raw_user, raw_workflows in workflow_store.items():
        user = str(raw_user)
        if not _ID_RE.fullmatch(user) or not isinstance(raw_workflows, dict):
            continue
        category_state = _normalize_workflow_category_state(category_store.get(user))
        for workflow_id, raw in raw_workflows.items():
            if not isinstance(raw, dict):
                continue
            try:
                workflow = WorkflowRecipe.from_dict({
                    **raw,
                    "id": str(raw.get("id") or workflow_id),
                })
            except (TypeError, ValueError):
                logger.warning(
                    "Ignoring invalid business workflow user=%s workflow=%s",
                    user,
                    workflow_id,
                )
                continue
            workflows.append({
                **_workflow_public(workflow, user, category_state),
                "owner_employee_id": user,
            })
    return workflows


def _purge_user_workflows(user: str) -> Dict[str, Any]:
    if not _ID_RE.fullmatch(user):
        raise ValueError("invalid workflow owner")
    deleted_workflows = []
    with _WORKFLOW_STORE_LOCK:
        store = _read_workflow_store()
        raw_workflows = store.pop(user, None)
        if isinstance(raw_workflows, dict):
            for workflow_id, raw in raw_workflows.items():
                if not isinstance(raw, dict):
                    continue
                try:
                    workflow = WorkflowRecipe.from_dict({
                        **raw,
                        "id": str(raw.get("id") or workflow_id),
                    })
                except (TypeError, ValueError):
                    continue
                deleted_workflows.append(workflow)
            _write_workflow_store(store)
    category_deleted = False
    with _WORKFLOW_CATEGORY_STORE_LOCK:
        category_store = _read_workflow_category_store()
        if user in category_store:
            category_store.pop(user, None)
            _write_workflow_category_store(category_store)
            category_deleted = True
    return {
        "owner_employee_id": user,
        "deleted_count": len(deleted_workflows),
        "deleted_skill_names": [item.skill_name for item in deleted_workflows],
        "category_deleted": category_deleted,
    }


def _workflow_reference_count(system_id: str) -> int:
    count = 0
    for raw_user, raw_workflows in _read_workflow_store().items():
        user = str(raw_user)
        if not _ID_RE.fullmatch(user) or not isinstance(raw_workflows, dict):
            continue
        for workflow_id, raw in raw_workflows.items():
            if not isinstance(raw, dict):
                continue
            try:
                workflow = WorkflowRecipe.from_dict({
                    **raw,
                    "id": str(raw.get("id") or workflow_id),
                })
            except (TypeError, ValueError):
                continue
            if any(step.system_id == system_id for step in workflow.steps):
                count += 1
    return count


def _workflow_category_store_path() -> Path:
    return get_hermes_home() / "business_workflow_categories.json"


def _read_workflow_category_store() -> Dict[str, Any]:
    path = _workflow_category_store_path()
    try:
        loaded = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, json.JSONDecodeError):
        logger.warning("Could not read business workflow category store", exc_info=True)
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _write_workflow_category_store(store: Dict[str, Any]) -> None:
    path = _workflow_category_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _normalize_workflow_category_state(raw: Any) -> Dict[str, Any]:
    value = raw if isinstance(raw, dict) else {}
    categories = []
    seen_ids = set()
    seen_names = set()
    for item in value.get("categories") or []:
        if not isinstance(item, dict):
            continue
        category_id = str(item.get("id") or "").strip()
        name = " ".join(str(item.get("name") or "").split())
        if (
            not _WORKFLOW_CATEGORY_ID_RE.fullmatch(category_id)
            or not name
            or len(name) > 32
            or category_id in seen_ids
            or name.casefold() in seen_names
        ):
            continue
        categories.append({"id": category_id, "name": name})
        seen_ids.add(category_id)
        seen_names.add(name.casefold())
    if not categories:
        categories = [{"id": _DEFAULT_WORKFLOW_CATEGORY_ID, "name": "业务工作流"}]
    default_id = str(value.get("default_category_id") or "").strip()
    if default_id not in {item["id"] for item in categories}:
        default_id = categories[0]["id"]
    return {"categories": categories[:100], "default_category_id": default_id}


def _user_workflow_category_state(user: str) -> Dict[str, Any]:
    return _normalize_workflow_category_state(_read_workflow_category_store().get(user))


def _save_user_workflow_category_state(user: str, state: Dict[str, Any]) -> Dict[str, Any]:
    normalized = _normalize_workflow_category_state(state)
    with _WORKFLOW_CATEGORY_STORE_LOCK:
        store = _read_workflow_category_store()
        store[user] = normalized
        _write_workflow_category_store(store)
    return normalized


def _workflow_category_name(state: Dict[str, Any], category_id: str) -> str:
    return next((
        item["name"] for item in state["categories"] if item["id"] == category_id
    ), state["categories"][0]["name"])


def _workflow_categories_public(user: str) -> Dict[str, Any]:
    state = _user_workflow_category_state(user)
    counts: Dict[str, int] = {}
    for workflow in _user_workflows(user).values():
        category_id = workflow.category_id
        if category_id not in {item["id"] for item in state["categories"]}:
            category_id = state["default_category_id"]
        counts[category_id] = counts.get(category_id, 0) + 1
    return {
        "categories": [{
            **item,
            "skill_count": counts.get(item["id"], 0),
            "is_default": item["id"] == state["default_category_id"],
        } for item in state["categories"]],
        "default_category_id": state["default_category_id"],
    }


def _validate_workflow_category_name(raw: Any) -> str:
    name = " ".join(str(raw or "").split())
    if not name or len(name) > 32 or re.search(r"[\\/]|\.\.", name):
        raise ValueError("category name is required, at most 32 characters, and cannot contain path separators")
    return name


def _create_workflow_category(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    name = _validate_workflow_category_name(args.get("name"))
    state = _user_workflow_category_state(user)
    if any(item["name"].casefold() == name.casefold() for item in state["categories"]):
        raise ValueError("workflow category already exists")
    seed = f"{user}:{name}:{datetime.now().astimezone().isoformat()}"
    category_id = f"category-{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:16]}"
    state["categories"].append({"id": category_id, "name": name})
    _save_user_workflow_category_state(user, state)
    return _workflow_categories_public(user)


def _rename_workflow_category(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    category_id = str(args.get("category_id") or "").strip()
    name = _validate_workflow_category_name(args.get("name"))
    state = _user_workflow_category_state(user)
    category = next((item for item in state["categories"] if item["id"] == category_id), None)
    if category is None:
        raise ValueError("workflow category not found")
    if any(
        item["id"] != category_id and item["name"].casefold() == name.casefold()
        for item in state["categories"]
    ):
        raise ValueError("workflow category already exists")
    category["name"] = name
    _save_user_workflow_category_state(user, state)
    return _workflow_categories_public(user)


def _delete_workflow_category(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    category_id = str(args.get("category_id") or "").strip()
    state = _user_workflow_category_state(user)
    category = next((item for item in state["categories"] if item["id"] == category_id), None)
    if category is None:
        raise ValueError("workflow category not found")
    count = sum(1 for workflow in _user_workflows(user).values() if workflow.category_id == category_id)
    if count:
        raise RuntimeError(f"该分类下还有 {count} 个技能，不能删除分类")
    if len(state["categories"]) == 1:
        raise RuntimeError("至少需要保留一个个人 Skill 分类")
    state["categories"] = [item for item in state["categories"] if item["id"] != category_id]
    if state["default_category_id"] == category_id:
        state["default_category_id"] = state["categories"][0]["id"]
    _save_user_workflow_category_state(user, state)
    return _workflow_categories_public(user)


def _credential_ref(system_id: str) -> str:
    digest = hashlib.sha256(f"shared:{system_id}".encode("utf-8")).hexdigest()[:20]
    return f"custom:web-business-shared-{digest}"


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


def _same_connection(left: SystemProfile, right: SystemProfile) -> bool:
    return (
        left.id == right.id
        and left.base_url == right.base_url
        and left.connector_type == right.connector_type
        and left.credential == right.credential
    )


def _remove_provisioning_profile(expected: SystemProfile) -> bool:
    removed = None
    with _STORE_LOCK:
        profiles = _shared_profiles()
        current = profiles.get(expected.id)
        if (
            current is None
            or current.status != "provisioning"
            or not _same_connection(current, expected)
        ):
            return False
        store = _read_store()
        raw_profiles = store.get(_SHARED_PROFILE_KEY)
        if not isinstance(raw_profiles, dict):
            raw_profiles = {}
        raw_profiles.pop(current.id, None)
        store[_SHARED_PROFILE_KEY] = raw_profiles
        _write_store(store)
        removed = current
    try:
        _delete_credentials(removed)
    except Exception:
        logger.error(
            "Could not remove provisioning credentials system=%s",
            removed.id,
            exc_info=True,
        )
    return True


def _reconcile_provisioning_profiles() -> None:
    for profile in list(_shared_profiles().values()):
        if profile.status != "provisioning":
            continue
        job = latest_job(profile.id)
        if job is None or job.get("status") in {"failed", "cancelled"}:
            _remove_provisioning_profile(profile)


def _credentials_match(auth_type: str, credentials: Dict[str, str]) -> bool:
    if auth_type in {"basic", "form"}:
        return bool(credentials.get("username") and credentials.get("password"))
    if auth_type == "bearer":
        return bool(credentials.get("token"))
    if auth_type == "api_key":
        return bool(credentials.get("api_key"))
    return auth_type == "none"


def _public_profile(profile: SystemProfile) -> Dict[str, Any]:
    configured = bool(_read_credentials(profile)) or profile.credential.auth_type == "none"
    result = profile.to_public_dict(credential_configured=configured)
    result["discovery_job"] = latest_job(profile.id)
    return result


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
        source="manual",
        tags=semantic_tags(str(args.get("summary") or ""), path),
        confidence=1.0,
    )


def _prepare_registration(
    args: Dict[str, Any],
    user: str,
) -> tuple[
    SystemProfile,
    OperationDefinition | None,
    Dict[str, str],
    Dict[str, str],
    SystemProfile | None,
    bool,
]:
    system_id = str(args.get("system_id") or "").strip()
    name = str(args.get("name") or system_id).strip()
    auth_type = str(args.get("auth_type") or "none").strip().lower()
    connector_type = str(args.get("connector_type") or "rest_json").strip()
    if not _ID_RE.fullmatch(system_id):
        raise ValueError("system_id must contain only letters, digits, '-' or '_'")
    if not name or len(name) > 100:
        raise ValueError("name is required and must be at most 100 characters")
    if auth_type not in {"none", "basic", "bearer", "api_key", "form"}:
        raise ValueError("auth_type must be none, basic, bearer, api_key or form")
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

    profiles = _shared_profiles()
    existing = profiles.get(system_id)
    provider = existing.credential.provider if existing else _credential_ref(system_id)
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
    connector_config = (
        dict(existing.connector_config) if existing and not identity_changed else {}
    )
    connector_config["api_key_header"] = api_key_header if auth_type == "api_key" else ""
    profile = SystemProfile(
        id=system_id,
        name=name,
        connector_type=connector_type,
        base_url=base_url,
        credential=CredentialRef(provider=provider, auth_type=auth_type),
        status=existing.status if existing is not None else "active",
        verify_tls=args.get("verify_tls") is not False,
        timeout_seconds=timeout_seconds,
        connector_config=connector_config,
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
    return profile, operation, secret, existing_credentials, existing, identity_changed


def _registration_result(
    profile: SystemProfile,
    operation: OperationDefinition | None,
    identity_changed: bool,
) -> Dict[str, Any]:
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


def _commit_registration(
    user: str,
    profile: SystemProfile,
    operation: OperationDefinition | None,
    secret: Dict[str, str],
    existing_credentials: Dict[str, str],
    existing: SystemProfile | None,
    identity_changed: bool,
) -> Dict[str, Any]:
    auth_type = profile.credential.auth_type
    credentials_changed = auth_type != "none" and _credentials_match(auth_type, secret)
    if credentials_changed:
        _write_credentials(profile, secret)
    try:
        profiles = _shared_profiles()
        if existing is None and profile.id in profiles:
            raise ValueError("system_id was registered concurrently; use a new system_id")
        profiles[profile.id] = profile
        _save_shared_profiles(profiles)
    except Exception:
        if credentials_changed:
            try:
                if existing is not None and existing_credentials:
                    _write_credentials(existing, existing_credentials)
                else:
                    _delete_credentials(profile)
            except Exception:
                logger.error(
                    "Could not roll back business system credentials user=%s system=%s",
                    user,
                    profile.id,
                    exc_info=True,
                )
        raise
    return _registration_result(profile, operation, identity_changed)


def _register(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    prepared = _prepare_registration(args, user)
    return _commit_registration(user, *prepared)


def _register_and_discover(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    profile, operation, secret, existing_credentials, existing, identity_changed = (
        _prepare_registration(args, user)
    )
    credentials = (
        secret
        if _credentials_match(profile.credential.auth_type, secret)
        else existing_credentials
    )
    discovered = get_connector(profile.connector_type).discover(
        profile,
        credentials,
        source_hint=str(args.get("openapi_path") or "").strip(),
    )
    if not discovered.catalog.operations:
        raise ConnectorError("controlled discovery found no readable operations")
    profile.operation_catalog = discovered.catalog
    if discovered.connector_config:
        profile.connector_config = dict(discovered.connector_config)
    saved = _commit_registration(
        user,
        profile,
        operation,
        secret,
        existing_credentials,
        existing,
        identity_changed,
    )
    operations = [item.to_dict() for item in discovered.catalog.operations]
    return {
        **saved,
        "system_id": profile.id,
        "source": discovered.source,
        "count": len(operations),
        "operations": operations,
        "message": "系统连接、凭据引用和只读接口目录已一次性保存。",
    }


def _delete(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    system_id = str(args.get("system_id") or "").strip()
    job = latest_job(system_id)
    if job and job.get("status") in {"queued", "running", "cancelling"}:
        raise ValueError("business system discovery is still running; stop it before deletion")
    profiles = _shared_profiles()
    profile = profiles.get(system_id)
    if profile is None:
        raise ValueError("business system not found")
    reference_count = _workflow_reference_count(system_id)
    if reference_count:
        workflow_label = "workflow" if reference_count == 1 else "workflows"
        raise ValueError(
            f"business system is referenced by {reference_count} personal {workflow_label}"
        )
    profiles.pop(system_id)
    _save_shared_profiles(profiles)
    _delete_credentials(profile)
    return {"deleted": system_id}


def _profile(
    args: Dict[str, Any],
    user: str,
    *,
    allow_provisioning: bool = False,
) -> tuple[Dict[str, SystemProfile], SystemProfile]:
    profiles = _shared_profiles()
    system_id = str(args.get("system_id") or "").strip()
    profile = profiles.get(system_id)
    if profile is None:
        raise ValueError("business system not found")
    if profile.status != "active" and not allow_provisioning:
        raise ValueError("business system is not active")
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
    if result.connector_config:
        profile.connector_config = dict(result.connector_config)
    profiles[profile.id] = profile
    _save_shared_profiles(profiles)
    operations = [item.to_dict() for item in result.catalog.operations]
    return {
        "system_id": profile.id,
        "source": result.source,
        "count": len(operations),
        "operations": operations,
        "report": dict(result.report or {}),
    }


def _commit_discovery_result(
    expected: SystemProfile,
    result,
    operations: list[OperationDefinition],
) -> None:
    with _STORE_LOCK:
        profiles = _shared_profiles()
        current = profiles.get(expected.id)
        if current is None:
            raise ValueError("business system was deleted while discovery was running")
        if (
            current.base_url != expected.base_url
            or current.connector_type != expected.connector_type
            or current.credential.auth_type != expected.credential.auth_type
        ):
            raise ValueError("business system connection changed while discovery was running")
        current.operation_catalog = OperationCatalog(
            operations=operations,
            source=result.source,
        )
        current.status = "active"
        if result.connector_config:
            current.connector_config = dict(result.connector_config)
        store = _read_store()
        raw_profiles = store.get(_SHARED_PROFILE_KEY)
        if not isinstance(raw_profiles, dict):
            raw_profiles = {}
        raw_profiles[current.id] = current.to_storage_dict()
        store[_SHARED_PROFILE_KEY] = raw_profiles
        _write_store(store)


def _validate_discovery_result(
    profile: SystemProfile,
    result,
    update,
    cancelled,
) -> tuple[list[OperationDefinition], Dict[str, Any]]:
    validation_profile = replace(
        profile,
        connector_config=dict(result.connector_config or profile.connector_config),
        operation_catalog=result.catalog,
    )
    connector = get_connector(validation_profile.connector_type)
    credentials = _read_credentials(validation_profile)
    validated: list[OperationDefinition] = []
    rejected = 0
    candidate_ledger = [
        dict(item) for item in (result.report or {}).get("candidate_ledger", [])
        if isinstance(item, dict)
    ]
    candidates_by_operation = {
        str(item.get("operation_id") or ""): item
        for item in candidate_ledger
        if item.get("operation_id")
    }
    total = max(1, len(result.catalog.operations))
    for index, operation in enumerate(result.catalog.operations):
        if cancelled():
            from .jobs import DiscoveryCancelled

            raise DiscoveryCancelled("business discovery cancelled")
        update(
            phase="validating",
            progress=min(94, 78 + int(index / total * 16)),
            message=f"正在验证只读接口（{index + 1}/{total}）",
            metrics={
                "candidate_operations": len(result.catalog.operations),
                "validated_operations": len(validated),
                "rejected_operations": rejected,
            },
        )
        try:
            params = _query_params(validation_profile, operation, "近七天数据", {})
            called = connector.call(
                validation_profile,
                credentials,
                operation,
                params,
            )
            if called.data is None:
                raise ConnectorError("operation returned no readable data")
        except (ConnectorError, TypeError, ValueError) as exc:
            rejected += 1
            candidate = candidates_by_operation.get(operation.id)
            if candidate is not None:
                message = str(exc).lower()
                if "401" in message or "403" in message or "auth" in message or "login" in message:
                    reason = "authentication_failed"
                elif "timeout" in message:
                    reason = "validation_timeout"
                elif "required" in message or "parameter" in message:
                    reason = "missing_required_parameter"
                elif "no readable data" in message or "returned no" in message:
                    reason = "empty_response"
                elif "http" in message:
                    reason = "validation_http_error"
                else:
                    reason = "validation_failed"
                candidate.update({"status": "rejected", "reason": reason})
            continue
        validated_operation = replace(
            operation,
            rows_path=called.rows_path or operation.rows_path,
            response_shape=called.response_shape or operation.response_shape,
            response_fields=tuple(called.fields) or operation.response_fields,
            confidence=max(0.97, operation.confidence),
            evidence=tuple(dict.fromkeys(operation.evidence + ("受控只读请求验证通过",))),
        )
        validated.append(validated_operation)
        candidate = candidates_by_operation.get(operation.id)
        if candidate is not None:
            candidate.update({"status": "validated", "reason": "validated_read_only"})
    report = dict(result.report or {})
    report.update({
        "candidate_operations": len(result.catalog.operations),
        "validated_operations": len(validated),
        "rejected_operations": rejected,
        "rejected_candidates": sum(
            item.get("status") == "rejected" for item in candidate_ledger
        ),
        "candidate_ledger": candidate_ledger,
    })
    return validated, report


def _start_discovery(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    _profiles, registered = _profile(args, user, allow_provisioning=True)
    source_hint = str(args.get("openapi_path") or "").strip()

    def runner(update, cancelled):
        _current_profiles, profile = _profile(
            {"system_id": registered.id},
            user,
            allow_provisioning=True,
        )
        connector = get_connector(profile.connector_type)
        discovered = connector.discover(
            profile,
            _read_credentials(profile),
            source_hint=source_hint,
            progress=update,
            cancelled=cancelled,
        )
        validated, report = _validate_discovery_result(
            profile,
            discovered,
            update,
            cancelled,
        )
        if not validated:
            raise ConnectorError("automatic discovery found candidates, but none passed read-only validation")
        update(
            phase="publishing",
            progress=96,
            message="正在发布已验证的业务操作",
            metrics={
                "candidate_operations": len(discovered.catalog.operations),
                "validated_operations": len(validated),
                "rejected_operations": report.get("rejected_operations") or 0,
            },
        )
        _commit_discovery_result(profile, discovered, validated)
        rejected = int(report.get("rejected_operations") or 0)
        return {
            "status": "partial" if rejected else "completed",
            "source": discovered.source,
            "operation_count": len(validated),
            "report": report,
            "message": (
                f"自动发现完成，已发布 {len(validated)} 个只读业务操作"
                + (f"，跳过 {rejected} 个未通过验证的候选" if rejected else "")
            ),
        }

    def on_terminal(status: str) -> None:
        if status in {"failed", "cancelled"} and registered.status == "provisioning":
            _remove_provisioning_profile(registered)

    return {"job": start_job(registered.id, runner, on_terminal=on_terminal)}


def _register_and_start_discovery(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    profile, operation, secret, existing_credentials, existing, identity_changed = (
        _prepare_registration(args, user)
    )
    if existing is None:
        profile = replace(profile, status="provisioning")
    saved = _commit_registration(
        user,
        profile,
        operation,
        secret,
        existing_credentials,
        existing,
        identity_changed,
    )
    try:
        started = _start_discovery({
            "system_id": saved["system"]["id"],
            "openapi_path": str(args.get("openapi_path") or "").strip(),
        }, user)
    except Exception:
        if profile.status == "provisioning":
            _remove_provisioning_profile(profile)
        raise
    return {**saved, **started}


def _list_discovery_jobs(args: Dict[str, Any]) -> Dict[str, Any]:
    system_id = str(args.get("system_id") or "").strip()
    return {"jobs": list_jobs(system_id=system_id)}


def _get_discovery_job(args: Dict[str, Any]) -> Dict[str, Any]:
    return {"job": get_job(str(args.get("job_id") or "").strip())}


def _cancel_discovery_job(args: Dict[str, Any]) -> Dict[str, Any]:
    return {"job": cancel_job(str(args.get("job_id") or "").strip())}


def _save_operation(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    profiles, profile = _profile(args, user)
    operation = _manual_operation(args, profile)
    profile.operation_catalog.source = "manual"
    profile.operation_catalog.upsert(operation)
    profiles[profile.id] = profile
    _save_shared_profiles(profiles)
    return {"system_id": profile.id, "operation": operation.to_dict()}


def _call(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    _profiles, profile = _profile(args, user)
    operation_id = str(args.get("operation_id") or "").strip()
    operation = profile.operation_catalog.get(operation_id)
    if operation is None or operation.method not in {"GET", "POST"}:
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
    if (
        result.rows_path != operation.rows_path
        or result.response_shape != operation.response_shape
        or tuple(result.fields) != tuple(operation.response_fields)
    ):
        operation = replace(
            operation,
            rows_path=result.rows_path,
            response_shape=result.response_shape,
            response_fields=tuple(result.fields),
            tags=semantic_tags(
                operation.summary,
                operation.path,
                " ".join(result.fields),
            ),
        )
    query = str(args.get("query") or operation.summary or operation.id).strip()
    return {
        "system_id": profile.id,
        "system_name": profile.name,
        "operation_id": operation_id,
        "count": result.count,
        "truncated": result.truncated,
        "rows_path": result.rows_path,
        "response_shape": result.response_shape,
        "fields": list(result.fields),
        "data": result.data,
        "workflow_step": _workflow_step_candidate(profile, operation, query, params),
    }


def _test_connection(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    _profiles, profile = _profile(args, user)
    operations = list(profile.operation_catalog.operations)
    if not operations:
        raise ValueError("business system has no discovered or manually configured read-only operations")
    operation_id = str(args.get("operation_id") or "").strip()
    operation = profile.operation_catalog.get(operation_id) if operation_id else operations[0]
    if operation is None or operation.method not in {"GET", "POST"}:
        raise ValueError("read-only operation not found")
    overrides = args.get("params") or {}
    if not isinstance(overrides, dict):
        raise ValueError("params must be an object")
    params = _query_params(profile, operation, "近七天数据", overrides)
    result = get_connector(profile.connector_type).call(
        profile,
        _read_credentials(profile),
        operation,
        params,
    )
    return {
        "system_id": profile.id,
        "operation_id": operation.id,
        "reachable": True,
        "count": result.count,
        "rows_path": result.rows_path,
        "response_shape": result.response_shape,
        "fields": list(result.fields),
    }


_QUERY_GROUPS = {
    "water_level": ("water level", "waterlevel", "level", "水位", "液位", "池位"),
    "flow": ("flow", "流量", "水量"),
    "pressure": ("pressure", "压力"),
    "quality": ("quality", "cod", "氨氮", "总磷", "水质"),
    "inventory": ("inventory", "stock", "库存", "仓储"),
    "asset": ("asset", "device", "equipment", "资产", "设备"),
    "customer": ("customer", "crm", "客户"),
}


def _query_operation(profile: SystemProfile, query: str) -> OperationDefinition:
    operations = list(profile.operation_catalog.operations)
    if not operations:
        raise ValueError("business system has no discovered read-only operations")
    lowered = query.lower()
    query_tags = set(semantic_tags(query))
    query_words = {
        word for word in re.findall(r"[a-zA-Z][a-zA-Z0-9_-]{2,}", lowered)
        if word not in {"the", "and", "from", "with", "table", "data"}
    }

    scored = []
    for operation in operations:
        haystack = " ".join([
            operation.id,
            operation.summary,
            operation.path,
            " ".join(operation.response_fields),
            " ".join(operation.tags),
        ]).lower()
        score = sum(2 for word in query_words if word in haystack)
        score += 8 * len(query_tags.intersection(operation.tags))
        for tag, synonyms in _QUERY_GROUPS.items():
            if any(word in lowered for word in synonyms) and tag in operation.tags:
                score += 12
        score += int(operation.confidence * 2)
        scored.append((score, operation))
    scored.sort(key=lambda item: (item[0], item[1].confidence), reverse=True)
    best_score, best = scored[0]
    if len(scored) > 1 and best_score <= 2:
        raise ValueError("the request does not match a discovered read-only operation with enough confidence")
    if len(scored) > 1 and best_score == scored[1][0] and best_score < 10:
        raise ValueError("multiple discovered operations match the request; a more specific metric is required")
    return best


def _format_date(value: date, value_format: str, *, end: bool = False) -> Any:
    normalized = str(value_format or "").lower()
    if "unix" in normalized or "epoch" in normalized:
        point = datetime.combine(value, datetime.max.time() if end else datetime.min.time())
        return int(point.timestamp() * (1000 if "ms" in normalized else 1))
    if "time" in normalized:
        suffix = "T23:59:59" if end else "T00:00:00"
        return f"{value.isoformat()}{suffix}"
    return value.isoformat()


def _parameter_role(parameter: OperationParameter) -> str:
    name = parameter.name.lower().replace("-", "_")
    if any(part in name for part in ("start", "begin", "from", "since")):
        return "date_start"
    if any(part in name for part in ("end", "until", "finish", "to_date")):
        return "date_end"
    if name in {"date", "day", "stat_date"}:
        return "date_start"
    if name in {"page", "page_no", "pageno", "current_page"}:
        return "page"
    if name in {"page_size", "pagesize", "limit", "size"}:
        return "page_size"
    if parameter.location == "path" and any(
        part in name for part in ("plant", "site", "factory", "system")
    ):
        return "system_id"
    return ""


def _query_params(
    profile: SystemProfile,
    operation: OperationDefinition,
    query: str,
    overrides: Dict[str, Any],
) -> Dict[str, Any]:
    params = dict(overrides)
    today = datetime.now().astimezone().date()
    days_match = re.search(r"(?:近|最近|过去|last|past)\s*(\d{1,3})\s*(?:天|日|days?)", query, re.IGNORECASE)
    days = max(1, min(366, int(days_match.group(1)))) if days_match else 7
    start = today - timedelta(days=days - 1)
    for parameter in operation.parameters:
        if parameter.name in params:
            continue
        role = _parameter_role(parameter)
        if role == "date_start":
            params[parameter.name] = _format_date(start, parameter.value_format)
        elif role == "date_end":
            params[parameter.name] = _format_date(today, parameter.value_format, end=True)
        elif role == "page":
            params[parameter.name] = 1
        elif role == "page_size":
            params[parameter.name] = 200
        elif role == "system_id":
            params[parameter.name] = profile.id
        elif parameter.example is not None:
            params[parameter.name] = parameter.example
        elif parameter.required:
            raise ValueError(f"discovered operation requires an unresolved parameter: {parameter.name}")
    return params


def _workflow_step_candidate(
    profile: SystemProfile,
    operation: OperationDefinition,
    query: str,
    params: Dict[str, Any],
) -> Dict[str, Any]:
    parameters = {item.name: item for item in operation.parameters}
    bindings: Dict[str, Any] = {}
    for name, value in params.items():
        parameter = parameters.get(name)
        role = _parameter_role(parameter) if parameter is not None else ""
        if role == "date_start":
            bindings[name] = "{{date_start}}"
        elif role == "date_end":
            bindings[name] = "{{date_end}}"
        elif role == "system_id":
            bindings[name] = "{{system_id}}"
        else:
            bindings[name] = value
    return {
        "system_id": profile.id,
        "system_name": profile.name,
        "operation_id": operation.id,
        "query": query[:500],
        "parameter_bindings": bindings,
        "field_mapping": {},
    }


def _auto_query(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    _profiles, profile = _profile(args, user)
    if args.get("refresh_discovery") is True:
        raise ValueError("only administrators can rediscover shared business systems")
    if not profile.operation_catalog.operations:
        raise ValueError("business system has no configured read-only operations; contact an administrator")
    query = str(args.get("query") or "").strip()
    if not query:
        raise ValueError("query is required for auto_query")
    operation = _query_operation(profile, query)
    overrides = args.get("params") or {}
    if not isinstance(overrides, dict):
        raise ValueError("params must be an object")
    params = _query_params(profile, operation, query, overrides)
    called = _call({
        "system_id": profile.id,
        "operation_id": operation.id,
        "params": params,
    }, user)
    return {
        **called,
        "query": query,
        "discovery_refreshed": False,
        "selected_operation": operation.to_dict(),
        "resolved_params": params,
        "workflow_step": _workflow_step_candidate(profile, operation, query, params),
        "message": "已通过受控发现目录选择只读接口并完成查询。",
    }


def _workflow_public(
    workflow: WorkflowRecipe,
    user: str,
    category_state: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    category_state = category_state or _user_workflow_category_state(user)
    valid_category_ids = {item["id"] for item in category_state["categories"]}
    category_id = workflow.category_id
    if category_id not in valid_category_ids:
        category_id = category_state["default_category_id"]
    systems = []
    for step in workflow.steps:
        item = {"id": step.system_id, "name": step.system_name or step.system_id}
        if item not in systems:
            systems.append(item)
    return {
        "id": workflow.id,
        "name": workflow.name,
        "skill_name": workflow.skill_name,
        "description": workflow.description,
        "instructions_markdown": workflow.instructions_markdown or _workflow_instructions(workflow),
        "category_id": category_id,
        "category_name": _workflow_category_name(category_state, category_id),
        "input_schema": [dict(item) for item in workflow.inputs],
        "output_format": workflow.output_format,
        "step_count": len(workflow.steps),
        "systems": systems,
        "created_at": workflow.created_at,
        "updated_at": workflow.updated_at,
    }


def _markdown_inline(value: Any) -> str:
    return " ".join(str(value or "").split()).replace("|", "\\|")


def _workflow_instructions(workflow: WorkflowRecipe) -> str:
    """Render a readable, credential-free description from verified recipe data."""
    description = _markdown_inline(workflow.description) or "按已验证的只读步骤查询业务系统并汇总结果。"
    systems = []
    for step in workflow.steps:
        name = _markdown_inline(step.system_name or step.system_id)
        if name and name not in systems:
            systems.append(name)

    lines = [
        f"# {_markdown_inline(workflow.name)}",
        "",
        "## 功能说明",
        "",
        description,
        "",
        "## 适用场景",
        "",
        "需要按相同业务口径重复查询并汇总数据时使用。",
        "",
        "## 数据来源",
        "",
    ]
    lines.extend(f"- {name}" for name in systems)
    lines.extend(["", "## 输入参数", ""])
    for item in workflow.inputs:
        label = _markdown_inline(item.get("label") or item.get("name"))
        default = item.get("default")
        suffix = f"，默认值：{_markdown_inline(default)}" if default not in (None, "") else ""
        lines.append(f"- **{label}**：运行本 Skill 时填写{suffix}。")
    lines.extend(["", "## 执行步骤", ""])
    for index, step in enumerate(workflow.steps, start=1):
        system_name = _markdown_inline(step.system_name or step.system_id)
        lines.append(f"{index}. 从 {system_name} 执行保存时验证通过的只读数据查询。")
    output_label = "Excel 文件" if workflow.output_format == "xlsx" else "合并表格"
    lines.extend([
        "",
        "## 输出内容",
        "",
        f"按数据来源汇总为{output_label}，并保留来源系统标识。",
        "",
        "## 使用限制",
        "",
        "- 仅执行保存时验证通过的只读操作，不会重新发现或改选接口。",
        "- 业务接口或字段发生变化后，需要重新查询并保存新版 Skill。",
        "- 本说明不包含凭据、接口响应或历史查询结果。",
    ])
    return "\n".join(lines)[:20000]


def _workflow_fingerprint(steps: tuple[WorkflowStep, ...]) -> str:
    canonical = [{
        "system_id": step.system_id,
        "operation_id": step.operation_id,
        "parameter_bindings": step.parameter_bindings,
        "field_mapping": step.field_mapping,
    } for step in steps]
    encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _workflow_default_days(steps: tuple[WorkflowStep, ...]) -> int:
    for step in steps:
        match = re.search(
            r"(?:近|最近|过去|last|past)\s*(\d{1,3})\s*(?:天|日|days?)",
            step.query,
            re.IGNORECASE,
        )
        if match:
            return max(1, min(366, int(match.group(1))))
    return 7


def _validate_workflow_steps(raw_steps: Any, user: str) -> tuple[WorkflowStep, ...]:
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ValueError("a completed business query is required")
    profiles = {
        system_id: profile
        for system_id, profile in _shared_profiles().items()
        if profile.status == "active"
    }
    steps = []
    for raw in raw_steps[:20]:
        step = WorkflowStep.from_dict(raw)
        profile = profiles.get(step.system_id)
        operation = profile.operation_catalog.get(step.operation_id) if profile else None
        if profile is None or operation is None or operation.method != "GET":
            raise ValueError("workflow contains an unavailable read-only operation")
        for key in (*step.parameter_bindings.keys(), *step.field_mapping.keys()):
            if re.search(r"password|token|secret|api.?key|cookie|authorization", str(key), re.IGNORECASE):
                raise ValueError("workflow cannot store credential fields")
        steps.append(replace(step, system_name=profile.name))
    return tuple(steps)


def _save_workflow(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    steps = _validate_workflow_steps(args.get("steps"), user)
    name = str(args.get("name") or "").strip()
    if not name or len(name) > 120:
        raise ValueError("workflow name is required and must be at most 120 characters")
    description = str(args.get("description") or "").strip()[:500]
    defaults = args.get("default_inputs") or {}
    if not isinstance(defaults, dict):
        raise ValueError("default_inputs must be an object")
    try:
        days = int(defaults.get("days", _workflow_default_days(steps)))
    except (TypeError, ValueError):
        raise ValueError("days must be an integer") from None
    if days < 1 or days > 366:
        raise ValueError("days must be between 1 and 366")
    output = str(defaults.get("output") or args.get("output_format") or "table").strip()
    if output not in {"table", "xlsx"}:
        raise ValueError("output must be table or xlsx")
    category_state = _user_workflow_category_state(user)
    category_id = str(args.get("category_id") or category_state["default_category_id"]).strip()
    if category_id not in {item["id"] for item in category_state["categories"]}:
        raise ValueError("workflow category not found")

    fingerprint = _workflow_fingerprint(steps)
    workflows = _user_workflows(user)
    existing = next(
        (item for item in workflows.values() if item.fingerprint == fingerprint),
        None,
    )
    workflow_id = existing.id if existing else f"workflow-{fingerprint[:20]}"
    skill_name = existing.skill_name if existing else f"business-workflow-{fingerprint[:20]}"
    now = datetime.now().astimezone().isoformat()
    workflow = WorkflowRecipe(
        id=workflow_id,
        name=name,
        skill_name=skill_name,
        description=description or f"按已验证步骤查询 {len(steps)} 个业务系统并汇总结果。",
        category_id=category_id,
        steps=steps,
        inputs=(
            {
                "name": "days",
                "label": "查询天数",
                "type": "integer",
                "required": True,
                "default": days,
                "minimum": 1,
                "maximum": 366,
            },
            {
                "name": "output",
                "label": "输出方式",
                "type": "enum",
                "required": True,
                "default": output,
                "options": ["table", "xlsx"],
            },
        ),
        output_format=output,
        fingerprint=fingerprint,
        created_at=existing.created_at if existing else now,
        updated_at=now,
    )
    workflow = replace(workflow, instructions_markdown=_workflow_instructions(workflow))
    workflows[workflow.id] = workflow
    _save_user_workflows(user, workflows)
    return {
        "workflow": _workflow_public(workflow, user, category_state),
        "updated": existing is not None,
        "skill": {
            "name": workflow.skill_name,
            "display_name": workflow.name,
            "description": workflow.description,
            "instructions_markdown": workflow.instructions_markdown,
        },
    }


def _delete_workflow(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    workflow_id = str(args.get("workflow_id") or "").strip()
    workflows = _user_workflows(user)
    workflow = workflows.pop(workflow_id, None)
    if workflow is None:
        raise ValueError("business workflow not found")
    _save_user_workflows(user, workflows)
    return {"deleted": workflow_id, "skill_name": workflow.skill_name}


def _set_workflow_category(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    workflow_id = str(args.get("workflow_id") or "").strip()
    category_id = str(args.get("category_id") or "").strip()
    workflows = _user_workflows(user)
    workflow = workflows.get(workflow_id)
    if workflow is None:
        raise ValueError("business workflow not found")
    category_state = _user_workflow_category_state(user)
    if category_id not in {item["id"] for item in category_state["categories"]}:
        raise ValueError("workflow category not found")
    workflow = replace(
        workflow,
        category_id=category_id,
        updated_at=datetime.now().astimezone().isoformat(),
    )
    workflows[workflow_id] = workflow
    _save_user_workflows(user, workflows)
    return {"workflow": _workflow_public(workflow, user, category_state)}


def _validate_workflow_inputs(
    workflow: WorkflowRecipe,
    raw_inputs: Any,
) -> Dict[str, Any]:
    if raw_inputs is None:
        raw_inputs = {}
    if not isinstance(raw_inputs, dict):
        raise ValueError("workflow_inputs must be an object")
    allowed = {str(item.get("name") or "") for item in workflow.inputs}
    unknown = set(raw_inputs).difference(allowed)
    if unknown:
        raise ValueError(f"unsupported workflow inputs: {', '.join(sorted(unknown))}")
    values: Dict[str, Any] = {}
    for item in workflow.inputs:
        name = str(item.get("name") or "")
        value = raw_inputs.get(name, item.get("default"))
        if value is None and item.get("required") is True:
            raise ValueError(f"workflow input is required: {name}")
        if item.get("type") == "integer":
            if isinstance(value, bool):
                raise ValueError(f"workflow input must be an integer: {name}")
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise ValueError(f"workflow input must be an integer: {name}") from None
            minimum = int(item.get("minimum", value))
            maximum = int(item.get("maximum", value))
            if value < minimum or value > maximum:
                raise ValueError(f"workflow input is outside the allowed range: {name}")
        elif item.get("type") == "enum":
            options = [str(option) for option in item.get("options") or []]
            value = str(value)
            if value not in options:
                raise ValueError(f"workflow input is not an allowed option: {name}")
        values[name] = value
    return values


def _render_workflow_params(
    profile: SystemProfile,
    operation: OperationDefinition,
    step: WorkflowStep,
    inputs: Dict[str, Any],
) -> Dict[str, Any]:
    days = int(inputs.get("days") or 7)
    today = datetime.now().astimezone().date()
    start = today - timedelta(days=days - 1)
    parameters = {item.name: item for item in operation.parameters}
    params: Dict[str, Any] = {}
    for name, binding in step.parameter_bindings.items():
        parameter = parameters.get(name)
        value_format = parameter.value_format if parameter is not None else ""
        if binding == "{{date_start}}":
            params[name] = _format_date(start, value_format)
        elif binding == "{{date_end}}":
            params[name] = _format_date(today, value_format, end=True)
        elif binding == "{{system_id}}":
            params[name] = profile.id
        else:
            params[name] = binding
    if not step.parameter_bindings:
        query = step.query or f"近{days}天数据"
        params = _query_params(profile, operation, query, {})
    return params


def _run_workflow(args: Dict[str, Any], user: str) -> Dict[str, Any]:
    workflow_id = str(args.get("workflow_id") or "").strip()
    workflow = _user_workflows(user).get(workflow_id)
    if workflow is None:
        raise ValueError("business workflow not found")
    inputs = _validate_workflow_inputs(workflow, args.get("workflow_inputs"))
    profiles = {
        system_id: profile
        for system_id, profile in _shared_profiles().items()
        if profile.status == "active"
    }
    rows: list[Dict[str, Any]] = []
    step_results = []
    failures = []
    truncated = False
    for step in workflow.steps:
        profile = profiles.get(step.system_id)
        operation = profile.operation_catalog.get(step.operation_id) if profile else None
        if profile is None or operation is None or operation.method != "GET":
            failures.append({
                "system_id": step.system_id,
                "operation_id": step.operation_id,
                "error": "已保存的只读接口当前不可用",
            })
            continue
        try:
            params = _render_workflow_params(profile, operation, step, inputs)
            called = _call({
                "system_id": profile.id,
                "operation_id": operation.id,
                "params": params,
            }, user)
        except (ConnectorError, OSError, RuntimeError, TypeError, ValueError) as exc:
            failures.append({
                "system_id": profile.id,
                "operation_id": operation.id,
                "error": str(exc),
            })
            continue
        data = called.get("data")
        source_rows = data if isinstance(data, list) else [data]
        added = 0
        for raw in source_rows:
            if len(rows) >= 200:
                truncated = True
                break
            if not isinstance(raw, dict):
                raw = {"value": raw}
            normalized = {
                str(step.field_mapping.get(str(key)) or key): value
                for key, value in raw.items()
            }
            normalized.setdefault("source_system_id", profile.id)
            normalized.setdefault("source_system", profile.name)
            rows.append(normalized)
            added += 1
        step_results.append({
            "system_id": profile.id,
            "system_name": profile.name,
            "operation_id": operation.id,
            "count": called.get("count"),
            "returned": added,
        })
        truncated = truncated or called.get("truncated") is True
    if not step_results:
        raise ValueError("all workflow steps failed")

    result = {
        "workflow": _workflow_public(workflow, user),
        "inputs": inputs,
        "count": len(rows),
        "truncated": truncated,
        "partial": bool(failures),
        "steps": step_results,
        "failures": failures,
        "data": rows,
        "message": "已按保存的用户级工作流执行，不重新发现接口。",
    }
    if inputs.get("output") == "xlsx":
        columns = []
        seen = set()
        for row in rows:
            for key in row:
                if key not in seen and len(columns) < 100:
                    seen.add(key)
                    columns.append({"key": key, "label": key})
        result.update(_export({"title": workflow.name, "columns": columns, "rows": rows}, user))
    return result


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
        "message": "Excel 已生成并登记为可下载文件，最终回答只需说明内容，不要重复输出下载链接。",
    }


def _handle(args: Dict[str, Any], *, admin_authorized: bool = False, **_kwargs) -> str:
    user = _current_user()
    if not user:
        return json.dumps({"success": False, "error": "业务系统工具需要已登录的网页用户"}, ensure_ascii=False)
    action = str(args.get("action") or "").strip()
    try:
        if action in _MANAGEMENT_ACTIONS and not admin_authorized:
            raise ValueError("administrator permission is required for business system management")
        if action == "register_system":
            result = _register(args, user)
        elif action == "register_and_discover":
            result = _register_and_discover(args, user)
        elif action == "register_and_start_discovery":
            result = _register_and_start_discovery(args, user)
        elif action == "list_systems":
            _reconcile_provisioning_profiles()
            result = {"systems": [_public_profile(item) for item in _shared_profiles().values()]}
        elif action == "delete_system":
            result = _delete(args, user)
        elif action == "discover_openapi":
            result = _discover(args, user)
        elif action == "start_discovery":
            result = _start_discovery(args, user)
        elif action == "list_discovery_jobs":
            result = _list_discovery_jobs(args)
        elif action == "get_discovery_job":
            result = _get_discovery_job(args)
        elif action == "cancel_discovery_job":
            result = _cancel_discovery_job(args)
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
        elif action == "test_connection":
            result = _test_connection(args, user)
        elif action == "auto_query":
            result = _auto_query(args, user)
        elif action == "list_workflows":
            category_state = _user_workflow_category_state(user)
            result = {
                "workflows": [
                    _workflow_public(item, user, category_state)
                    for item in _user_workflows(user).values()
                ],
            }
        elif action == "list_all_workflows":
            result = {"workflows": _all_workflows_public()}
        elif action == "save_workflow":
            result = _save_workflow(args, user)
        elif action == "delete_workflow":
            result = _delete_workflow(args, user)
        elif action == "purge_user_workflows":
            target_user = str(args.get("employee_id") or "").strip()
            result = _purge_user_workflows(target_user)
        elif action == "set_workflow_category":
            result = _set_workflow_category(args, user)
        elif action == "list_workflow_categories":
            result = _workflow_categories_public(user)
        elif action == "create_workflow_category":
            result = _create_workflow_category(args, user)
        elif action == "rename_workflow_category":
            result = _rename_workflow_category(args, user)
        elif action == "delete_workflow_category":
            result = _delete_workflow_category(args, user)
        elif action == "run_workflow":
            result = _run_workflow(args, user)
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
            "调用管理员已配置并向所有登录用户开放的异构业务 REST 系统。优先使用 auto_query 根据自然语言要求"
            "从已确认的只读接口目录选择接口、解析时间参数并查询数据；"
            "也可列出目录、执行已知只读操作、运行当前用户已保存的工作流并生成 Excel。"
            "运行已选择的业务工作流 Skill 时必须使用 run_workflow，不得重新发现或改选接口。"
            "凭据不会暴露给模型，调用时只使用 system_id 或 workflow_id；"
            "不得在回答中复述密码、Token 或 API Key。目录缺失或失效时应提示用户联系管理员，"
            "不得改用其他工具猜测路径、端口或子域名。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "list_systems", "list_operations", "call_operation", "auto_query",
                        "list_workflows", "run_workflow", "export_xlsx",
                    ],
                },
                "system_id": {"type": "string", "description": "稳定的系统 ID，例如 plant-a。"},
                "operation_id": {
                    "type": "string",
                    "description": "已发现的只读操作 ID。",
                },
                "params": {"type": "object", "additionalProperties": True},
                "query": {"type": "string", "description": "用户的自然语言数据要求，供 auto_query 选择接口和解析参数。"},
                "workflow_id": {"type": "string", "description": "当前用户已保存的业务工作流 ID。"},
                "workflow_inputs": {
                    "type": "object",
                    "description": "本次工作流输入，只覆盖已声明参数，不修改默认值。",
                    "additionalProperties": True,
                },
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
