"""Network and frontend-asset evidence collection for browser discovery."""

from __future__ import annotations

import json
import re
from typing import Any, Dict
from urllib.parse import urljoin, urlsplit

from .discovery_common import (
    SECRET_NAME,
    origin_allowed,
    redact,
    request_body,
    safe_scalar,
    same_origin,
    url_origin,
)
from .models import SystemProfile


MAX_CAPTURES = 300
MAX_RESPONSE_BYTES = 2_000_000
MAX_SCRIPT_BYTES = 20_000_000
MAX_SCRIPT_TOTAL_BYTES = 40_000_000
MAX_SCRIPT_FILES = 40
_NETWORK_RESOURCE_TYPES = {"document", "xhr", "fetch"}
_LOGIN_USERNAME_FIELD = re.compile(
    r"user(?:name)?|account|login(?:name)?|employee|phone|mobile|用户|账号",
    re.IGNORECASE,
)
_LOGIN_PASSWORD_FIELD = re.compile(r"password|passwd|pwd|密码", re.IGNORECASE)
_LOGIN_EPHEMERAL_FIELD = re.compile(r"captcha|verification|verify|otp|验证码", re.IGNORECASE)


class NetworkRecorder:
    """Collect secret-free request structure and bounded JSON response evidence."""

    def __init__(self, profile: SystemProfile, current: Dict[str, str]) -> None:
        self.profile = profile
        self.current = current
        self.captures: list[Dict[str, Any]] = []
        self.quarantined_captures: list[Dict[str, Any]] = []
        self.login_requests: list[Dict[str, Any]] = []
        self.trusted_api_origins: set[str] = set()
        self.cross_origin_api_origins: set[str] = set()
        self.page_error_count = 0
        self.mislabeled_json_responses = 0
        self.rejected_content_types = 0
        self.login_username_field = ""
        self.login_password_field = ""
        self._requests: Dict[tuple[str, str], list[Dict[str, Any]]] = {}

    def attach(self, page: Any) -> None:
        page.on("pageerror", self._count_page_error)
        page.on("request", self._capture_request)
        page.on("response", self._capture_response)

    def _count_page_error(self, _error: Any) -> None:
        self.page_error_count += 1

    def set_login_fields(self, username_field: str, password_field: str) -> None:
        self.login_username_field = str(username_field or "")[:80]
        self.login_password_field = str(password_field or "")[:80]

    def _capture_request(self, request: Any) -> None:
        method = str(request.method or "GET").upper()
        resource_type = str(request.resource_type or "")
        encoding, body = request_body(request)
        is_login = (
            self.current.get("label") == "login"
            and method == "POST"
            and resource_type in _NETWORK_RESOURCE_TYPES
            and any(
                str(key) == self.login_password_field
                or _LOGIN_PASSWORD_FIELD.search(str(key))
                for key in body
            )
        )
        label = "login" if is_login else ("" if self.current.get("label") == "login" else self.current.get("label", ""))
        stored_body = body
        if is_login:
            stored_body = {
                key: (
                    "***"
                    if (
                        SECRET_NAME.search(str(key))
                        or str(key) in {self.login_username_field, self.login_password_field}
                        or _LOGIN_USERNAME_FIELD.search(str(key))
                        or _LOGIN_PASSWORD_FIELD.search(str(key))
                        or _LOGIN_EPHEMERAL_FIELD.search(str(key))
                    )
                    else safe_scalar(value)
                )
                for key, value in body.items()
            }
        record = {
            "method": method,
            "url": str(request.url),
            "body": stored_body,
            "request_encoding": encoding,
            "request_header_names": sorted(str(key).lower() for key in request.headers),
            "resource_type": resource_type,
            "label": str(label)[:120],
            "page_title": str(self.current.get("page_title") or "")[:200],
            "status": 0,
            "content_type": "",
            "response_body": None,
        }
        self._requests.setdefault((method, str(request.url)), []).append(record)
        if is_login:
            self.login_requests.append(record)
        if resource_type in {"xhr", "fetch"} and not same_origin(self.profile.base_url, request.url):
            parsed = urlsplit(str(request.url))
            if parsed.scheme in {"http", "https"} and parsed.netloc:
                self.cross_origin_api_origins.add(f"{parsed.scheme}://{parsed.netloc}")

    @staticmethod
    def _content_length(headers: Dict[str, str]) -> int:
        try:
            return max(0, int(headers.get("content-length") or 0))
        except (TypeError, ValueError):
            return 0

    def _json_body(self, response: Any, content_type: str, resource_type: str) -> Any:
        headers = {str(key).lower(): str(value) for key, value in response.headers.items()}
        if self._content_length(headers) > MAX_RESPONSE_BYTES:
            return None
        if "json" in content_type:
            try:
                return response.json()
            except Exception:
                return None
        if resource_type not in {"xhr", "fetch"}:
            return None
        try:
            raw = response.body()
        except Exception:
            return None
        if len(raw) > MAX_RESPONSE_BYTES:
            return None
        stripped = raw.lstrip()
        if not stripped.startswith((b"{", b"[")):
            self.rejected_content_types += 1
            return None
        try:
            loaded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.rejected_content_types += 1
            return None
        self.mislabeled_json_responses += 1
        return loaded

    def _capture_response(self, response: Any) -> None:
        request = response.request
        request_key = (str(request.method or "GET").upper(), str(request.url))
        pending = self._requests.get(request_key) or []
        record = pending.pop(0) if pending else None
        if not pending:
            self._requests.pop(request_key, None)
        if record is None:
            encoding, body = request_body(request)
            record = {
                "method": str(request.method or "GET").upper(),
                "url": str(request.url),
                "body": body,
                "request_encoding": encoding,
                "request_header_names": sorted(str(key).lower() for key in request.headers),
                "resource_type": str(request.resource_type or ""),
                "label": str(self.current.get("label") or "")[:120],
                "page_title": str(self.current.get("page_title") or "")[:200],
            }
        content_type = str(response.headers.get("content-type") or "").lower()
        response_body = self._json_body(response, content_type, str(record.get("resource_type") or ""))
        record.update({
            "status": int(response.status or 0),
            "content_type": content_type[:160],
            "response_body": redact(response_body) if response_body is not None else None,
        })
        is_login = record.get("label") == "login"
        if response_body is None and not is_login:
            return
        record_origin = url_origin(str(record.get("url") or ""))
        if origin_allowed(self.profile, str(record.get("url") or "")) or record_origin in self.trusted_api_origins:
            if len(self.captures) < MAX_CAPTURES:
                self.captures.append(record)
        elif len(self.quarantined_captures) < MAX_CAPTURES:
            self.quarantined_captures.append(record)

    def trust_login_api_origins(self) -> set[str]:
        """Trust only exact API origins that received the successful login request."""
        base_origin = url_origin(self.profile.base_url)
        for item in self.login_requests:
            status = int(item.get("status") or 0)
            if not 200 <= status < 400:
                continue
            origin = url_origin(str(item.get("url") or ""))
            if origin and origin != base_origin:
                self.trusted_api_origins.add(origin)
        if not self.trusted_api_origins:
            return set()
        retained: list[Dict[str, Any]] = []
        for item in self.quarantined_captures:
            if url_origin(str(item.get("url") or "")) in self.trusted_api_origins:
                if len(self.captures) < MAX_CAPTURES:
                    self.captures.append(item)
            else:
                retained.append(item)
        self.quarantined_captures = retained
        return set(self.trusted_api_origins)


_SCRIPT_API_PATTERN = re.compile(
    r"[\"']((?:https?://[^\"'\\\s]+)?/"
    r"(?:[A-Za-z0-9._~!$&()*+,;=:@%-]+/){0,8}"
    r"(?:api|admin-api|v\d+|graphql|lab-api)"
    r"(?:/[^\"'\\\s]{1,240})?)[\"']",
    re.IGNORECASE,
)
_SOURCE_MAP_PATTERN = re.compile(r"sourceMappingURL=([^\s*]+)")


def _asset_body(context: Any, url: str, remaining: int) -> bytes | None:
    if remaining <= 0:
        return None
    response = context.request.get(url, timeout=8000)
    if not response.ok:
        return None
    headers = {str(key).lower(): str(value) for key, value in response.headers.items()}
    try:
        content_length = int(headers.get("content-length") or 0)
    except (TypeError, ValueError):
        content_length = 0
    limit = min(MAX_SCRIPT_BYTES, remaining)
    if content_length > limit:
        return None
    body = response.body()
    return body if len(body) <= limit else None


def _paths_from_script(text: str, origin: str) -> set[str]:
    candidates: set[str] = set()
    for match in _SCRIPT_API_PATTERN.finditer(text):
        value = match.group(1)
        if value.startswith(("http://", "https://")):
            if not same_origin(origin, value):
                continue
            parsed = urlsplit(value)
            value = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        candidates.add(value[:500])
    return candidates


def script_candidates(context: Any, script_urls: set[str], origin: str) -> set[str]:
    """Collect same-origin API path hints under per-file and total byte budgets."""
    candidates: set[str] = set()
    consumed = 0
    for url in sorted(script_urls)[:MAX_SCRIPT_FILES]:
        if not same_origin(origin, url) or consumed >= MAX_SCRIPT_TOTAL_BYTES:
            continue
        try:
            body = _asset_body(context, url, MAX_SCRIPT_TOTAL_BYTES - consumed)
            if body is None:
                continue
            consumed += len(body)
            text = body.decode("utf-8", errors="ignore")
            source_map = _SOURCE_MAP_PATTERN.search(text[-4096:])
            map_texts: list[str] = []
            if source_map and not source_map.group(1).startswith("data:"):
                map_url = urljoin(url, source_map.group(1).strip())
                if same_origin(origin, map_url) and consumed < MAX_SCRIPT_TOTAL_BYTES:
                    map_body = _asset_body(context, map_url, MAX_SCRIPT_TOTAL_BYTES - consumed)
                    if map_body is not None:
                        consumed += len(map_body)
                        loaded = json.loads(map_body.decode("utf-8", errors="ignore"))
                        if isinstance(loaded, dict):
                            map_texts = [
                                item for item in (loaded.get("sourcesContent") or [])
                                if isinstance(item, str)
                            ][:100]
            evidence = map_texts or [text]
            for source in evidence:
                candidates.update(_paths_from_script(source, origin))
        except Exception:
            continue
    return set(list(sorted(candidates))[:300])
