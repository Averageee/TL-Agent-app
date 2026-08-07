# 监控管理与 LangSmith 追踪 v1

## 目标

- 面向管理员统一定位“Run 卡住、模型变慢或 Token 异常、工具/MCP/知识库失败”三类生产问题。
- 首版只读，不提供中断、重跑或修改 Run 的能力；TL-Agent 保存运行与告警元数据，完整调用树由 LangSmith Cloud 承载。

## 后端

- 新增独立 SQLite `web_observability.sqlite3`，保存 Run 元数据、告警状态与监控设置，不混入会话库或原有概览指标文件。
- 覆盖前台对话、立即自动化、定时自动化三个真实 Agent 入口，记录根 Run、工具子 Run、模型、Token、耗时、终态与错误契约。
- 新增管理员接口：概览、Run 列表、告警列表/确认、监控设置读取/保存。
- 告警覆盖 Run 无进展、错误率、慢 Run、工具/MCP 失败、知识库异常、单 Run 失败与 Trace 上报异常；支持待处理、已确认、已恢复。
- 阈值按三个运行入口分别配置；默认页面刷新 15 秒，本地 Run 保留 180 天、告警保留 365 天，Cloud Trace 目标保留 30 天。

## LangSmith 与数据保护

- 固定依赖 `langsmith==0.10.16`，使用 `RunTree` 发布根 Run 和工具调用树，按 production/staging/development 拆分 Project。
- Trace 在后台有界队列中异步上传，最多重试 3 次；队列、SQLite 或 Cloud 故障均 fail-open，不阻塞业务 Run。
- API Key、Authorization、Cookie、密码、Token 等凭据按字段和值双层脱敏；手机号、身份证号、邮箱强制脱敏。
- Cloud 仅接收带盐 HMAC 匿名用户 ID；本地保留真实工号映射，供管理员按工号定位。
- 生产 `.env` 当前未配置 LangSmith API Key，部署后采集保持关闭并显示“等待 API Key”；不得生成或猜测凭据。正式启用前需完成内部备案，并由管理员通过安全方式配置 Key、Endpoint、Project、Tracing 和随机盐。

## 验证

- `gateway/observability.py`、`gateway/platforms/api_server.py`、`cron/scheduler.py` 通过生产 `py_compile`。
- 脱敏、三个运行入口、告警恢复、错误率、卡住/慢 Run、存储 fail-open 和管理员接口专项测试通过，结果 `12 passed`。
- 生产 venv 已离线安装并确认 `langsmith==0.10.16`。
- 生产监控 SQLite 已创建，权限为 `0600`。

## 部署

- 后端源码、测试和文档已同步；`hermes-gateway` 重启一次，新进程 PID `36211`，`NRestarts=0`、`ExecMainStatus=0`。
- `hermes-gateway`、nginx 均为 `active`；HTTPS 首页与 `/health` 为 200，未登录 `/api/auth/me` 为 401。
- gateway 启动期保留既有 `tl_mysql_server` 连接关闭与 `kiwi` 取消告警，之后未出现持续错误。
- staging：`/usr/local/lib/agent-deploy/staging/2026-08-06/monitoring-langsmith-20260806_210257`。
- 未修改 `.env`、nginx 或 systemd 配置；未产生非 Git backup。Cloud Trace 因缺少 API Key 保持关闭。
