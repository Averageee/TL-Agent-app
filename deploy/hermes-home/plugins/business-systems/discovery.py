"""Controlled browser evidence collection for undocumented business systems."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from typing import Any, Dict, Iterable
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from .models import (
    DiscoveryResult,
    OperationCatalog,
    OperationDefinition,
    OperationParameter,
    SystemProfile,
)


_SAFE_TEXT = re.compile(
    r"(query|search|list|monitor|history|trend|report|data|dashboard|"
    r"查询|搜索|列表|监测|监控|历史|趋势|报表|数据|看板|水位|液位)",
    re.IGNORECASE,
)
_UNSAFE_TEXT = re.compile(
    r"(add|create|edit|delete|remove|save|submit|control|dispatch|reset|"
    r"新增|创建|编辑|删除|移除|保存|提交|控制|下发|复位|重置|退出)",
    re.IGNORECASE,
)
_TOKEN_NAMES = ("access_token", "accessToken", "token", "id_token", "jwt")
_BROWSER_DISCOVERY_LOCK = threading.Lock()


def find_row_list(value: Any, prefix: str = "") -> tuple[str, list[Any] | None]:
    """Return the strongest nested list candidate without retaining sample values."""
    candidates: list[tuple[int, int, str, list[Any]]] = []

    def walk(current: Any, path: str, depth: int) -> None:
        if depth > 8:
            return
        if isinstance(current, list):
            dict_rows = sum(isinstance(item, dict) for item in current[:20])
            score = dict_rows * 100 + min(len(current), 50) - depth
            candidates.append((score, len(current), path, current))
            for index, item in enumerate(current[:1]):
                walk(item, f"{path}.{index}".strip("."), depth + 1)
        elif isinstance(current, dict):
            for key, item in list(current.items())[:100]:
                child = f"{path}.{key}".strip(".")
                walk(item, child, depth + 1)

    walk(value, prefix, 0)
    if not candidates:
        return "", None
    _score, _size, path, rows = max(candidates, key=lambda item: (item[0], item[1]))
    return path, rows


def response_fields(rows: Iterable[Any] | None) -> tuple[str, ...]:
    fields: list[str] = []
    for row in list(rows or [])[:10]:
        if not isinstance(row, dict):
            continue
        for key in row:
            name = str(key).strip()
            if name and name not in fields:
                fields.append(name[:128])
    return tuple(fields[:100])


def semantic_tags(*values: str) -> tuple[str, ...]:
    text = " ".join(str(value or "") for value in values).lower()
    groups = {
        "water_level": ("waterlevel", "water_level", "level", "水位", "液位", "池位"),
        "flow": ("flow", "流量", "水量"),
        "pressure": ("pressure", "压力"),
        "quality": ("quality", "cod", "氨氮", "总磷", "水质"),
        "time_series": ("time", "date", "history", "trend", "时间", "日期", "历史", "趋势"),
        "inventory": ("inventory", "stock", "库存", "仓储"),
        "asset": ("asset", "device", "equipment", "资产", "设备"),
        "customer": ("customer", "crm", "客户"),
    }
    return tuple(name for name, words in groups.items() if any(word in text for word in words))


def _eval(browser_console, task_id: str, expression: str) -> Any:
    result = json.loads(browser_console(expression=expression, task_id=task_id))
    if not result.get("success"):
        raise RuntimeError(str(result.get("error") or "browser evaluation failed"))
    return result.get("result")


_INSTALL_CAPTURE = r"""
(() => {
  if (window.__tlDiscoveryInstalled) return true;
  window.__tlDiscoveryInstalled = true;
  window.__tlDiscovery = { requests: [], currentLabel: "" };
  const secretName = /password|passwd|token|authorization|cookie|secret|api[-_]?key/i;
  const redact = (value, depth = 0) => {
    if (depth > 6) return null;
    if (Array.isArray(value)) return value.slice(0, 30).map((item) => redact(item, depth + 1));
    if (value && typeof value === "object") {
      const out = {};
      Object.entries(value).slice(0, 100).forEach(([key, item]) => {
        out[key] = secretName.test(key) ? "***" : redact(item, depth + 1);
      });
      return out;
    }
    return value;
  };
  const parseBody = (body) => {
    if (!body) return { keys: [], encoding: "" };
    if (body instanceof URLSearchParams) return { keys: [...body.keys()], encoding: "form" };
    if (body instanceof FormData) return { keys: [...body.keys()], encoding: "form" };
    if (typeof body !== "string") return { keys: [], encoding: "" };
    try {
      const parsed = JSON.parse(body);
      return { keys: parsed && typeof parsed === "object" ? Object.keys(parsed) : [], encoding: "json" };
    } catch (_) {
      try { return { keys: [...new URLSearchParams(body).keys()], encoding: "form" }; }
      catch (_) { return { keys: [], encoding: "" }; }
    }
  };
  const record = async (method, url, body, headerNames, response) => {
    let responseBody = null;
    let responseType = "";
    try {
      responseType = response.headers.get("content-type") || "";
      if (responseType.includes("json")) responseBody = redact(await response.clone().json());
    } catch (_) {}
    const parsedBody = parseBody(body);
    window.__tlDiscovery.requests.push({
      method: String(method || "GET").toUpperCase(),
      url: new URL(url, location.href).href,
      requestBodyKeys: parsedBody.keys,
      requestEncoding: parsedBody.encoding,
      requestHeaderNames: [...new Set(headerNames || [])],
      status: response.status,
      responseType,
      responseBody,
      label: window.__tlDiscovery.currentLabel || ""
    });
  };
  const originalFetch = window.fetch.bind(window);
  window.fetch = async (input, init = {}) => {
    const request = input instanceof Request ? input : null;
    const method = init.method || (request && request.method) || "GET";
    const url = request ? request.url : String(input);
    const headers = new Headers(init.headers || (request && request.headers) || {});
    const response = await originalFetch(input, init);
    void record(method, url, init.body, [...headers.keys()], response);
    return response;
  };
  const originalOpen = XMLHttpRequest.prototype.open;
  const originalSend = XMLHttpRequest.prototype.send;
  const originalSetHeader = XMLHttpRequest.prototype.setRequestHeader;
  XMLHttpRequest.prototype.open = function(method, url, ...rest) {
    this.__tlMethod = method; this.__tlUrl = url; this.__tlHeaders = [];
    return originalOpen.call(this, method, url, ...rest);
  };
  XMLHttpRequest.prototype.setRequestHeader = function(name, value) {
    this.__tlHeaders = this.__tlHeaders || []; this.__tlHeaders.push(name);
    return originalSetHeader.call(this, name, value);
  };
  XMLHttpRequest.prototype.send = function(body) {
    this.addEventListener("loadend", () => {
      let parsed = null;
      const responseType = this.getResponseHeader("content-type") || "";
      if (responseType.includes("json")) {
        try { parsed = redact(JSON.parse(this.responseText)); } catch (_) {}
      }
      const parsedBody = parseBody(body);
      window.__tlDiscovery.requests.push({
        method: String(this.__tlMethod || "GET").toUpperCase(),
        url: new URL(this.__tlUrl || "", location.href).href,
        requestBodyKeys: parsedBody.keys,
        requestEncoding: parsedBody.encoding,
        requestHeaderNames: [...new Set(this.__tlHeaders || [])],
        status: this.status,
        responseType,
        responseBody: parsed,
        label: window.__tlDiscovery.currentLabel || ""
      });
    });
    return originalSend.call(this, body);
  };
  return true;
})()
"""


def _login_expression(username: str, password: str) -> str:
    return f"""
(async () => {{
  const nativeSetter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
  const setValue = (input, value) => {{ nativeSetter.call(input, value); input.dispatchEvent(new Event("input", {{bubbles:true}})); input.dispatchEvent(new Event("change", {{bubbles:true}})); }};
  const inputs = [...document.querySelectorAll("input")];
  const passwordInput = inputs.find((item) => item.type === "password");
  const usernameInput = inputs.find((item) => item !== passwordInput && ["text","email","tel"].includes(item.type || "text"));
  if (!passwordInput || !usernameInput) return {{loginForm:false}};
  setValue(usernameInput, {json.dumps(username)});
  setValue(passwordInput, {json.dumps(password)});
  window.__tlDiscovery.currentLabel = "login";
  const buttons = [...document.querySelectorAll("button,input[type=submit]")];
  const login = buttons.find((item) => /login|sign in|continue|登录|登入|进入|继续/i.test((item.innerText || item.value || "").trim()));
  if (login) login.click();
  else if (passwordInput.form) passwordInput.form.requestSubmit();
  else passwordInput.dispatchEvent(new KeyboardEvent("keydown", {{key:"Enter",code:"Enter",bubbles:true}}));
  await new Promise((resolve) => setTimeout(resolve, 1200));
  return {{loginForm:true, usernameField:usernameInput.name || "username", passwordField:passwordInput.name || "password", url:location.href}};
}})()
"""


def _click_expression(label: str) -> str:
    return f"""
(async () => {{
  const label = {json.dumps(label)};
  const item = [...document.querySelectorAll("a,button")].find((node) => {{
    if (node.closest("nav,header,aside,[role='navigation']")) return false;
    if ((node.innerText || "").trim() !== label) return false;
    return node.tagName !== "A" || new URL(node.href, location.href).origin === location.origin;
  }});
  if (!item) return false;
  window.__tlDiscovery.currentLabel = label;
  item.click();
  await new Promise((resolve) => setTimeout(resolve, 900));
  return true;
}})()
"""


def _operation_path(profile: SystemProfile, absolute_url: str) -> str:
    base = urlsplit(profile.base_url)
    parsed = urlsplit(absolute_url)
    clean = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    base_prefix = base.path.rstrip("/")
    if parsed.scheme == base.scheme and parsed.netloc == base.netloc and base_prefix:
        if parsed.path == base_prefix:
            return "/"
        if parsed.path.startswith(f"{base_prefix}/"):
            return parsed.path[len(base_prefix):]
    return clean


def _operation_id(path: str, index: int) -> str:
    name = re.sub(r"[^A-Za-z0-9_.-]+", "-", urlsplit(path).path.strip("/"))
    return (f"auto-{name}" if name else f"auto-operation-{index}")[:96]


def discover_with_browser(
    profile: SystemProfile,
    credentials: Dict[str, str],
) -> DiscoveryResult:
    """Learn read-only JSON requests from real, same-origin page behavior."""
    try:
        from tools.browser_tool import browser_console, browser_navigate, cleanup_browser
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise RuntimeError("browser discovery is unavailable") from exc

    task_hash = hashlib.sha256(profile.credential.provider.encode("utf-8")).hexdigest()[:12]
    task_id = f"business-discovery-{task_hash}"
    _BROWSER_DISCOVERY_LOCK.acquire()
    try:
        opened = json.loads(browser_navigate(profile.base_url, task_id=task_id))
        if not opened.get("success"):
            raise RuntimeError(str(opened.get("error") or "could not open system page"))
        _eval(browser_console, task_id, _INSTALL_CAPTURE)
        current_url = str(_eval(browser_console, task_id, "location.href") or "")
        current_origin = urlsplit(current_url)
        registered_origin = urlsplit(profile.base_url)
        if (
            current_origin.scheme != registered_origin.scheme
            or current_origin.netloc != registered_origin.netloc
        ):
            raise RuntimeError("system redirected to a cross-origin login page")

        login_info: Dict[str, Any] = {}
        if profile.credential.auth_type == "form":
            login_info = _eval(
                browser_console,
                task_id,
                _login_expression(credentials.get("username", ""), credentials.get("password", "")),
            ) or {}
            if not login_info.get("loginForm"):
                raise RuntimeError("username/password login form was not detected")

        clicked = 0
        seen_labels: set[str] = set()
        while clicked < 12:
            labels = _eval(
                browser_console,
                task_id,
                "[...document.querySelectorAll('a,button')]"
                ".filter(n => !n.closest(\"nav,header,aside,[role='navigation']\"))"
                ".map(n => (n.innerText || '').trim()).filter(Boolean).slice(0,80)",
            ) or []
            next_label = next((
                label for label in list(dict.fromkeys(str(item)[:120] for item in labels))
                if label not in seen_labels
                and _SAFE_TEXT.search(label)
                and not _UNSAFE_TEXT.search(label)
            ), "")
            if not next_label:
                break
            seen_labels.add(next_label)
            if _eval(browser_console, task_id, _click_expression(next_label)):
                clicked += 1

        captures = _eval(
            browser_console,
            task_id,
            "window.__tlDiscovery ? window.__tlDiscovery.requests.slice(-100) : []",
        ) or []
    finally:
        try:
            cleanup_browser(task_id)
        except Exception:
            pass
        finally:
            _BROWSER_DISCOVERY_LOCK.release()

    base = urlsplit(profile.base_url)
    login_capture = None
    operations: list[OperationDefinition] = []
    seen_paths: set[str] = set()
    for capture in captures:
        if not isinstance(capture, dict):
            continue
        parsed = urlsplit(str(capture.get("url") or ""))
        if parsed.scheme != base.scheme or parsed.netloc != base.netloc:
            continue
        method = str(capture.get("method") or "GET").upper()
        body = capture.get("responseBody")
        body_keys = [str(item) for item in capture.get("requestBodyKeys") or []]
        if method == "POST" and any("pass" in item.lower() for item in body_keys):
            login_capture = capture
            continue
        if method != "GET" or not (200 <= int(capture.get("status") or 0) < 300):
            continue
        rows_path, rows = find_row_list(body)
        fields = response_fields(rows)
        if not rows_path or not fields:
            continue
        path = _operation_path(profile, str(capture["url"]))
        if path in seen_paths:
            continue
        seen_paths.add(path)
        query_names = [name for name, _value in parse_qsl(parsed.query, keep_blank_values=True)]
        label = str(capture.get("label") or "").strip()
        operations.append(OperationDefinition(
            id=_operation_id(path, len(operations) + 1),
            method="GET",
            path=path,
            summary=label or parsed.path.rsplit("/", 1)[-1] or "discovered query",
            parameters=tuple(OperationParameter(name=name) for name in dict.fromkeys(query_names)),
            rows_path=rows_path,
            source="browser-network",
            response_fields=fields,
            tags=semantic_tags(label, path, " ".join(fields)),
            confidence=0.95,
        ))
        if len(operations) >= 100:
            break

    if not operations:
        raise RuntimeError("no read-only JSON data requests were observed on safe query pages")

    connector_config = dict(profile.connector_config)
    if profile.credential.auth_type == "form":
        if not login_capture:
            raise RuntimeError("login request was not observed")
        login_url = str(login_capture.get("url") or "")
        login_body = login_capture.get("responseBody")
        token_path = ""
        if isinstance(login_body, dict):
            token_path = next((name for name in _TOKEN_NAMES if login_body.get(name) not in {None, ""}), "")
        connector_config.update({
            "login_path": _operation_path(profile, login_url),
            "login_encoding": str(login_capture.get("requestEncoding") or "json"),
            "username_field": str((login_info or {}).get("usernameField") or "username")[:80],
            "password_field": str((login_info or {}).get("passwordField") or "password")[:80],
            "token_path": token_path,
            "token_header": "Authorization",
            "token_prefix": "Bearer" if token_path else "",
        })

    return DiscoveryResult(
        source="browser-network",
        catalog=OperationCatalog(operations=operations, source="browser-network"),
        connector_config=connector_config,
    )
