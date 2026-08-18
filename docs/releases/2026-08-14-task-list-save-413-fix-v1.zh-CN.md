# 任务列表保存 413 修复 v1

## 变更

- 定位到生产 nginx 对 `ai.tsingluo.cn` 使用默认 1 MB 请求体上限；前端整列表保存超过该限制后返回 413，任务列表显示“任务列表保存失败”。
- 仅在 `/etc/nginx/sites-enabled/ai.conf` 为该站点设置 `client_max_body_size 20M`，不修改 gateway、前端源码或 dist。

## 验证

- `nginx -t` 通过。
- reload 后执行一次生产健康检查，并确认任务列表保存请求不再受默认 1 MB 限制。

## 备份与部署

- 非 Git 配置备份：`/usr/local/lib/agent-deploy/backups/task-list-save-413-20260814_155335/ai.conf`。
- 已 reload `nginx`；未重启 `hermes-gateway`。
