# 数据库 Profile 仅暴露 Query v1

> 日期：2026-08-12

## 问题

- 数据库 Profile 同时向模型注册 `query` 和 `schema`，但表级授权守卫只允许只读 `query`。
- 模型看到 `schema` 后可能先调用它，随后得到权限错误，再改用 `query`，产生无效调用和误导性的红色错误提示。
- 仅靠运行提示要求模型不要使用 `schema`，无法从工具选择层保证行为一致。

## 变更

- 数据库 Profile 的 MCP 工具策略统一为只向模型暴露 `query`，新建和更新 Profile 后同样保持该契约。
- 现有四个生产 Profile 的运行配置同步迁移为仅 `query`。
- 字段确认继续使用授权表的零行查询；后台 Schema 查看原本就由服务端生成只读 SQL 并调用 `query`，不依赖原生 `schema` 工具。
- 表级授权、只读 SQL 守卫、行数限制和数据库凭据均未放宽或改变。

## 验证与部署

- 本地 `py_compile` 通过；本机 Python 未安装 `pytest`，专项测试改用生产 venv 执行。
- 生产 venv `py_compile` 通过，数据库 Profile 与 MCP 管理专项测试：`14 passed`。
- 生产四个 Profile 均验证为 `include=query`、`resources=false`、`prompts=false`，`.hermes/config.yaml` 权限保持 `0600`。
- 后端源码、测试、release 与 `WORK.md` 已同步；`hermes-gateway` 重启一次，nginx 未 reload。
- 最终 `hermes-gateway`、nginx 均为 active；首页、`/health`、未登录 `/api/auth/me` 分别为 `200/200/401`；新 gateway 进程无 error 级日志。
- 非 Git 配置备份位于 `/usr/local/lib/agent-deploy/backups/db-profile-query-only-20260812_112636`，目录权限 `0700`、配置文件权限 `0600`。
- 代码、测试和文档保持未提交，未执行 commit/push。

## 文件

- `gateway/platforms/api_server.py`
- `tests/gateway/test_api_server_db_profiles.py`
- `.hermes/config.yaml`（非 Git 运行配置）
