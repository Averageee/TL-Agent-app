# TL-Agent

面向企业内部知识、数据和业务系统的 Web AI Agent 平台。

[生产地址](https://ai.tsingluo.cn) · [上游 Hermes Agent](https://github.com/NousResearch/hermes-agent) · [MIT License](LICENSE)

> TL-Agent 基于 Nous Research 的开源项目 Hermes Agent 二次开发，不是 Hermes 官方发行版，也不是从零重写 Agent 内核。Hermes 提供模型调用、Agent Loop、工具系统、Skills / Plugins / MCP、会话与定时调度等底座；TL-Agent 主要完成企业 Web 产品层、权限与数据边界、RAG、数据库 Agent、业务系统接入、自动化和生产可观测性。

## 项目定位

Hermes 原生形态更偏个人 Agent、CLI 和消息平台。TL-Agent 保留其核心能力，在网关边界外扩展出一套可部署的企业应用：普通用户通过工作台发起任务，管理员集中维护模型、角色、技能、知识库、数据库和 MCP，系统对用户、数据源、表、会话和产物做服务端隔离。

| 项目 | 当前实现 |
| --- | --- |
| 用户端 | Vue 3 工作台、流式对话、任务历史、角色/角色团、技能、知识库、自动化、文件产物与分享 |
| 管理端 | 用户、模型、数据库、技能、知识库、业务系统、MCP、插件、反馈与监控管理 |
| 后端 | Hermes Gateway 上的 Web API、SSE Run 协议、权限校验、任务编排和领域服务 |
| 检索 | SQLite FTS5 + sqlite-vec / NumPy + RRF + Rerank，可逐级降级 |
| 数据接入 | MySQL、SQLite、PostgreSQL、Oracle、TimescaleDB Profile 与 MCP 适配 |
| 运行方式 | Nginx 托管前端并反代 API，`hermes-gateway` 承载 Agent 和业务接口 |
| 生产环境 | [ai.tsingluo.cn](https://ai.tsingluo.cn)（需要授权账号） |

## 基于 Hermes 做了什么

下表只列 TL-Agent 新增或实质重构的部分；Hermes 已有的通用 Agent 能力不计入自研范围。

| 模块 | 类型 | TL-Agent 的工作 | 关键实现 |
| --- | --- | --- | --- |
| 企业 Web 工作台 | 新增 | 建设独立 Vue 3 用户端与管理端，将 Run、SSE、审批、目录和管理能力产品化 | 配套仓库 `TL-Agent-front`；`src/App.vue`、`src/AdminApp.vue`、`src/api/runsClient.js` |
| 多用户与管理权限 | 扩展 | 工号登录、前后台会话隔离、管理员白名单、用户偏好、反馈和资源归属校验 | `gateway/platforms/api_server.py`、`gateway/authz_mixin.py` |
| 技能平台 | 扩展 | 把装饰性技能市场改为真实目录；支持按用户安装、聊天多选、文本 SOP 技能 CRUD、分类和版本管理 | `/api/my-skills`、`/api/skills`、Hermes Skills 加载链路 |
| 知识库 / RAG | 新增 | 实现上传、解析、切块、索引、混合召回、RRF 融合、Rerank、原文件预览、前台多选和隔离评测 | `gateway/kb_store.py`、`gateway/kb_embedding.py`、`deploy/hermes-home/plugins/kb-search/` |
| 数据库 Agent | 新增/重构 | 建立中心化 Profile、凭据引用、五类数据库适配、Schema 查看、Skill/用户表级授权和只读 SQL 守卫 | `gateway/db_scope_guard.py`、`gateway/automation_database.py`、MCP 会话绑定 |
| 自动化任务 | 重构 | 在 Hermes Cron 上补齐 Web 创建/编辑/暂停/恢复、独立追问会话、审批上下文隔离、记录管理、批量下载和数据库无人值守查询 | `cron/jobs.py`、`cron/scheduler.py`、Run artifact 链路 |
| 业务系统接入 | 新增 | 受控发现登录入口和只读操作，支持表单登录、请求重放、SPA 探索、Playwright 发现和用户隔离产物 | `gateway/business_lab.py`、`gateway/business_artifacts.py`、`deploy/hermes-home/plugins/business-systems/` |
| MCP 与插件管理 | 扩展 | 统一数据库、URL 和命令型 MCP 管理；命令 MCP 增加固定版本、独立凭据、文件授权、DynamicUser 沙箱和探测后原子切换 | `gateway/mcp_command_management.py`、`gateway/mcp_sandbox_exec.py`、`tools/mcp_tool.py` |
| 对话与产物 | 新增/重构 | Web Run 断线恢复、结构化审批与精确 ACK、文件下载卡片、ECharts、对话选择分享、任务文件夹和并发持久化 | `gateway/platforms/api_server_approval.py`、`gateway/platforms/api_server_share.py` |
| 运行监控 | 新增 | 统一对话/立即自动化/定时自动化三类 Run 元数据，提供告警状态机、脱敏调用树、Token/耗时统计和 LangSmith 降级 | `gateway/observability.py`、独立监控 SQLite |
| 错误契约 | 重构 | 将模型、工具、MCP、知识库和自动化失败统一为可脱敏、可恢复、可展示的结构化错误 | `agent/run_error_contract.py` 及三类 Run 入口 |

## 与上游的边界

| Hermes Agent 提供 | TL-Agent 在此基础上提供 |
| --- | --- |
| Agent Loop、模型 Provider 与工具调用 | 面向企业用户的 Web Run 协议、资源选择和任务体验 |
| Skills、Plugins、MCP 扩展机制 | 技能市场、后台管理、数据库权限和 MCP 生命周期治理 |
| Session、Memory、Cron 基础能力 | 工号级隔离、Web 会话持久化、自动化执行记录和追问会话 |
| CLI、TUI 与消息平台 Gateway | Vue 用户端、管理后台、Nginx 部署和生产运维链路 |
| 通用文件、终端、浏览器等工具 | 知识库检索、业务系统发现、企业数据只读查询与产物管理 |

这种边界是有意保留的：TL-Agent 尽量不扩大 Hermes 核心工具面，而是在 Gateway、Plugin、Skill 和 MCP 边界上增加业务能力，降低跟随上游演进时的维护成本。

## 系统架构

```mermaid
flowchart LR
    User["普通用户"] --> Web["Vue 3 用户工作台"]
    Admin["管理员"] --> Console["Vue 3 管理后台"]
    Web --> Nginx["Nginx<br/>静态资源 + API 代理"]
    Console --> Nginx
    Nginx --> API["Hermes Gateway<br/>/v1/runs + /api/*"]

    API --> Core["Hermes Agent Core<br/>模型 + Agent Loop + Tools"]
    API --> Catalog["模型 / 角色 / 技能 / 用户目录"]
    API --> KB["RAG<br/>FTS5 + Vector + RRF + Rerank"]
    API --> Jobs["Automation<br/>Cron + 独立会话 + Artifacts"]
    API --> Monitor["Observability<br/>SQLite + LangSmith"]

    Core --> MCP["MCP / Plugins"]
    MCP --> DB["数据库 Profiles<br/>表级只读范围"]
    MCP --> Systems["外部业务系统<br/>受控发现与调用"]
```

### 一次任务如何运行

1. 用户选择模型、角色/角色团、技能、知识库和附件，前端创建 `/v1/runs`。
2. Gateway 从服务端会话解析用户身份和授权资源，不能由模型参数自行扩大范围。
3. Hermes Agent Core 执行模型与工具循环，审批请求和运行事件通过 SSE 返回。
4. 前端按事件恢复执行过程、工具调用、回答和文件产物；断线后可继续轮询恢复。
5. 监控模块记录 Run、工具、Token、耗时和错误，Cloud Trace 不可用时不阻塞业务。

## 关键工程设计

### RAG 不是接口占位

- 支持 TXT、Markdown、CSV、PDF、DOCX 和 XLSX 的解析、留档、切块、删除与重建索引。
- 中文关键词走 FTS5 trigram，语义召回优先使用 sqlite-vec，扩展不可用时退回 NumPy cosine。
- 两路结果按 chunk ID 做 RRF 融合，再进入可配置 Rerank；Embedding、向量或 Rerank 不可用时逐级降级。
- 检索范围由服务端注入的 namespace 和知识库清单控制，插件不信任模型传入的授权参数。

### 数据库能力默认只读

- 数据库连接以 Profile 管理，凭据只保存引用，不进入前端目录或 Git。
- Skill、用户和自动化任务都按 Profile / Database / Schema / Table 明确授权。
- SQL 守卫拒绝写入、DDL、多语句、未授权表和非 Query 工具；自动化额外限制单次累计读取 10,000 行。
- 授权撤销或 Profile 删除后，相关自动化会暂停，不能沿用创建时的旧权限继续执行。

### 生产可观测而不是只看日志

- 对话、立即自动化和定时自动化使用同一套 Run 元数据和错误分类。
- 本地 SQLite 保存 Run 摘要、告警状态和监控设置；完整调用树可按需从 LangSmith 回读。
- 凭据字段、手机号、身份证号和邮箱在 Trace 上传前脱敏，外部追踪只接收 HMAC 匿名用户 ID。
- Trace 队列、Cloud 或监控库失败均 fail-open，不拖垮 Agent 主链路。

## 主要重构

| 原问题 | 重构结果 |
| --- | --- |
| `api_server.py` 同时承载运行、审批、分享等大量协议逻辑 | 抽出 `api_server_approval.py` 与 `api_server_share.py`，根入口负责路由和编排 |
| 业务系统发现逻辑集中、难以覆盖不同登录与 SPA 场景 | 拆分 common、auth、capture、inference、navigation 等发现模块 |
| 前端根组件承担审批队列和模型管理状态 | 抽出 `features/approval/useApprovalFlow.js` 与 `features/admin/useModelManagement.js` |
| 各入口错误文案和终态不一致 | 建立统一错误契约，明确 title、reason、impact、recovery 和 code |
| Cron 任务只有调度结果，没有稳定的 Web 追问上下文 | 每次执行绑定独立会话和 artifact 生命周期，支持记录级下载与清理 |

## 代码入口

```text
TL-Agent-app/
├─ agent/
│  └─ run_error_contract.py        # TL-Agent 统一运行错误契约
├─ gateway/
│  ├─ platforms/api_server.py      # Web API、Run 与管理接口总入口
│  ├─ platforms/api_server_*.py    # 审批、分享等拆分协议
│  ├─ kb_store.py                  # 文档入库、索引与混合检索
│  ├─ kb_embedding.py              # Embedding / Rerank 适配
│  ├─ automation_database.py       # 自动化数据库授权与绑定
│  ├─ db_scope_guard.py            # 表级只读 SQL 守卫
│  ├─ business_lab.py              # 业务系统实验场与调用编排
│  ├─ business_artifacts.py        # 用户隔离产物
│  ├─ mcp_command_management.py    # 命令 MCP 生命周期
│  └─ observability.py             # Run、告警与 Trace
├─ cron/                           # Hermes Cron 的 TL-Agent 任务扩展
├─ deploy/hermes-home/plugins/
│  ├─ kb-search/                   # 知识库工具插件
│  └─ business-systems/            # 业务系统插件与发现器
├─ tests/                          # 网关、插件、工具与自动化专项测试
└─ docs/releases/                  # 每次生产变更的事实记录
```

配套前端仓库 `TL-Agent-front` 的主要入口：

```text
src/
├─ App.vue                         # 用户工作台
├─ AdminApp.vue                    # 管理后台
├─ LabApp.vue                      # 业务系统实验场
├─ MonitoringAdmin.vue             # 监控管理
├─ ConversationSharePage.vue       # 只读分享页
├─ api/runsClient.js               # /v1 与 /api 客户端
├─ features/approval/              # 审批协议状态
└─ features/admin/                 # 管理模块状态
```

## 验证与生产实践

- RAG 建立了 5 个公开黄金集、250 条问题的隔离 RAGAS 基线，并保留生产库回归集。
- 数据库自动化专项测试曾覆盖授权子集、运行时绑定、SQL 守卫、累计行数、任务 API 和调度产物，共 `144 passed`。
- 对话分享、审批、业务系统发现、MCP 管理、监控与自动化均有对应的网关/插件专项测试。
- 前端每次发布执行 Vite 构建，哈希 JS/CSS/字体资源先发布，最后覆盖 `index.html`。
- 生产改动按任务记录在 `docs/releases/YYYY-MM-DD-*.md`，当前事实入口为 [`docs/releases/WORK.md`](docs/releases/WORK.md)。

以上数字来自仓库 release 记录，代表对应版本的专项验证结果，不等同于当前全量测试覆盖率。

## 本地开发

### 后端

生产基线使用 Linux x86_64 与 Python 3.11。先安装 [uv](https://docs.astral.sh/uv/)，再执行：

```bash
uv venv venv --python 3.11
uv pip install --python venv/bin/python -e '.[all,messaging]'
```

TL-Agent 的 RAG、文档解析和数据库守卫还需要生产锁定的扩展依赖：

```bash
uv pip install --python venv/bin/python \
  sqlglot==30.12.0 sqlite-vec==0.1.9 numpy==2.4.6 \
  lxml==6.1.1 pypdf==6.14.2 python-docx==1.2.0 openpyxl==3.1.5
```

准备独立的 `HERMES_HOME` 和凭据后启动 Gateway：

```bash
export HERMES_HOME="$PWD/.hermes"
venv/bin/hermes gateway run
```

`.env`、`.hermes`、API Key、数据库凭据、Session、知识库文件和用户数据均不进入 Git。

### 前端

前端位于配套的 `TL-Agent-front` 仓库，要求 Node.js 22 与 npm 10：

```bash
npm ci
npm run dev        # 用户端
npm run dev:admin  # 管理端
npm run build      # 生产构建
```

开发代理或生产 Nginx 负责向后端注入 Bearer Key；浏览器只携带用户会话身份，不保存后端 API Key。

## 安全边界

- Web 管理端只允许维护文本型 Skill；可执行插件和命令型 MCP 走受控运维流程。
- 所有文件名、分类目录和 artifact 路径均需要经过路径遍历与归属校验。
- 数据库查询同时受连接、库/Schema、表、SQL 类型和结果行数约束。
- 管理接口在后端再次校验管理员身份，不能依赖前端隐藏按钮。
- 运行配置和用户数据通过 Gitee 之外的受控备份恢复，不与源码混存。

## 文档

- [`docs/releases/WORK.md`](docs/releases/WORK.md)：当前生产基线、模块状态和近期任务入口。
- [`docs/releases/CODING_CONVENTIONS.zh-CN.md`](docs/releases/CODING_CONVENTIONS.zh-CN.md)：上游约束与 TL-Agent 本地开发约定。
- [`docs/releases/`](docs/releases/)：按任务保存的代码、API、测试、部署与限制记录。
- [`CONTRIBUTING.md`](CONTRIBUTING.md) 与 [`AGENTS.md`](AGENTS.md)：Hermes 上游贡献与架构原则。

## 上游与许可证

TL-Agent 保留并使用 [Hermes Agent](https://github.com/NousResearch/hermes-agent) 的大量上游代码。Hermes Agent 由 Nous Research 开源，原始版权和贡献归原作者及贡献者所有。

本仓库继续遵循 [`LICENSE`](LICENSE) 中的 MIT License。使用、分发或继续开发时，请保留原许可证和版权声明。
