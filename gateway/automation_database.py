"""Database authorization and runtime bindings for web automation jobs."""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List

from hermes_constants import get_hermes_home


AUTOMATION_DATABASE_ROW_LIMIT = 10_000
AUTOMATION_DATABASE_ARTIFACT_RETENTION_DAYS = 30
_PROFILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")


def normalize_database_scopes(value: Any) -> List[Dict[str, Any]]:
    """Normalize explicit profile/table selections into a stable allowlist."""
    if not isinstance(value, list):
        return []
    by_profile: Dict[str, set[tuple[str, str, str]]] = {}
    for raw_scope in value[:64]:
        if not isinstance(raw_scope, dict):
            continue
        profile_id = str(raw_scope.get("profile_id") or raw_scope.get("profileId") or "").strip()
        if not _PROFILE_ID_RE.fullmatch(profile_id):
            continue
        tables = by_profile.setdefault(profile_id, set())
        for raw_table in raw_scope.get("tables") or []:
            if not isinstance(raw_table, dict):
                continue
            database = str(raw_table.get("database") or raw_table.get("database_name") or "").strip()[:128]
            schema = str(raw_table.get("schema") or raw_table.get("schema_name") or "").strip()[:128]
            table = str(raw_table.get("table") or raw_table.get("table_name") or raw_table.get("name") or "").strip()[:128]
            if table:
                tables.add((database, schema, table))
    return [
        {
            "profile_id": profile_id,
            "tables": [
                {"database": database, "schema": schema, "table": table}
                for database, schema, table in sorted(tables)
            ],
        }
        for profile_id, tables in sorted(by_profile.items())
        if tables
    ]


def _scope_entries(scopes: Iterable[Dict[str, Any]]) -> set[tuple[str, str, str, str]]:
    return {
        (
            str(scope.get("profile_id") or ""),
            str(table.get("database") or ""),
            str(table.get("schema") or ""),
            str(table.get("table") or ""),
        )
        for scope in scopes
        for table in scope.get("tables") or []
        if isinstance(scope, dict) and isinstance(table, dict)
    }


def scopes_are_subset(requested: Any, granted: Any) -> bool:
    requested_scopes = normalize_database_scopes(requested)
    return _scope_entries(requested_scopes).issubset(
        _scope_entries(normalize_database_scopes(granted))
    )


def _read_json(path: Path, fallback: Any) -> Any:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        return loaded
    except (OSError, json.JSONDecodeError, TypeError):
        return fallback


def user_database_scopes(employee_id: str) -> List[Dict[str, Any]]:
    users = _read_json(get_hermes_home() / "web_users.json", [])
    for user in users if isinstance(users, list) else []:
        if isinstance(user, dict) and str(user.get("employee_id") or user.get("id") or "") == employee_id:
            return normalize_database_scopes(user.get("automation_database_scopes"))
    return []


def configured_database_profiles() -> Dict[str, Dict[str, Any]]:
    loaded = _read_json(get_hermes_home() / "web_database_profiles.json", [])
    items = loaded.get("data") if isinstance(loaded, dict) else loaded
    profiles: Dict[str, Dict[str, Any]] = {}
    for raw in items if isinstance(items, list) else []:
        if not isinstance(raw, dict):
            continue
        profile_id = str(raw.get("id") or "").strip()
        if not _PROFILE_ID_RE.fullmatch(profile_id):
            continue
        profiles[profile_id] = {
            "id": profile_id,
            "label": str(raw.get("label") or profile_id),
            "type": str(raw.get("type") or "mysql").strip().lower(),
        }
    return profiles


def database_options_for_user(employee_id: str) -> List[Dict[str, Any]]:
    profiles = configured_database_profiles()
    options = []
    for scope in user_database_scopes(employee_id):
        profile = profiles.get(scope["profile_id"])
        if profile is not None:
            options.append({**profile, "tables": list(scope.get("tables") or [])})
    return options


def error_contract(
    code: str,
    title: str,
    cause: str,
    impact: str,
    recovery: str,
    *,
    action: str,
) -> Dict[str, Any]:
    message = (
        f"{title}\n"
        f"原因：{cause}\n"
        f"影响：{impact}\n"
        f"恢复动作：{recovery}\n"
        f"错误码：{code}"
    )
    return {
        "error_code": code,
        "error_message": message,
        "retryable": False,
        "action": action,
    }


class AutomationDatabaseError(RuntimeError):
    def __init__(self, contract: Dict[str, Any]):
        super().__init__(str(contract.get("error_message") or "数据库自动化运行失败"))
        self.contract = contract


def invalid_scope_contract() -> Dict[str, Any]:
    return error_contract(
        "automation_database_scope_forbidden",
        "数据库自动化授权范围无效",
        "任务选择了管理员尚未授权的数据库连接或数据表。",
        "任务未保存或未开始执行，数据库数据不会被读取。",
        "请重新选择当前可用的数据表；如确需访问，请联系管理员授权后再保存。",
        action="select_authorized_database_tables",
    )


def revoked_scope_contract() -> Dict[str, Any]:
    return error_contract(
        "automation_database_scope_revoked",
        "数据库自动化授权已变化",
        "任务保存的数据表范围已不在当前管理员授权内，或对应数据库连接已被删除。",
        "任务已暂停，本次不会读取数据库，也不会生成新的结果文件。",
        "请编辑任务并重新选择当前获权的数据表，保存后手动恢复任务。",
        action="edit_job_scope_and_resume",
    )


def row_limit_contract(limit: int = AUTOMATION_DATABASE_ROW_LIMIT) -> Dict[str, Any]:
    return error_contract(
        "database_row_limit_exceeded",
        "数据库读取超过单次运行上限",
        f"本次运行从全部数据源累计读取超过 {limit:,} 行。",
        "整次任务已失败，不会提供部分文件或不完整结果。",
        "请在提示词中缩小日期、业务范围或增加更严格的筛选条件后重新运行。",
        action="narrow_query_and_retry",
    )


@dataclass(frozen=True)
class AutomationDatabaseBinding:
    scopes: List[Dict[str, Any]]
    profile_types: Dict[str, str]
    toolsets: List[str]
    preamble: str
    run_id: str

    def session_scope(self) -> str:
        return json.dumps(
            {
                "source": "automation",
                "run_id": self.run_id,
                "row_limit": AUTOMATION_DATABASE_ROW_LIMIT,
                "scopes": self.scopes,
                "profile_types": self.profile_types,
            },
            ensure_ascii=False,
        )


def prepare_job_database_binding(job: Dict[str, Any]) -> AutomationDatabaseBinding | None:
    scopes = normalize_database_scopes(job.get("database_scopes"))
    if not scopes:
        return None
    owner = str(job.get("owner") or "").strip()
    granted = user_database_scopes(owner)
    profiles = configured_database_profiles()
    if not owner or not scopes_are_subset(scopes, granted) or any(
        scope["profile_id"] not in profiles for scope in scopes
    ):
        raise AutomationDatabaseError(revoked_scope_contract())

    profile_types = {
        scope["profile_id"]: profiles[scope["profile_id"]]["type"]
        for scope in scopes
    }
    table_lines = []
    for scope in scopes:
        profile = profiles[scope["profile_id"]]
        labels = [
            ".".join(
                part for part in (table.get("database"), table.get("schema"), table.get("table"))
                if part
            )
            for table in scope.get("tables") or []
        ]
        table_lines.append(
            f"- {profile['label']}（{profile['type']}，连接 ID {scope['profile_id']}）："
            + "、".join(labels)
        )
    preamble = (
        "[系统数据库自动化约束：本任务已获准以无人值守方式只读查询下列明确数据表。"
        "必须使用对应 db-profile MCP 的 query 工具读取真实数据，不得猜测；"
        "调用工具时 database 参数必须填写连接 ID。禁止写入 SQL、DDL 和访问未列出的表。"
        f"全部数据源本次运行累计最多读取 {AUTOMATION_DATABASE_ROW_LIMIT:,} 行，禁止拆分查询绕过。"
        "输出类型、字段、文件名和格式完全遵循用户提示词；无数据时正常完成并明确说明无数据。]\n"
        + "\n".join(table_lines)
    )
    return AutomationDatabaseBinding(
        scopes=scopes,
        profile_types=profile_types,
        toolsets=[f"db-profile-{scope['profile_id']}"[:64] for scope in scopes],
        preamble=preamble,
        run_id=uuid.uuid4().hex,
    )
