# Oracle 结构查询 TTC 修复 v1

> 日期：2026-08-05

## 问题

- Oracle Profile 已能登录并执行简单查询，但后台“查看数据库表”报 `TTC error: received code 2 during response reading`。
- 生产分层复现确认：`SELECT 1 FROM dual` 和真实 `ALL_TAB_COLUMNS` 字段查询成功；加入 `'' AS column_default` 后触发 TTC 错误。
- Oracle 将空字符串视为无类型 `NULL`，go-ora v3 无法稳定解析该结果投影。问题位于后台 Oracle Schema SQL，不是连接、密码、Service Name、权限或业务表数据。

## 变更

- Oracle Schema SQL 的 `column_default`、`column_comment` 改为 `CAST(NULL AS VARCHAR2(1))`，为占位列声明明确类型。
- 仅在 Oracle 分支把 MCP 返回的 `NULL` 占位归一化为空字符串。
- MySQL、PostgreSQL、TimescaleDB、SQLite 的 SQL、解析和连接配置保持不变。
- 新增专项测试，固定有类型空值和 Oracle 占位归一化契约。

## 文件

- `gateway/platforms/api_server.py`
- `tests/gateway/test_api_server_db_profiles.py`

## 验证与部署

- 生产 venv `py_compile` 通过。
- 专项测试 `3 passed`。
- 使用生产代码生成的完整 Oracle Schema SQL，通过生产 `/opt/db-mcp-server/server` 和现有 Oracle Profile 真实查询成功：`isError=false`，返回 11,365 个字符，无 TTC 错误。
- 后端源码和测试已同步，`hermes-gateway` 重启一次；重启后无持续错误。
- `hermes-gateway`、`nginx` 均为 active；生产首页和 `/health` 返回 200，未登录 `/api/auth/me` 返回 401。
- 未修改前端、nginx、运行配置、凭据、数据库数据或 db-mcp 二进制。
- 未产生非 Git backup；代码和文档保持未提交，未执行 commit/push。
