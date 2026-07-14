"""Session-scoped SQL allowlist enforcement for database MCP tools."""

from __future__ import annotations

import json
from typing import Any, Dict, Optional


def _normalized(value: Any) -> str:
    return str(value or "").strip().lower()


def _load_scope() -> Dict[str, Any]:
    from gateway.session_context import get_session_env

    raw = get_session_env("HERMES_SESSION_DB_SCOPE", "")
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _is_database_mcp_tool(tool_name: str) -> bool:
    name = _normalized(tool_name)
    return name.startswith("mcp_db_profile_") or name.startswith("mcp_mysql_demo_") or name.startswith("mcp_skill_db_")


def validate_database_tool_call(tool_name: str, args: Dict[str, Any]) -> Optional[str]:
    """Return a block message when a scoped run attempts an unsafe DB call."""
    config = _load_scope()
    scopes = config.get("scopes")
    if not isinstance(scopes, list) or not scopes or not _is_database_mcp_tool(tool_name):
        return None

    if not _normalized(tool_name).endswith("_query"):
        return "数据库 Skill 仅允许使用只读 query 工具。"

    profile_id = str(args.get("database") or "").strip()
    scope = next(
        (item for item in scopes if isinstance(item, dict) and item.get("profile_id") == profile_id),
        None,
    )
    if scope is None:
        return f"数据库连接 {profile_id or '未知'} 未被当前 Skill 授权。"

    sql = str(args.get("query") or "").strip()
    if not sql:
        return "数据库查询不能为空。"
    try:
        from sqlglot import exp, parse
        from sqlglot.errors import ParseError
    except ImportError:
        return "数据库范围守卫缺少 sqlglot，已拒绝查询。"

    profile_types = config.get("profile_types") or {}
    db_type = _normalized(profile_types.get(profile_id) or "mysql")
    dialect = "postgres" if db_type in {"postgres", "timescaledb"} else db_type
    try:
        expressions = parse(sql, read=dialect)
    except (ParseError, ValueError) as exc:
        return f"SQL 无法安全解析，已拒绝：{exc}"
    if len(expressions) != 1:
        return "每次只允许执行一条只读 SQL。"
    expression = expressions[0]
    forbidden = (exp.Insert, exp.Update, exp.Delete, exp.Create, exp.Drop, exp.Alter, exp.Merge, exp.Command)
    if any(expression.find(node_type) is not None for node_type in forbidden):
        return "数据库 Skill 禁止执行写入、DDL 或管理语句。"
    if not isinstance(expression, (exp.Query, exp.Select, exp.Union)):
        return "数据库 Skill 仅允许 SELECT/只读查询。"

    allowed = set()
    for table in scope.get("tables") or []:
        if not isinstance(table, dict):
            continue
        allowed.add((_normalized(table.get("database")), _normalized(table.get("schema")), _normalized(table.get("table"))))
    if not allowed:
        return "当前 Skill 没有勾选任何可读表。"

    cte_names = {_normalized(cte.alias_or_name) for cte in expression.find_all(exp.CTE)}
    for table in expression.find_all(exp.Table):
        table_name = _normalized(table.name)
        if not table_name or table_name in cte_names:
            continue
        qualifier = _normalized(table.db)
        catalog = _normalized(table.catalog)
        candidates = set()
        if db_type == "mysql":
            candidates.add((catalog or qualifier, "", table_name))
        elif db_type in {"postgres", "timescaledb"}:
            candidates.add((catalog, qualifier, table_name))
            if not catalog:
                candidates.update((database, qualifier, table_name) for database, _schema, _table in allowed)
        elif db_type == "oracle":
            candidates.update((database, qualifier, table_name) for database, _schema, _table in allowed)
        else:
            candidates.add(("", "", table_name))
        if not qualifier and not catalog:
            matches = {entry for entry in allowed if entry[2] == table_name}
            if len(matches) == 1:
                candidates.update(matches)
        if not candidates.intersection(allowed):
            rendered = ".".join(part for part in (catalog, qualifier, table_name) if part)
            return f"表 {rendered or table_name} 未被当前 Skill 授权。"
    return None
