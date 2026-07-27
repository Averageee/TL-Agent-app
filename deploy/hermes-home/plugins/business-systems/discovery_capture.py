"""Network and frontend-asset evidence collection for browser discovery."""

from __future__ import annotations

import json
import re
from typing import Any, Dict
from urllib.parse import urlsplit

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
MAX_SCRIPT_BYTES = 1_000_000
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


def script_candidates(context: Any, script_urls: set[str], origin: str) -> set[str]:
    candidates: set[str] = set()
    pattern = re.compile(r"[\"'](/(?:api|v\d+|graphql|lab-api)/[^\"'\\\s]{1,240})[\"']")
    for url in list(script_urls)[:20]:
        if not same_origin(origin, url):
            continue
        try:
            response = context.request.get(url, timeout=5000)
            if not response.ok:
                continue
            body = response.body()
            if len(body) > MAX_SCRIPT_BYTES:
                continue
            text = body.decode("utf-8", errors="ignore")
            candidates.update(match.group(1) for match in pattern.finditer(text))
        except Exception:
            continue
    return candidates
