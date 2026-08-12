# Oracle 列名与 MCP 熔断修复 v1

> 日期：2026-08-12

## 问题

- Oracle 真实列名为普通未加引号标识符 `DATE`，模型生成 `"date"` 后，Oracle 按精确小写列名解析并返回 `ORA-00904`。
- 数据库 Skill 的运行提示没有说明如何在只开放 `query` 的授权边界内确认列名，模型调用 `schema` 又会被表级范围守卫拒绝。
- MCP 通用熔断器把 SQL 语法、无效列名和权限等工具级错误也累计为服务器故障，连续三次后误报 `server unreachable` 并阻断 60 秒。

## 变更

- Oracle 数据库 Skill 运行提示要求先对授权表执行零行查询，以返回表头确认真实列名；普通 Oracle 标识符不加双引号，日期字面量使用 `DATE 'YYYY-MM-DD'`。
- MCP 收到结构化工具错误时重置服务器故障计数，因为该响应已经证明服务端和传输可达。
- MCP SDK 以异常形式返回 `Error executing tool` 时同样按工具级错误处理；真正的未连接、传输和会话故障仍进入原熔断与 EOF 重连链路。

## 验证与部署

- 生产 venv `py_compile` 通过。
- MCP EOF 恢复、工具错误熔断分类和 Oracle 查询指引专项测试：`24 passed`。
- 生产 Oracle 授权表执行 `SELECT * ... WHERE 1 = 0` 成功，返回表头包含 `DATE` 与 `FACTORY_ID`。
- 后端源码、测试和文档已同步；`hermes-gateway` 重启一次，`hermes-gateway`、`nginx` 均为 active，首页和 `/health` 返回 200，未登录 `/api/auth/me` 返回 401。
- 新进程存在与本次无关的外部 MCP 启动告警：`job_search` 上游返回 429，八字 MCP 向 stdout 输出非 JSON；未影响 gateway、Oracle MCP 和本站健康接口。
- 未修改前端、nginx、运行配置、凭据或数据库数据；未产生非 Git backup。
- 代码、测试和文档保持未提交，未执行 commit/push。

## 文件

- `gateway/platforms/api_server.py`
- `tools/mcp_tool.py`
- `tests/tools/test_mcp_tool_session_expired.py`
- `tests/gateway/test_api_server_db_profiles.py`
