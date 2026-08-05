# Oracle 空闲连接 EOF 恢复 v1

> 日期：2026-08-05

## 问题

- Oracle Profile 首次查询成功，但连接空闲后再次查询返回 `query execution failed: EOF`。
- 生产复现确认 db-mcp 进程和 stdio 会话仍存活，失效的是 go-ora 连接池中的数据库连接；db-mcp 将该故障作为 `CallToolResult.isError` 返回，并未抛出异常。
- Hermes 原有 MCP 会话恢复只处理抛出的 transport 异常，因此不会重建 db-mcp 会话；旧实现还可能在旧 session 仍为 ready 时提前重试。

## 变更

- MCP 工具处理器识别精确错误 `query execution failed: EOF`，触发对应 MCP transport 重连并只重试一次。
- 工具以 `CallToolResult.isError` 返回连接失效错误时，也进入已有会话恢复链路。
- 重连等待增加 session 身份变化条件，确保重试使用新 session，而不是仍处于 ready 状态的旧 session。
- 非 EOF 的数据库错误、认证错误和普通工具错误继续走原有路径；MySQL、PostgreSQL、TimescaleDB、SQLite 的连接参数和 SQL 未修改。
- 撤回用于稳定复现的 Oracle `conn_max_idle_time_seconds=60`、`conn_max_lifetime_seconds=240` 临时参数，恢复原生产 Profile。

## 文件

- `tools/mcp_tool.py`
- `tests/tools/test_mcp_tool_session_expired.py`
- `gateway/platforms/api_server.py`
- `tests/gateway/test_api_server_db_profiles.py`

## 验证与部署

- 生产 venv `py_compile` 通过。
- Oracle Schema 与 MCP 会话恢复专项测试共 `22 passed`；覆盖工具返回 EOF 后重连、新 session 等待、成功重试和非连接错误不重连。
- 后端源码、测试和文档已同步；`hermes-gateway` 重启一次，本次启动日志无 EOF、exception、traceback 或持续错误。
- `hermes-gateway`、`nginx` 均为 active；生产首页和 `/health` 返回 200，未登录 `/api/auth/me` 返回 401；Oracle MCP 进程正常运行。
- 未修改前端和 nginx，未 reload nginx。
- 非 Git 配置 backup：`/usr/local/lib/agent-deploy/backups/oracle-eof-recovery-20260805_111904/oracle.json`；已用其恢复 `/etc/hermes-mcp/profiles/oracle.json`。
- 代码和文档保持未提交，未执行 commit/push。
