"""Connector contract and the first read-only REST JSON implementation."""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import httpx

from .discovery import discover_with_browser, find_row_list, response_fields, semantic_tags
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
    base_parts = urlsplit(base)
    parts = urlsplit(url)
    if parts.scheme != base_parts.scheme or parts.netloc != base_parts.netloc:
        raise ConnectorError("operation URL must stay on the registered system origin")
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
        payload = {
            username_field: credentials.get("username", ""),
            password_field: credentials.get("password", ""),
        }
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
    ) -> tuple[int, Any]:
        url = _same_origin_url(profile, path)
        with self._client(profile, credentials) as client:
            with client.stream("GET", url, params=params or {}) as response:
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
        if document is None:
            try:
                return discover_with_browser(profile, credentials)
            except (RuntimeError, ValueError) as exc:
                details = "; ".join(errors[:3])
                raise ConnectorError(
                    f"controlled discovery found no readable operations; OpenAPI: {details}; browser: {exc}"
                ) from exc

        operations = []
        used = set()
        for path, path_item in document["paths"].items():
            if not isinstance(path_item, dict) or not isinstance(path_item.get("get"), dict):
                continue
            spec = path_item["get"]
            base_id = str(spec.get("operationId") or f"get-{path}").strip()
            operation_id = re.sub(r"[^A-Za-z0-9_.-]+", "-", base_id).strip("-")[:96]
            if not operation_id or operation_id in used:
                operation_id = f"operation-{len(operations) + 1}"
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
                    ))
            response_schema = ""
            responses = spec.get("responses") if isinstance(spec.get("responses"), dict) else {}
            for response in responses.values():
                content = response.get("content") if isinstance(response, dict) else {}
                json_content = content.get("application/json") if isinstance(content, dict) else {}
                schema = json_content.get("schema") if isinstance(json_content, dict) else {}
                if isinstance(schema, dict):
                    response_schema = json.dumps(schema, ensure_ascii=False)[:4000]
                    break
            summary = str(spec.get("summary") or spec.get("description") or operation_id)[:240]
            operations.append(OperationDefinition(
                id=operation_id,
                method="GET",
                path=str(path)[:500],
                summary=summary,
                parameters=tuple(parameters[:40]),
                source="openapi",
                tags=semantic_tags(summary, str(path), response_schema),
                confidence=1.0,
            ))
            if len(operations) >= 100:
                break
        return DiscoveryResult(
            source=source,
            catalog=OperationCatalog(operations=operations, source=f"openapi:{source}"),
        )

    def call(
        self,
        profile: SystemProfile,
        credentials: Dict[str, str],
        operation: OperationDefinition,
        params: Dict[str, Any],
    ) -> ConnectorCallResult:
        if operation.method != "GET":
            raise ConnectorError("only read-only GET operations are supported")
        path = operation.path
        remaining = dict(params)
        for name in re.findall(r"\{([^{}]+)\}", path):
            if name not in remaining:
                raise ConnectorError(f"missing path parameter: {name}")
            path = path.replace(f"{{{name}}}", quote(str(remaining.pop(name)), safe=""))
        _, loaded = self._request_json(profile, credentials, path, remaining)
        inferred_rows_path = operation.rows_path
        selected = _dig(loaded, inferred_rows_path) if inferred_rows_path else loaded
        if not inferred_rows_path:
            inferred_rows_path, inferred_rows = find_row_list(loaded)
            if inferred_rows is not None:
                selected = inferred_rows
        page_parameter = next((
            parameter.name for parameter in operation.parameters
            if parameter.location == "query"
            and parameter.name.lower().replace("_", "") in {"page", "pageno", "currentpage"}
        ), "")
        total = _total_count(loaded)
        if isinstance(selected, list) and page_parameter and total and len(selected) < min(total, _MAX_RESULT_ROWS):
            combined = list(selected)
            page = max(1, int(remaining.get(page_parameter) or 1))
            while len(combined) < min(total, _MAX_RESULT_ROWS):
                page += 1
                next_params = dict(remaining)
                next_params[page_parameter] = page
                _, next_loaded = self._request_json(profile, credentials, path, next_params)
                next_rows = _dig(next_loaded, inferred_rows_path) if inferred_rows_path else None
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
        return ConnectorCallResult(
            data=selected,
            count=len(selected) if isinstance(selected, list) else None,
            truncated=truncated,
            rows_path=inferred_rows_path,
            fields=response_fields(selected if isinstance(selected, list) else []),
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
