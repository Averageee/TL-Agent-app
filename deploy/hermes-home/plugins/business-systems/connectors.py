"""Connector contract and the first read-only REST JSON implementation."""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, Iterator
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import httpx

from .discovery import discover_with_browser, response_fields, semantic_tags
from .discovery_common import allowed_origins, infer_response_shape, url_origin
from .jobs import DiscoveryCancelled
from .models import (
    ConnectorCallResult,
    DiscoveryResult,
    OperationCatalog,
    OperationDefinition,
    OperationParameter,
    SystemProfile,
)


_MAX_RESPONSE_BYTES = 2_000_000
_MAX_RESULT_ROWS = 200
_SECRET_KEYS = {
    "password", "passwd", "token", "access_token", "authorization", "cookie",
    "secret", "api_key", "apikey",
}


class ConnectorError(ValueError):
    """A user-actionable connector failure that is safe to return to the model."""


class BusinessConnector(ABC):
    """Read-only contract implemented by every business-system connector."""

    connector_type: str

    @abstractmethod
    def validate_profile(self, profile: SystemProfile) -> None:
        """Validate connector-owned non-secret profile fields."""

    @abstractmethod
    def validate_operation_path(self, profile: SystemProfile, path: str) -> None:
        """Validate that an operation remains inside the connector boundary."""

    @abstractmethod
    def discover(
        self,
        profile: SystemProfile,
        credentials: Dict[str, str],
        *,
        source_hint: str = "",
        progress=None,
        cancelled=None,
    ) -> DiscoveryResult:
        """Discover supported read-only operations."""

    @abstractmethod
    def call(
        self,
        profile: SystemProfile,
        credentials: Dict[str, str],
        operation: OperationDefinition,
        params: Dict[str, Any],
    ) -> ConnectorCallResult:
        """Execute one registered read-only operation."""


def normalize_http_base_url(value: str) -> str:
    parsed = urlsplit(str(value or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ConnectorError("base_url must be an http(s) URL without embedded credentials")
    if parsed.query or parsed.fragment:
        raise ConnectorError("base_url cannot include query parameters or fragments")
    path = parsed.path.rstrip("/")
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _same_origin_url(profile: SystemProfile, path: str) -> str:
    base = profile.base_url
    candidate = str(path or "").strip() or "/"
    candidate_path = urlsplit(candidate).path
    if ".." in Path(candidate_path).parts:
        raise ConnectorError("operation path cannot contain traversal segments")
    if candidate.startswith(("http://", "https://")):
        url = candidate
    else:
        url = urljoin(f"{base}/", candidate.lstrip("/"))
    parts = urlsplit(url)
    if url_origin(url) not in allowed_origins(profile):
        raise ConnectorError("operation URL must stay on the registered system or trusted API origin")
    return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): "***" if str(key).lower() in _SECRET_KEYS else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _dig(value: Any, path: str) -> Any:
    current = value
    for part in [item for item in str(path or "").split(".") if item]:
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return None
    return current


def _total_count(value: Any, depth: int = 0) -> int | None:
    if depth > 6:
        return None
    if isinstance(value, dict):
        for key, item in value.items():
            normalized = str(key).lower().replace("_", "")
            if normalized in {"total", "totalcount", "recordtotal", "rowtotal"}:
                try:
                    return max(0, int(item))
                except (TypeError, ValueError):
                    pass
        for item in value.values():
            found = _total_count(item, depth + 1)
            if found is not None:
                return found
    return None


class RestJsonConnector(BusinessConnector):
    connector_type = "rest_json"

    def validate_profile(self, profile: SystemProfile) -> None:
        if normalize_http_base_url(profile.base_url) != profile.base_url:
            raise ConnectorError("base_url must be normalized")
        api_origins = profile.connector_config.get("api_origins") or []
        if not isinstance(api_origins, list) or len(api_origins) > 5:
            raise ConnectorError("api_origins must be a list with at most 5 exact origins")
        for value in api_origins:
            parsed = urlsplit(str(value or ""))
            if (
                url_origin(str(value or "")) != str(value or "").rstrip("/")
                or parsed.username
                or parsed.password
                or parsed.query
                or parsed.fragment
            ):
                raise ConnectorError("api_origins entries must be exact http(s) origins")
        header = str(profile.connector_config.get("api_key_header") or "X-API-Key")
        if profile.credential.auth_type == "api_key" and not re.fullmatch(r"[A-Za-z0-9-]{1,80}", header):
            raise ConnectorError("invalid API key header name")

    def validate_operation_path(self, profile: SystemProfile, path: str) -> None:
        _same_origin_url(profile, path)
        if not str(path or "").startswith(("/", "http://", "https://")):
            raise ConnectorError("operation path must be root-relative or an absolute same-origin URL")

    def _auth(self, profile: SystemProfile, credentials: Dict[str, str]):
        auth_type = profile.credential.auth_type
        headers: Dict[str, str] = {"Accept": "application/json"}
        auth = None
        if auth_type == "basic":
            auth = httpx.BasicAuth(credentials.get("username", ""), credentials.get("password", ""))
        elif auth_type == "bearer":
            headers["Authorization"] = f"Bearer {credentials.get('token', '')}"
        elif auth_type == "api_key":
            header = str(profile.connector_config.get("api_key_header") or "X-API-Key")
            headers[header] = credentials.get("api_key", "")
        return auth, headers

    @contextmanager
    def _client(
        self,
        profile: SystemProfile,
        credentials: Dict[str, str],
    ) -> Iterator[httpx.Client]:
        auth, headers = self._auth(profile, credentials)
        timeout = httpx.Timeout(float(profile.timeout_seconds), connect=10.0)
        try:
            with httpx.Client(
                auth=auth,
                headers=headers,
                timeout=timeout,
                verify=profile.verify_tls,
                follow_redirects=False,
            ) as client:
                if profile.credential.auth_type == "form":
                    self._login_form(client, profile, credentials)
                yield client
        except httpx.HTTPError as exc:
            raise ConnectorError(f"system request failed: {type(exc).__name__}") from exc

    def _login_form(
        self,
        client: httpx.Client,
        profile: SystemProfile,
        credentials: Dict[str, str],
    ) -> None:
        config = profile.connector_config
        login_path = str(config.get("login_path") or "").strip()
        if not login_path:
            raise ConnectorError("form login has not been discovered yet")
        username_field = str(config.get("username_field") or "username")
        password_field = str(config.get("password_field") or "password")
        raw_extra_fields = config.get("login_extra_fields")
        payload = {
            str(key)[:80]: value
            for key, value in (
                raw_extra_fields.items() if isinstance(raw_extra_fields, dict) else []
            )
            if (
                str(key) not in {username_field, password_field}
                and str(key).lower() not in _SECRET_KEYS
                and isinstance(value, (str, int, float, bool, type(None)))
            )
        }
        payload[username_field] = credentials.get("username", "")
        payload[password_field] = credentials.get("password", "")
        url = _same_origin_url(profile, login_path)
        if str(config.get("login_encoding") or "json") == "form":
            response = client.post(url, data=payload)
        else:
            response = client.post(url, json=payload)
        if response.status_code < 200 or response.status_code >= 400:
            raise ConnectorError(f"system login returned HTTP {response.status_code}")
        token_path = str(config.get("token_path") or "").strip()
        if not token_path:
            return
        try:
            loaded = response.json()
        except json.JSONDecodeError as exc:
            raise ConnectorError("system login response is not valid JSON") from exc
        token = _dig(loaded, token_path)
        if not isinstance(token, str) or not token:
            raise ConnectorError("system login response did not contain the discovered token")
        header = str(config.get("token_header") or "Authorization")
        prefix = str(config.get("token_prefix") or "Bearer").strip()
        client.headers[header] = f"{prefix} {token}".strip()

    def _request_json(
        self,
        profile: SystemProfile,
        credentials: Dict[str, str],
        path: str,
        params: Dict[str, Any] | None = None,
        *,
        method: str = "GET",
        body: Dict[str, Any] | None = None,
        request_encoding: str = "",
    ) -> tuple[int, Any]:
        url = _same_origin_url(profile, path)
        with self._client(profile, credentials) as client:
            request_kwargs: Dict[str, Any] = {"params": params or {}}
            if method == "POST" and request_encoding == "form":
                request_kwargs["data"] = body or {}
            elif method == "POST":
                request_kwargs["json"] = body or {}
            with client.stream(method, url, **request_kwargs) as response:
                chunks = []
                total = 0
                for chunk in response.iter_bytes():
                    total += len(chunk)
                    if total > _MAX_RESPONSE_BYTES:
                        raise ConnectorError("system response exceeds 2 MB limit")
                    chunks.append(chunk)
                body = b"".join(chunks)
                if response.status_code < 200 or response.status_code >= 300:
                    raise ConnectorError(f"system returned HTTP {response.status_code}")
                try:
                    return response.status_code, json.loads(body.decode(response.encoding or "utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ConnectorError("system response is not valid JSON") from exc

    def discover(
        self,
        profile: SystemProfile,
        credentials: Dict[str, str],
        *,
        source_hint: str = "",
        progress=None,
        cancelled=None,
    ) -> DiscoveryResult:
        candidates = []
        if source_hint.strip():
            candidates.append(source_hint.strip())
        candidates.extend([
            "/openapi.json", "/swagger.json", "/v3/api-docs",
            "/api/openapi.json", "/api/swagger.json", "/api-docs",
        ])
        document = None
        source = ""
        errors = []
        if progress is not None:
            progress(phase="probing_docs", progress=10, message="正在探测 OpenAPI 与 Swagger 文档")
        form_login_pending = (
            profile.credential.auth_type == "form"
            and not str(profile.connector_config.get("login_path") or "").strip()
        )
        if form_login_pending:
            errors.append("skipped until browser discovery learns the form login template")
        else:
            for candidate in dict.fromkeys(candidates):
                try:
                    _, loaded = self._request_json(profile, credentials, candidate)
                except ConnectorError as exc:
                    errors.append(f"{candidate}: {exc}")
                    continue
                if isinstance(loaded, dict) and isinstance(loaded.get("paths"), dict):
                    document = loaded
                    source = candidate
                    break

        openapi_operations = []
        used = set()
        if document is not None:
            for path, path_item in document["paths"].items():
                if not isinstance(path_item, dict):
                    continue
                for method in ("get", "post"):
                    spec = path_item.get(method)
                    if not isinstance(spec, dict):
                        continue
                    summary_text = str(spec.get("summary") or spec.get("description") or "")
                    if method == "post" and not re.search(
                        r"query|search|list|report|data|查询|搜索|列表|报表|数据",
                        summary_text,
                        re.IGNORECASE,
                    ):
                        continue
                    base_id = str(spec.get("operationId") or f"{method}-{path}").strip()
                    operation_id = re.sub(r"[^A-Za-z0-9_.-]+", "-", base_id).strip("-")[:96]
                    if not operation_id or operation_id in used:
                        operation_id = f"operation-{len(openapi_operations) + 1}"
                    used.add(operation_id)
                    raw_parameters = list(path_item.get("parameters") or []) + list(spec.get("parameters") or [])
                    parameters = []
                    for parameter in raw_parameters:
                        if not isinstance(parameter, dict) or parameter.get("in") not in {"path", "query"}:
                            continue
                        name = str(parameter.get("name") or "").strip()
                        if name:
                            schema = parameter.get("schema") if isinstance(parameter.get("schema"), dict) else {}
                            parameters.append(OperationParameter(
                                name=name[:80],
                                location=str(parameter.get("in")),
                                required=bool(parameter.get("required")),
                                description=str(parameter.get("description") or "")[:240],
                                value_format=str(schema.get("format") or schema.get("type") or "")[:64],
                                example=schema.get("example", schema.get("default")),
                            ))
                    request_encoding = ""
                    request_body = spec.get("requestBody") if isinstance(spec.get("requestBody"), dict) else {}
                    content = request_body.get("content") if isinstance(request_body, dict) else {}
                    for content_type, body_spec in (content.items() if isinstance(content, dict) else []):
                        if content_type not in {"application/json", "application/x-www-form-urlencoded"}:
                            continue
                        schema = body_spec.get("schema") if isinstance(body_spec, dict) else {}
                        properties = schema.get("properties") if isinstance(schema, dict) else {}
                        required = set(schema.get("required") or []) if isinstance(schema, dict) else set()
                        for name, property_schema in (properties.items() if isinstance(properties, dict) else []):
                            value = property_schema if isinstance(property_schema, dict) else {}
                            parameters.append(OperationParameter(
                                name=str(name)[:80],
                                location="body",
                                required=name in required,
                                description=str(value.get("description") or "")[:240],
                                value_format=str(value.get("format") or value.get("type") or "")[:64],
                                example=value.get("example", value.get("default")),
                            ))
                        request_encoding = "form" if "urlencoded" in content_type else "json"
                        break
                    response_schema = ""
                    responses = spec.get("responses") if isinstance(spec.get("responses"), dict) else {}
                    for response in responses.values():
                        response_content = response.get("content") if isinstance(response, dict) else {}
                        json_content = response_content.get("application/json") if isinstance(response_content, dict) else {}
                        schema = json_content.get("schema") if isinstance(json_content, dict) else {}
                        if isinstance(schema, dict):
                            response_schema = json.dumps(schema, ensure_ascii=False)[:4000]
                            break
                    summary = summary_text or operation_id
                    openapi_operations.append(OperationDefinition(
                        id=operation_id,
                        method=method.upper(),
                        path=str(path)[:500],
                        summary=summary[:240],
                        parameters=tuple(parameters[:40]),
                        source="openapi",
                        tags=semantic_tags(summary, str(path), response_schema),
                        confidence=0.98,
                        request_encoding=request_encoding,
                        evidence=(f"OpenAPI：{source}",),
                    ))
                    if len(openapi_operations) >= 100:
                        break
                if len(openapi_operations) >= 100:
                    break

        browser_result = None
        try:
            browser_result = discover_with_browser(
                profile,
                credentials,
                progress=progress,
                cancelled=cancelled,
            )
        except DiscoveryCancelled:
            raise
        except (RuntimeError, ValueError) as exc:
            errors.append(f"Playwright: {exc}")

        merged: Dict[tuple[str, str], OperationDefinition] = {
            (item.method, item.path): item for item in openapi_operations
        }
        if browser_result is not None:
            for item in browser_result.catalog.operations:
                key = (item.method, item.path)
                documented = merged.get(key)
                if documented is None:
                    merged[key] = item
                    continue
                parameters = {
                    (parameter.location, parameter.name): parameter
                    for parameter in documented.parameters
                }
                parameters.update({
                    (parameter.location, parameter.name): parameter
                    for parameter in item.parameters
                })
                merged[key] = replace(
                    item,
                    id=documented.id,
                    summary=documented.summary or item.summary,
                    parameters=tuple(parameters.values())[:40],
                    source="openapi+playwright",
                    confidence=1.0,
                    evidence=tuple(dict.fromkeys(documented.evidence + item.evidence)),
                )
        operations = list(merged.values())[:100]
        if not operations:
            details = "; ".join(errors[:4])
            raise ConnectorError(f"automatic discovery found no readable operations: {details}")
        connector_config = (
            browser_result.connector_config if browser_result is not None
            else dict(profile.connector_config)
        )
        report = dict(browser_result.report) if browser_result is not None else {}
        report["openapi_operations"] = len(openapi_operations)
        source_label = (
            "openapi+playwright" if openapi_operations and browser_result is not None
            else "playwright-network" if browser_result is not None
            else f"openapi:{source}"
        )
        return DiscoveryResult(
            source=source_label,
            catalog=OperationCatalog(operations=operations, source=source_label),
            connector_config=connector_config,
            report=report,
        )

    def call(
        self,
        profile: SystemProfile,
        credentials: Dict[str, str],
        operation: OperationDefinition,
        params: Dict[str, Any],
    ) -> ConnectorCallResult:
        if operation.method not in {"GET", "POST"}:
            raise ConnectorError("only verified read-only GET/POST operations are supported")
        path = operation.path
        remaining = dict(params)
        for name in re.findall(r"\{([^{}]+)\}", path):
            if name not in remaining:
                raise ConnectorError(f"missing path parameter: {name}")
            path = path.replace(f"{{{name}}}", quote(str(remaining.pop(name)), safe=""))
        query_params = {
            parameter.name: remaining.pop(parameter.name)
            for parameter in operation.parameters
            if parameter.location == "query" and parameter.name in remaining
        }
        body_params = {
            parameter.name: remaining.pop(parameter.name)
            for parameter in operation.parameters
            if parameter.location == "body" and parameter.name in remaining
        }
        query_params.update(remaining)
        _, loaded = self._request_json(
            profile,
            credentials,
            path,
            query_params,
            method=operation.method,
            body=body_params,
            request_encoding=operation.request_encoding,
        )
        inferred_rows_path = operation.rows_path
        inferred_shape = operation.response_shape
        selected = _dig(loaded, inferred_rows_path) if inferred_rows_path else loaded
        if selected is None or not inferred_rows_path:
            shape, discovered_path, discovered_value, _fields = infer_response_shape(loaded)
            if discovered_value is not None:
                selected = discovered_value
                inferred_rows_path = discovered_path
                inferred_shape = shape
        page_parameter = next((
            parameter.name for parameter in operation.parameters
            if parameter.location in {"query", "body"}
            and parameter.name.lower().replace("_", "") in {"page", "pageno", "currentpage"}
        ), "")
        total = _total_count(loaded)
        if isinstance(selected, list) and page_parameter and total and len(selected) < min(total, _MAX_RESULT_ROWS):
            combined = list(selected)
            page = max(1, int(params.get(page_parameter) or 1))
            while len(combined) < min(total, _MAX_RESULT_ROWS):
                page += 1
                next_params = dict(params)
                next_params[page_parameter] = page
                next_query = {
                    parameter.name: next_params.pop(parameter.name)
                    for parameter in operation.parameters
                    if parameter.location == "query" and parameter.name in next_params
                }
                next_body = {
                    parameter.name: next_params.pop(parameter.name)
                    for parameter in operation.parameters
                    if parameter.location == "body" and parameter.name in next_params
                }
                next_query.update(next_params)
                _, next_loaded = self._request_json(
                    profile,
                    credentials,
                    path,
                    next_query,
                    method=operation.method,
                    body=next_body,
                    request_encoding=operation.request_encoding,
                )
                next_rows = _dig(next_loaded, inferred_rows_path) if inferred_rows_path else next_loaded
                if not isinstance(next_rows, list) or not next_rows:
                    break
                before = len(combined)
                combined.extend(next_rows[:_MAX_RESULT_ROWS - len(combined)])
                if len(combined) == before:
                    break
            selected = combined
        selected = _redact(selected)
        truncated = bool(total and total > _MAX_RESULT_ROWS)
        if isinstance(selected, list) and len(selected) > _MAX_RESULT_ROWS:
            selected = selected[:_MAX_RESULT_ROWS]
            truncated = True
        fields = (
            response_fields(selected)
            if isinstance(selected, list)
            else tuple(str(key)[:128] for key in list(selected)[:100])
            if isinstance(selected, dict)
            else ()
        )
        return ConnectorCallResult(
            data=selected,
            count=len(selected) if isinstance(selected, list) else None,
            truncated=truncated,
            rows_path=inferred_rows_path,
            response_shape=inferred_shape,
            fields=fields,
        )


_CONNECTORS: Dict[str, BusinessConnector] = {
    RestJsonConnector.connector_type: RestJsonConnector(),
}


def get_connector(connector_type: str) -> BusinessConnector:
    connector = _CONNECTORS.get(str(connector_type or "").strip())
    if connector is None:
        raise ConnectorError(f"unsupported connector_type={connector_type}")
    return connector


def list_connector_types() -> list[str]:
    return sorted(_CONNECTORS)
