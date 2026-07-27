"""Pure helpers shared by browser discovery stages."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable
from urllib.parse import parse_qsl, urlsplit, urlunsplit


SAFE_TEXT = re.compile(
    r"(query|search|list|monitor|history|trend|report|data|dashboard|detail|next|"
    r"查询|搜索|列表|监测|监控|历史|趋势|报表|数据|看板|详情|下一页|水位|液位|设备|台账|"
    r"查询|搜索|列表|监测|监控|历史|趋势|报表|数据|看板|详情|下一页|水位|液位|设备|台账)",
    re.IGNORECASE,
)
UNSAFE_TEXT = re.compile(
    r"(add|create|edit|delete|remove|save|submit|control|dispatch|reset|approve|"
    r"publish|upload|import|enable|disable|logout|sign out|"
    r"新增|创建|编辑|删除|移除|保存|提交|控制|下发|复位|重置|审批|确认|发布|上传|导入|启用|停用|退出|"
    r"新增|创建|编辑|删除|移除|保存|提交|控制|下发|复位|重置|审批|确认|发布|"
    r"上传|导入|启用|停用|退出)",
    re.IGNORECASE,
)
SECRET_NAME = re.compile(
    r"password|passwd|pwd|token|authorization|cookie|secret|api[-_]?key|credential",
    re.IGNORECASE,
)
TOKEN_NAMES = ("access_token", "accessToken", "token", "id_token", "jwt")
MIN_BROWSER_NAVIGATION_TIMEOUT_SECONDS = 60
MIN_BROWSER_APP_READY_TIMEOUT_SECONDS = 10
MAX_BROWSER_APP_READY_TIMEOUT_SECONDS = 30


def browser_navigation_timeout_ms(profile: Any) -> int:
    """Allow complex SPA assets to load without changing API request timeouts."""
    return max(MIN_BROWSER_NAVIGATION_TIMEOUT_SECONDS, int(profile.timeout_seconds)) * 1000


def browser_app_ready_timeout_ms(profile: Any) -> int:
    """Bound the extra wait for a SPA to render its interactive application."""
    seconds = max(MIN_BROWSER_APP_READY_TIMEOUT_SECONDS, int(profile.timeout_seconds))
    return min(MAX_BROWSER_APP_READY_TIMEOUT_SECONDS, seconds) * 1000


def find_row_list(value: Any, prefix: str = "") -> tuple[str, list[Any] | None]:
    """Return the strongest nested list candidate without retaining sample rows."""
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
                walk(item, f"{path}.{key}".strip("."), depth + 1)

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


_ENVELOPE_KEYS = ("data", "result", "payload", "body", "content")


def infer_response_shape(value: Any) -> tuple[str, str, Any, tuple[str, ...]]:
    """Identify a bounded readable payload without collapsing every shape into rows."""
    current = value
    path = ""
    for _depth in range(6):
        if not isinstance(current, dict):
            break
        next_key = next((
            key for key in _ENVELOPE_KEYS
            if key in current and isinstance(current[key], (dict, list))
        ), "")
        if not next_key:
            break
        path = f"{path}.{next_key}".strip(".")
        current = current[next_key]

    if isinstance(current, list):
        fields = response_fields(current)
        path_text = path.lower()
        if any(isinstance(item, dict) and isinstance(item.get("children"), list) for item in current[:20]):
            shape = "tree"
        elif any(word in path_text for word in ("option", "dict", "enum")):
            shape = "options"
        elif any(word in path_text for word in ("series", "chart", "trend")):
            shape = "series"
        else:
            shape = "rows"
        return shape, path, current, fields

    rows_path, rows = find_row_list(current)
    if rows is not None:
        full_path = ".".join(filter(None, (path, rows_path)))
        fields = response_fields(rows)
        path_text = full_path.lower()
        if any(isinstance(item, dict) and isinstance(item.get("children"), list) for item in rows[:20]):
            shape = "tree"
        elif any(word in path_text for word in ("option", "dict", "enum")):
            shape = "options"
        elif any(word in path_text for word in ("series", "chart", "trend")):
            shape = "series"
        else:
            shape = "rows"
        return shape, full_path, rows, fields

    if isinstance(current, dict) and current:
        fields = tuple(str(key)[:128] for key in list(current)[:100])
        numeric = sum(
            isinstance(item, (int, float)) and not isinstance(item, bool)
            for item in current.values()
        )
        metric_key = any(
            word in str(key).lower()
            for key in current
            for word in ("count", "total", "rate", "ratio", "amount", "value", "metric", "stat")
        )
        shape = "metrics" if numeric >= 2 or metric_key else "record"
        return shape, path, current, fields
    return "", "", None, ()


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
        "department": ("department", "organization", "部门", "组织"),
        "list_query": ("query", "search", "list", "查询", "搜索", "列表", "台账"),
        "detail": ("detail", "详情", "明细"),
    }
    return tuple(name for name, words in groups.items() if any(word in text for word in words))


def same_origin(first: str, second: str) -> bool:
    left = urlsplit(first)
    right = urlsplit(second)
    return left.scheme == right.scheme and left.netloc == right.netloc


def url_origin(value: str) -> str:
    parsed = urlsplit(str(value or ""))
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def allowed_origins(profile: Any) -> set[str]:
    origins = {url_origin(profile.base_url)}
    configured = profile.connector_config.get("api_origins") if isinstance(profile.connector_config, dict) else []
    if isinstance(configured, list):
        origins.update(url_origin(str(item)) for item in configured[:10])
    return {item for item in origins if item}


def origin_allowed(profile: Any, value: str) -> bool:
    return url_origin(value) in allowed_origins(profile)


def safe_scalar(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return value[:200]
    return None


def redact(value: Any, depth: int = 0) -> Any:
    if depth > 7:
        return None
    if isinstance(value, dict):
        return {
            str(key)[:128]: "***" if SECRET_NAME.search(str(key)) else redact(item, depth + 1)
            for key, item in list(value.items())[:100]
        }
    if isinstance(value, list):
        return [redact(item, depth + 1) for item in value[:50]]
    return safe_scalar(value)


def request_body(request: Any) -> tuple[str, Dict[str, Any]]:
    headers = {str(key).lower(): str(value) for key, value in request.headers.items()}
    content_type = headers.get("content-type", "").lower()
    raw = request.post_data or ""
    loaded: Any = None
    if "multipart" in content_type:
        return "multipart", {}
    if "json" in content_type:
        try:
            loaded = request.post_data_json
        except (AttributeError, ValueError, json.JSONDecodeError):
            try:
                loaded = json.loads(raw)
            except (TypeError, ValueError, json.JSONDecodeError):
                loaded = None
        encoding = "json"
    elif "form" in content_type or "urlencoded" in content_type:
        loaded = dict(parse_qsl(str(raw), keep_blank_values=True))
        encoding = "form"
    else:
        try:
            loaded = json.loads(raw) if raw else None
            encoding = "json" if isinstance(loaded, dict) else ""
        except (TypeError, ValueError, json.JSONDecodeError):
            loaded = None
            encoding = ""
    if not isinstance(loaded, dict):
        return encoding, {}
    return encoding, {
        str(key)[:80]: "***" if SECRET_NAME.search(str(key)) else safe_scalar(item)
        for key, item in list(loaded.items())[:80]
    }


def operation_path(profile: Any, absolute_url: str) -> str:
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


def operation_id(method: str, path: str, index: int) -> str:
    name = re.sub(r"[^A-Za-z0-9_.-]+", "-", urlsplit(path).path.strip("/"))
    prefix = "query" if method == "POST" else "get"
    return (f"auto-{prefix}-{name}" if name else f"auto-operation-{index}")[:96]


def value_format(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[ T].*)?", value):
        return "date-time" if len(value) > 10 else "date"
    return "string"


def flatten_scalars(value: Any, result: Dict[str, set[str]], depth: int = 0) -> None:
    if depth > 6:
        return
    if isinstance(value, dict):
        for key, item in list(value.items())[:100]:
            if isinstance(item, (str, int, float, bool)):
                result.setdefault(str(key).lower().replace("_", ""), set()).add(str(item)[:200])
            else:
                flatten_scalars(item, result, depth + 1)
    elif isinstance(value, list):
        for item in value[:20]:
            flatten_scalars(item, result, depth + 1)
