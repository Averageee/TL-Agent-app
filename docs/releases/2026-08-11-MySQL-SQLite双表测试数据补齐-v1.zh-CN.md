# MySQL / SQLite 双表测试数据补齐 v1

> 发布日期：2026-08-11
> 范围：`daily-operations-report` 三数据库一致性测试的数据准备
> 类型：仅生产数据部署，无后端代码或前端改动

## 目标

让生产 MySQL 和 SQLite 测试数据源同时包含以下两张完整业务表，供同一套 50 题跨数据库回归：

- `water_prod_consumption_data`
- `water_prod_quality_data`

## 部署结果

| 数据源 | 表 | 字段数 | 行数 | 水厂数 | 日期范围 |
|---|---|---:|---:|---:|---|
| MySQL `tl_plant_ops` | `water_prod_consumption_data` | 48 | 16,276 | 48 | 2023-03-01 至 2026-08-03 |
| MySQL `tl_plant_ops` | `water_prod_quality_data` | 29 | 16,341 | 48 | 2023-02-21 至 2026-08-03 |
| SQLite `quality_data` | `water_prod_consumption_data` | 48 | 16,276 | 48 | 2023-03-01 至 2026-08-03 |
| SQLite `quality_data` | `water_prod_quality_data` | 29 | 16,341 | 48 | 2023-02-21 至 2026-08-03 |

SQLite 文件仍为 `/data/project/ai/logs/sqlite-tests/water_prod_quality_data.sqlite3`，属主和权限保持 `0:999`、`0640`。MySQL MCP 的 `db_mcp_reader` 账号保持只读，数据导入使用服务器本机运维连接完成，未扩大 Agent 权限。

## 数据转换

- MySQL 水质表使用原 Navicat/MySQL 数据，移除破坏性的 `DROP TABLE IF EXISTS`。
- 目标数据库是 MariaDB 10.6，建表排序规则由 MySQL 8 专属的 `utf8mb4_0900_ai_ci` 转换为服务器默认的 `utf8mb4_unicode_ci`。
- SQLite 消耗表由原 MySQL DDL 映射为 SQLite 类型，保留 48 个字段、主键和日期/水厂索引；16,276 条 INSERT 在单事务内执行。

## 备份与回滚

备份目录：`/usr/local/lib/agent-deploy/backups/water-dual-db-20260811-092626`

- SQLite 导入前完整文件备份：`water_prod_quality_data.sqlite3.preimport`
- SQLite 导入前 SHA-256：`f91594e5273ca166bb370148aff24ffc11177407cd9f5228c87884e9006d050b`
- MySQL 导入前目标水质表不存在；`rollback_mysql.sql` 可删除本次新增表。
- `backup-manifest.txt` 记录导入前文件权限、属主、大小和精确回滚目标。

## 验证

- 本地 SQLite 转换预演：48 字段、16,276 行、48 个水厂、日期范围和删除标记均与源基线一致。
- 正式导入后使用 MySQL MCP 只读账号查询两表成功。
- SQLite 使用只读连接查询两表成功。
- 四张表的字段数、行数、水厂数、最早日期和最晚日期全部与题库基线一致。
- 未修改源码、数据库 Profile、Skill、nginx 或 systemd 配置；未重启服务。

