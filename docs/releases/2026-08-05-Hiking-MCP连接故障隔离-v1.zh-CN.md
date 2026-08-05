# Hiking MCP 连接故障隔离 v1

> 发布日期：2026-08-05

## 问题

数据库 Profile 删除会同步关闭并重新发现全部 MCP。全局配置中的 `hiking` 指向 `https://www.alltrails.com/mcp`，生产服务器无法建立到 `www.alltrails.com:443` 的 TCP 连接；每次连接耗满默认 60 秒并执行 3 次重试，导致数据库 CRUD 长时间等待，期间其他 MCP 也被整体关闭和重建。

本机对同一地址可获得 HTTP 响应，生产服务器的 GET 和 MCP initialize 请求均在约 4.2 秒连接超时，因此当前故障位于 hermes 到 AllTrails 的出站网络路径，尚未进入 TLS、HTTP 或 MCP 协议阶段。

## 生产处理

- 保留 `hiking` MCP 配置，只将 `.hermes/config.yaml` 中的 `hiking.enabled` 设置为 `false`，后续网络恢复后可重新启用。
- 重启一次 `hermes-gateway` 使隔离生效；未修改 nginx。
- 本次未改代码。数据库 CRUD 的全局 MCP 重载与非幂等删除仍需后续代码修复。

## 验证

- 配置读回 `hiking.enabled=false`。
- gateway 本次启动后没有 Hiking 连接尝试。
- 四组数据库 MCP 子进程已重新启动；未发现 MCP 启动错误。
- `hermes-gateway`、`nginx` 为 active；生产首页和 `/health` 返回 200，未登录 `/api/auth/me` 返回 401。

## 备份与回滚

- 修改前将 `.hermes/config.yaml` 精确备份到 `/usr/local/lib/agent-deploy/backups/hiking-mcp-disable-20260805_103856/config.yaml`。
- backup 目录权限 0700，文件权限 0600。
- 回滚时恢复该文件并重启 `hermes-gateway`；只有确认生产服务器可连接 AllTrails 后才应重新启用 Hiking。

## 后续

- 数据库 Profile 新增、编辑、删除应只重载目标 `db-profile-*` MCP，不得重新发现无关 MCP。
- 删除接口应改为幂等，并在注册表已删除、后续清理或重载失败时返回与实际状态一致的结果。
- Hiking 如需继续使用，应先解决服务器到 `www.alltrails.com:443` 的出站网络访问，或更换生产可达的合规 MCP 地址。
