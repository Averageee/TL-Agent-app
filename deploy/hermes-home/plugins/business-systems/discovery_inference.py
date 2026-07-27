"""Convert captured browser evidence into durable operation definitions."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any, Dict
from urllib.parse import parse_qsl, urlsplit

from .discovery_common import (
    SAFE_TEXT,
    SECRET_NAME,
    TOKEN_NAMES,
    UNSAFE_TEXT,
    find_row_list,
    flatten_scalars,
    operation_id,
    operation_path,
    origin_allowed,
    response_fields,
    safe_scalar,
    semantic_tags,
    value_format,
)
from .models import OperationDefinition, OperationParameter, SystemProfile


_USERNAME_FIELD = re.compile(
    r"user(?:name)?|account|login(?:name)?|employee|phone|mobile|用户|账号",
    re.IGNORECASE,
)
_PASSWORD_FIELD = re.compile(r"password|passwd|pwd|secret|密码", re.IGNORECASE)
_EPHEMERAL_LOGIN_FIELD = re.compile(r"captcha|verification|verify|otp|验证码", re.IGNORECASE)


def _token_path(value: Any, prefix: str = "", depth: int = 0) -> str:
    if depth > 6 or not isinstance(value, dict):
        return ""
    normalized_tokens = {name.lower().replace("_", "") for name in TOKEN_NAMES}
    for key, item in list(value.items())[:100]:
        path = f"{prefix}.{key}".strip(".")
        if (
            str(key).lower().replace("_", "") in normalized_tokens
            and item is not None
            and item is not False
            and item != ""
        ):
            return path
        found = _token_path(item, path, depth + 1)
        if found:
            return found
    return ""


def _credential_fields(capture: Dict[str, Any], login_info: Dict[str, Any]) -> tuple[str, str]:
    body = capture.get("body") if isinstance(capture.get("body"), dict) else {}
    keys = [str(key)[:80] for key in body]
    password_field = next((key for key in keys if _PASSWORD_FIELD.search(key)), "")
    username_field = next((
        key for key in keys
        if key != password_field and _USERNAME_FIELD.search(key)
    ), "")
    return (
        username_field or str(login_info.get("username_field") or "username")[:80],
        password_field or str(login_info.get("password_field") or "password")[:80],
    )


def login_configuration(
    profile: SystemProfile,
    login_info: Dict[str, Any],
    captures: list[Dict[str, Any]],
) -> Dict[str, Any]:
    if profile.credential.auth_type != "form":
        return dict(profile.connector_config)
    login_capture = next((
        item for item in captures
        if any(_PASSWORD_FIELD.search(str(key)) for key in item.get("body", {}))
    ), None) or next((
        item for item in captures
        if item.get("label") == "login"
    ), None)
    login_url = str((login_capture or {}).get("url") or login_info.get("form_action") or "")
    if not login_url or not origin_allowed(profile, login_url):
        raise RuntimeError("login request was not observed on an allowed API origin")
    login_body = (login_capture or {}).get("response_body")
    token_path = _token_path(login_body)
    username_field, password_field = _credential_fields(login_capture or {}, login_info)
    login_extra_fields = {
        str(key)[:80]: safe_scalar(value)
        for key, value in (login_capture or {}).get("body", {}).items()
        if (
            str(key) not in {username_field, password_field}
            and not SECRET_NAME.search(str(key))
            and not _USERNAME_FIELD.search(str(key))
            and not _PASSWORD_FIELD.search(str(key))
            and not _EPHEMERAL_LOGIN_FIELD.search(str(key))
            and value != "***"
            and safe_scalar(value) is not None
        )
    }
    config = dict(profile.connector_config)
    config.update({
        "login_path": operation_path(profile, login_url),
        "login_encoding": str((login_capture or {}).get("request_encoding") or "form"),
        "username_field": username_field,
        "password_field": password_field,
        "login_extra_fields": dict(list(login_extra_fields.items())[:20]),
        "token_path": token_path,
        "token_header": "Authorization",
        "token_prefix": "Bearer" if token_path else "",
    })
    return config


def build_operations(
    profile: SystemProfile,
    captures: list[Dict[str, Any]],
) -> list[OperationDefinition]:
    operations: list[OperationDefinition] = []
    capture_values: list[tuple[str, Dict[str, set[str]]]] = []
    seen: set[tuple[str, str]] = set()
    for capture in captures:
        method = str(capture.get("method") or "GET").upper()
        parsed = urlsplit(str(capture.get("url") or ""))
        if not origin_allowed(profile, str(capture.get("url") or "")):
            continue
        if method not in {"GET", "POST"} or not 200 <= int(capture.get("status") or 0) < 300:
            continue
        label = str(capture.get("label") or "").strip()
        body_values = capture.get("body") if isinstance(capture.get("body"), dict) else {}
        if label == "login" or any(SECRET_NAME.search(str(key)) for key in body_values):
            continue
        if method == "POST" and (not SAFE_TEXT.search(label) or UNSAFE_TEXT.search(label)):
            continue
        response_body = capture.get("response_body")
        rows_path, rows = find_row_list(response_body)
        fields = response_fields(rows)
        if not rows_path or not fields:
            continue
        path = operation_path(profile, str(capture.get("url") or ""))
        key = (method, path)
        if key in seen:
            continue
        seen.add(key)
        parameters: list[OperationParameter] = []
        for name, value in dict(parse_qsl(parsed.query, keep_blank_values=True)).items():
            parameters.append(OperationParameter(
                name=str(name)[:80],
                location="query",
                value_format=value_format(value),
                example=safe_scalar(value),
            ))
        for name, value in body_values.items():
            if value == "***":
                continue
            parameters.append(OperationParameter(
                name=str(name)[:80],
                location="body",
                value_format=value_format(value),
                example=safe_scalar(value),
            ))
        page_title = str(capture.get("page_title") or "").strip()
        summary = label or page_title or parsed.path.rsplit("/", 1)[-1] or "discovered query"
        operation = OperationDefinition(
            id=operation_id(method, path, len(operations) + 1),
            method=method,
            path=path,
            summary=summary[:240],
            parameters=tuple(parameters[:40]),
            rows_path=rows_path,
            source="playwright-network",
            response_fields=fields,
            tags=semantic_tags(summary, path, " ".join(fields)),
            confidence=0.96 if method == "GET" else 0.92,
            request_encoding=str(capture.get("request_encoding") or ""),
            evidence=tuple(filter(None, (
                f"页面：{page_title}" if page_title else "",
                f"操作：{label}" if label else "",
                "Playwright 捕获到成功 JSON 响应",
            ))),
        )
        operations.append(operation)
        values: Dict[str, set[str]] = {}
        flatten_scalars(response_body, values)
        capture_values.append((operation.id, values))
        if len(operations) >= 100:
            break

    resolved: list[OperationDefinition] = []
    for operation in operations:
        dependencies: list[str] = []
        for parameter in operation.parameters:
            if parameter.example is None:
                continue
            normalized = parameter.name.lower().replace("_", "")
            example = str(parameter.example)
            for producer_id, values in capture_values:
                if producer_id != operation.id and example in values.get(normalized, set()):
                    dependencies.append(producer_id)
                    break
        resolved.append(replace(operation, dependencies=tuple(dict.fromkeys(dependencies))))
    return resolved
