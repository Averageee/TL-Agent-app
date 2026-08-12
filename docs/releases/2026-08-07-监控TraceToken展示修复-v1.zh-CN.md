# 监控 Trace Token 展示修复 v1

## 问题

- Trace 脱敏规则把所有包含 `token` 的字段都当作凭据，导致 `input_tokens`、`output_tokens`、`total_tokens` 等数值计数在上传前被替换为 `[REDACTED]`。
- LangSmith 根 Run 顶层 Token 字段未自动识别 `outputs.usage` 时返回 0，站内 Trace 详情因此全部显示 0；本地监控库仍保存真实计数。

## 修复

- 仅对白名单形态且值为数字的 `*_tokens`、`*_token_count` 计数字段放行；字符串型 access/API/session Token、Authorization、Cookie 和其他凭据继续脱敏。
- LangSmith Run 序列化优先读取顶层 Token 字段，其次读取 `outputs.usage` 中的 input/prompt、output/completion 和 total Token。
- Cloud 历史 Trace 已被脱敏或顶层字段为 0 时，仅根 Run 回退使用本地监控库的输入、输出和总 Token；工具子节点不继承根 Run 计数。
- 未修改数据库结构、前端接口契约或 Trace 抽屉；历史 Trace 无需重新上传即可恢复根 Run Token 展示。

## 验证

- 生产 venv `py_compile` 通过，监控专项测试共 `16 passed`。
- 生产历史 Trace 本地总 Token 为 `21,668`，站内详情修复后同为 `21,668`。
- 验证字符串型 `access_token` 仍为 `[REDACTED]`，数值型 `total_tokens` 保持原值。
- 重启后 `hermes-gateway`、`nginx` 均为 `active`；首页与 `/health` 为 200，未登录 `/api/auth/me` 与 Trace 详情接口均为 401，error 级日志为 0。

## 部署

- 后端源码与专项测试已同步生产，`hermes-gateway` 重启一次；未修改或 reload nginx。
- 未修改 `.env`、`.hermes`、数据库、systemd 或其他非 Git 文件，未产生 backup。

## 恢复

从 Gitee 恢复本次后端源码、测试和文档后重启 `hermes-gateway`；无需恢复运行期配置或数据。
