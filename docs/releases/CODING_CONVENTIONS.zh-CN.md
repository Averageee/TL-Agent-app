# Hermes 二次开发 · 代码规范

> 本文档把 **Hermes 上游成文规范** + **我们这套二次开发的本地约定** 提炼到一处，供改代码时对齐。
> 每条都标注来源与"强制/约定"性质——**强制** = 有工具/CI 卡住；**约定** = 成文文档要求；**本地** = 我们自己的做法。
>
> 权威来源（改之前请优先看原文，本文档只是索引+提炼）：
> - `hermes-agent-main/CONTRIBUTING.md` — 人类贡献者指南
> - `hermes-agent-main/AGENTS.md`（1369 行）— **专给 AI 编码助手的开发指南**，最该读
> - `hermes-agent-main/pyproject.toml` — ruff / ty / pytest 的实际配置（唯一被强制的部分）

---

## ⭐ 铁律卡：每次改动只需记住这 6 条

**这一屏就是日常全部负担。下面 §0 起的所有内容都是「按场景查阅」的参考，平时不用通读。**

1. **向周边代码看齐** —— 镜像现有模式 / 命名 / 注释密度，不自创风格。
2. **外科手术式** —— 一次只做一件事；不顺手重构；不接没经 E2E 验证的死代码。
3. **`encoding="utf-8"` + `get_hermes_home()`** —— 文件 I/O 必带 encoding；路径走 `get_hermes_home()`，绝不硬编码 `~/.hermes`。
4. **安全反射** —— 不记密钥；catch 具体异常；拼路径挡 `..` / 绝对路径。
5. **改前先验证前提** —— 别把"刻意设计"当 bug；指不出 bug 在哪一行就先别改（`git log -p -S`）。
6. **加能力先复用/扩展** —— 别新建核心工具、别为"非密钥配置"加 `HERMES_*` 环境变量。

> 部署照旧：文件统一进 `/usr/local/lib/agent-deploy` → `py_compile` → 备份 → `restart` → 验证（失败回滚）；禁止使用 `/root` 作为部署中转目录。
> 这 6 条做到，代码就已经是"Hermes 源码质量"。其余章节只在**碰到对应领域时**翻（写技能→§7、碰进程/路径→§6、加配置→§4）。

---
<!-- ════════ 以下为按场景查阅的参考，平时不用通读 ════════ -->

## 0. 一句话总纲

Hermes 的设计哲学：**「边缘扩张、腰部收紧」**（expansive at the edges, conservative at the waist）。
产品面（平台/渠道/模型/前端功能）鼓励大胆加；但**核心 agent + 模型工具 schema** 每加一点都在每次 API 调用上付费，所以极度克制。我们二次开发几乎全在「边缘」（gateway 端点、技能、前端），但凡要碰核心，先爬「足迹阶梯」（见 §3）。

---

## 0.5 适用度速查 ⭐（先看这个）

> **我们的目标 = 让代码达到 Hermes 源码本身的质量水准（正确、安全、克制、有疤痕意识），而不是给团队叠一套流程开销。**
> 所以下面分三层。**只有「必守」是我们的硬规矩**；上游那些为"公开库协作"存在的流程一律不引入——那才是"一大堆东西"。

| 层级 | 含义 | 包含哪些节 |
|---|---|---|
| ✅ **必守** | 决定代码质量本身，达到这层就达到了"类似 Hermes 源码"的效果 | §1（至少 ruff encoding）、§2 风格、§3 架构/足迹阶梯/先验证前提、§4 config vs .env、§5 安全、§6 跨平台（仅限会进核心/上游的代码）、§7 技能 HARDLINE（建技能时）、§8 工具自注册、§10 已知陷阱、§11 本地约定 |
| 🟡 **取其神** | 普适好习惯，但**按价值投入、不强求全覆盖** | 测试哲学（测契约不测快照、E2E 不靠 mock）——**只给"错了很贵且静默"的代码写**（安全边界、存储），不全量铺测试 |
| ⬜ **可跳过** | 上游"开源库维护"开销，**不服务我们目标，不引入** | §9 的 PR 流程/分支命名/squash 注意；Conventional Commits 格式；依赖版本上界政策（除非真的加依赖）；贡献者署名；run_tests.sh 全量测试套件 |

一句话：**写得像 Hermes 核心代码（必守 §1–§8、§10–§11），但不背 Hermes 的协作流程包袱（§9 那类跳过）。**

---

## 1. 被强制的部分（有工具卡，必须过）

来源：`pyproject.toml` + `scripts/`。**这是唯一会真的拦你的规则集**，其余都是约定。

| 工具 | 配置 | 实际强制什么 |
|---|---|---|
| **ruff** `0.15.10`（preview） | `[tool.ruff.lint] select=["PLW1514"]` | **只一条**：所有 `open()` / `read_text()` / `write_text()` 文本模式**必须显式写 `encoding=`**（否则 Windows 用系统 locale=cp1252，悄悄损坏非 ASCII）。`tests/ skills/ optional-skills/ plugins/` 豁免此条。 |
| **ty**（Astral 类型检查） | env `python 3.13`；`unknown-argument=warn`、`redundant-cast=ignore` | 类型检查，大部分规则宽松 |
| **pytest** | `testpaths=tests`、`-m 'not integration'`、`--timeout=30 --timeout-method=thread` | 默认跳过 integration（需外部服务）；每测 30s 硬超时 |
| **check-windows-footguns.py** | `scripts/check-windows-footguns.py`（CI 每 PR 跑） | grep 式扫 Windows 不安全写法 |

**跑测试用 `scripts/run_tests.sh`**（与 CI 一致：hermetic env + 4 xdist worker + subprocess-per-test 隔离），不要直接 `pytest`。

> ⚠️ **我们的 gap**：当前部署只跑 `py_compile`（语法），**没跑 ruff/ty/pytest**。
> 建议把 `ruff check`（至少 PLW1514）加进部署校验——很便宜。我这次写的 `api_server.py` 全部文件 I/O 都带了 `encoding="utf-8"`（因为照抄了周边写法），恰好满足。

---

## 2. Python 代码风格（来源：CONTRIBUTING.md §Code Style）

- **PEP 8**，但**不强制行长**（"practical exceptions"）。
- **注释只解释"非显然的意图/取舍/API 怪癖"**，不要复述代码在干嘛。`# 自增计数器` 这种零价值注释会被打回。
- **错误处理**：catch **具体**异常；用 `logger.warning()`/`logger.error()`；**意料外的错误带 `exc_info=True`**（让 stack trace 进日志）。围绕工具执行要 catch 宽异常，避免单点失败拖垮 agent loop（CONTRIBUTING §Security）。
- **永不假设 Unix**（见 §6 跨平台）。

---

## 3. 架构原则 · 足迹阶梯（来源：AGENTS.md §Footprint Ladder + §What we don't want）

加新能力时，**选能正确解决问题的「最省足迹」那一档**（越上越省）：

1. **扩展现有代码** — 零新增面（首选）
2. **CLI 命令 + 技能** — agent 跑 `hermes <子命令>` + 技能引导，零模型工具足迹（订阅/定时/服务配置的默认选择）
3. **服务门控工具（`check_fn`）** — 需结构化参数且仅在前置条件配好时出现
4. **插件** — 第三方/小众，落 `~/.hermes/plugins/`，运行时发现
5. **MCP server（进 catalog）** — 真需要是工具但非核心基础
6. **新建核心工具** — 仅当能力是根本性、几乎人人要、且 terminal+file/MCP 都够不着（**最后手段**，每个工具每次 API 调用都付费）

**明确不要的**（写得再好也会被拒）：
- ❌ **为非密钥配置新增 `HERMES_*` 环境变量**（见 §4）
- ❌ terminal+file 或技能已能做时，新建核心工具
- ❌ 投机性基础设施（没有具体消费者的 hook/回调/扩展点）
- ❌ **变更检测式测试**（冻结当前值：模型清单/配置版本号/枚举计数）——要测**不变式/契约**
- ❌ **没经 E2E 验证就接进活路径的死代码**
- ❌ 插件碰核心文件

**两条贯穿原则**：
- **扩展而非重复**——加模块前先查现有基础设施是否已覆盖。
- **先验证前提再动手**——很多"修复"建立在对现有机制的错误心智模型上，或把"刻意设计"当成"缺陷"。改之前 `git log -p -S "<符号>"` 看原始意图；指不出 bug 在哪一行就别改。

---

## 4. 配置：config.yaml vs .env（来源：AGENTS.md §Adding Configuration）⚠️ 高频踩坑

**铁律：`.env` 只放密钥（API key / token / 密码）。所有行为配置（超时/阈值/开关/路径/显示偏好）进 `config.yaml`。**

- 加 `config.yaml` 选项 → 加进 `hermes_cli/config.py` 的 `DEFAULT_CONFIG`（仅在要迁移旧结构时才 bump `_config_version`；加新键靠 deep-merge 自动处理，不用 bump）。
- 加 `.env` 变量 → 加进 `OPTIONAL_ENV_VARS`（带 description/prompt/url/password/category 元数据），**仅限密钥**。
- 内部代码若需 env 镜像做兼容，**从 config.yaml 桥接到 env**，但面向用户的文档指向 config.yaml。
- **三套 config loader**（加键时务必确认走对了，否则 CLI 看得到 gateway 看不到）：
  - `load_cli_config()` — CLI 模式
  - `load_config()` — `hermes tools`/`setup`/多数子命令
  - **直接读裸 YAML** — **gateway 运行时**（`gateway/run.py` + `gateway/config.py`）← **我们改的就是这条**

> ⚠️ **我们的已知偏差**：`HERMES_WEB_ADMINS`（管理员工号白名单）是个 `HERMES_*` env 变量、且不是严格意义的密钥——按上游规则它该进 `config.yaml`（如 `security.web_admins`）。它是上一阶段引入的、属访问控制（半敏感）边界情况。**值得后续挪进 config.yaml**，与上游对齐。同理 config 缓存 mtime-keyed → 改 config.yaml 即时生效、无需重启，这点我们一直在用。

---

## 5. 安全（来源：CONTRIBUTING.md §Security）

- **shell 注入**：把用户输入拼进 shell 命令前，必 `shlex.quote()`。
- **路径访问控制**：检查前先 `os.path.realpath()` 解析软链（防 symlink 绕过 deny list）。
- **不记密钥**：API key/token/密码绝不进日志输出。
- **工具执行外层 catch 宽异常**：单个工具失败不能崩 agent loop。
- **路径遍历**：技能/文件名拼路径要挡 `..`、绝对路径、Windows 盘符——参考 `tools/skills_tool.py::_skill_lookup_path_error` 和 `tools/path_security.py`。
- 既有防线：危险命令检测（`tools/approval.py`）、cron 注入扫描（`tools/cronjob_tools.py`）、写 deny list（`~/.ssh/authorized_keys`、`/etc/shadow`）、execute_code 剥离密钥沙箱、Docker 全能力 drop。
- **削弱安全的改动（放开审批、扩大权限）必须先拿用户明确授权**（本地教训，见 [[server-deployment-state]]）。

---

## 6. 跨平台（来源：CONTRIBUTING.md §Cross-Platform，共 16 条）

Hermes 跑在 Linux/macOS/原生 Windows/WSL2。**核心代码任何路径都要假设可能跑在任意平台**。最常咬人的几条：

- **永不用 `os.kill(pid, 0)` 探活**——Windows 上它会广播 Ctrl+C 杀掉整个控制台进程组。用 `psutil.pid_exists(pid)`。
- 调外部命令前 `shutil.which()`——`ps/kill/grep/awk/wmic` 在 Windows 上不存在或被移除。
- **文件 I/O 必带 `encoding=`**（=§1 那条强制规则）；读可能被 Windows GUI 编辑器碰过的文件用 `utf-8-sig`（BOM）；`.env` 可能是 `cp1252`。
- 用 `pathlib.Path`，别字符串拼 `/`。
- `termios/fcntl/os.setsid/os.fork/SIGKILL/SIGHUP...` 是 Unix-only，要 `getattr`/平台判断/catch `ImportError,NotImplementedError`。
- 杀进程树用 `psutil`（跨平台），别 `os.killpg`。
- 改 `install.sh` 必同步改 `install.ps1`。
- PR 前跑 `scripts/check-windows-footguns.py`。

> 注：**我们的服务器是 Linux-only 生产环境**，运维脚本不必跨平台；但**凡是会进 Hermes 核心/可能上游的代码**仍须守这套。我们网页建的技能写盘走 `get_hermes_home()`、文件 I/O 带 encoding，已合规。

---

## 7. 技能编写（来源：CONTRIBUTING.md + AGENTS.md §Skill authoring standards (HARDLINE)）

**直接关系我们"网页建文本 SOP 技能"功能——管理员写的技能最好也守这套，否则风格会和官方技能不一致。**

磁盘结构：`skills/<分类>/<名>/SKILL.md`（必需）+ 可选 `scripts/`、`references/`、`templates/`。

HARDLINE（官方对每个新技能强制，reviewer 会因违反打回）：
1. **`description` ≤ 60 字符、一句话、句号结尾、无营销词**（"powerful/comprehensive/seamless" 之类）、不要重复技能名。
2. **prose 里引用工具用 Hermes 原生工具名**（`` `terminal` ``/`` `web_extract` ``/`` `read_file` `` 等），**别提 `grep`/`cat`/`curl` 这类壳工具**（agent 已包装）。
3. **`platforms:` 按脚本实际 import 审计**——用了 POSIX-only 原语就声明平台，默认先修成跨平台。
4. **`author` 先署人类贡献者**，"Hermes Agent" 是次要协作者。
5. **正文用现代章节序**：标题 → 2-3 句意图（做什么/不做什么）→ `## When to Use` → `## Prerequisites` → `## How to Run` → `## Quick Reference` → `## Procedure` → `## Pitfalls` → `## Verification`。复杂技能 ~200 行、简单 ~100 行。
6. **脚本进 `scripts/`、参考进 `references/`、模板进 `templates/`**——别让模型每次内联写解析器。
7. **测试在 `tests/skills/test_<skill>_skill.py`**，仅用 stdlib+pytest+mock，无真实网络。
8. `.env.example` 改动隔离在独立块。

> 我们网页建的技能目前打 `metadata.hermes.web_managed: true` 标记（用于保护内置技能不被网页删）。**建议在管理端表单里也引导管理员遵循"≤60字描述 + 章节序"**，让自建技能和官方技能质量一致。

---

## 8. 工具自注册模式（来源：CONTRIBUTING.md §Adding a New Tool）

每个 `tools/*.py` 在 import 时调 `registry.register(...)`，**schema/handler/注册三者同文件就近放**。`discover_builtin_tools()` 自动发现，**无需手动维护 import 清单**。但仍要把工具名加进 `toolsets.py` 的对应清单，否则注册了也不暴露给 agent。依赖链：`registry.py`（无依赖）← `tools/*.py` ← `model_tools.py` ← `run_agent.py/cli.py`。

工具 schema 描述里**别硬编码别的 toolset 的工具名**（那些工具可能不可用，会诱导模型幻觉调用）；需要交叉引用就在 `model_tools.py::get_tool_definitions()` 动态加。

---

## 9. 提交 / PR（来源：CONTRIBUTING.md §PR Process）

- **分支名**：`fix/`、`feat/`、`docs/`、`test/`、`refactor/`。
- **Conventional Commits**：`<type>(<scope>): <desc>`，type ∈ fix/feat/docs/test/refactor/chore，scope ∈ `cli/gateway/tools/skills/agent/install/security...`。
  例：`feat(gateway): add per-user skill install endpoint`。
- **一个 PR 一件逻辑事**，别混 bugfix+重构+新功能。
- **依赖钉版**：PyPI 必 `>=floor,<next_major`；git URL 用完整 commit SHA；CI-only 用 `==`。无上界的 `>=X.Y.Z` 会被拒。

> 注：**我们是直接覆盖部署、非 git/PR 流程**，所以分支名/squash 那套对我们不直接适用；但若哪天要把改动上游回 Hermes，按上述来。我们自己的"提交粒度=一次部署一件事 + 留 `.bak.<时间戳>`"是本地等价纪律。

---

## 10. 已知陷阱（来源：AGENTS.md §Known Pitfalls，挑与我们相关的）

- **别硬编码 `~/.hermes` 路径**——用 `get_hermes_home()`（代码）/`display_hermes_home()`（给用户看的日志）。硬编码会破坏 profiles（每 profile 有自己的 HERMES_HOME）。← 我们的 `web_user_skills.json`、技能写盘都走了 `get_hermes_home()`，合规。
- **死代码不经 E2E 不接进活路径**——接之前用真实 import 对 temp HERMES_HOME 跑真链路。
- **测试别写 `~/.hermes/`**——`tests/conftest.py` 的 `_isolate_hermes_home` autouse fixture 会重定向到 temp。
- **gateway 有两道消息守卫**（base adapter 的 `_pending_messages` + runner 的控制命令拦截），任何要在 agent 运行中触达 runner 的新命令两道都要绕过。
- **prompt 缓存不能破**：保持严格消息角色交替、system prompt 在一段对话生命周期内字节稳定、临时注入不落库不落日志。

---

## 11. 我们二次开发的本地约定（本地，非 Hermes 上游）

### 11.1 后端 gateway 端点（`gateway/platforms/api_server.py`）
新端点**镜像现有 handler 模式**（照抄 `_handle_save_web_catalog`/`_require_admin`/`_handle_add_mcp_server`）：
1. `_check_auth(request)` → 2. `_parse_session_key_header` → 3.（写操作）`_require_admin` 或 `_web_conv_user(key)` 校验工号 → 4. `_read_json_body` → 5. 校验 → 6. **原子写**（`tmp = path.with_suffix(".json.tmp")` → `write_text(encoding="utf-8")` → `tmp.replace(path)`）→ 7. `logger.info` → 8. 返回 `web.json_response`，错误用 `_openai_error(msg, code=...)`。
- 全局数据存 `{HERMES_HOME}/*.json`（catalog、mcp）；**按工号隔离的存 `{工号: ...}` 单文件、只读写调用者自己那格**（工号取自 header，不可写他人）。
- 工号格式校验：`^[A-Za-z0-9_-]{1,64}$`（`_web_conv_user`）。

### 11.2 安全边界（本地核心原则，[[skills-module]]/[[experts-module]]）
**「代码 vs 非代码」**：url 型 MCP、文本 SOP 技能 → 可走网页（管理员）；**command 型 MCP、自写插件（Python 代码）→ 绝不走网页**（=网关 RCE），由运维放服务器 + reload。网页只能新增/列出/删"非代码"资源，且删改只认自己打的标记（如技能的 `web_managed`），绝不碰内置/打包资源。

### 11.3 部署纪律（[[server-deployment-state]]）
**服务器部署控制目录唯一允许使用 `/usr/local/lib/agent-deploy`。** gateway 的 systemd `WorkingDirectory` 固定为该目录；临时上传文件放 `staging/<日期>/`，回滚文件放 `backups/`，运维脚本放 `bin/`。禁止把 `*.new.py`、wheel、临时测试或备份散落到 `/root`、`/tmp` 或正式源码目录。

标准流程：本地改 → 上传到 `/usr/local/lib/agent-deploy/staging/<日期>/` → 使用 `/usr/local/lib/hermes-agent/venv/bin/python -m py_compile` 校验 → 备份到 `/usr/local/lib/agent-deploy/backups/` → 覆盖正式代码 `/usr/local/lib/hermes-agent/` → `systemctl restart hermes-gateway` → `is-active`、监听端口、关键接口验证（失败立即回滚）。合并成尽量少的 ssh 连接（sshd MaxStartups 限流）。`/root/.hermes` 仅保留 Hermes 运行配置和凭据，不作为部署工作区。**削弱安全/改生产 config 的动作要先拿用户明确授权**。

### 11.4 前端（`prototype-front-2`，是我们的 Vue 代码，非 Hermes）
> ⚠️ **此仓库无 eslint/prettier/任何 lint 配置**——以下纯属"向现有代码看齐"的 de-facto 约定，无工具强制。
> Hermes 的 `## TypeScript Style`（nanostores/React）是给 desktop/TUI/website 的，**不适用于我们的 Vue 前端**。
- Vue 3 `<script setup>`；状态用 `ref`/`computed`；按工号隔离的数据登录/登出时清空，防跨工号串。
- API 调用集中在 `src/api/runsClient.js`，函数名 `fetchXxx`/`saveXxx`；归一化集中在 `src/catalogStore.js`，函数名 `normalizeXxx`/`composeXxx`。
- 不持有 API key——靠 vite proxy（dev）/nginx（生产）注入 Bearer；前端只发 `X-Hermes-Session-Key`（=工号）。
- 注释用中文、密度跟周边一致；命名 camelCase。
- CSS：技能页等是 hardcoded-light 设计（无 dark 覆盖），新样式沿用同约定与 `.skill-*` 命名。
- 改完用 `npm run build` 验证（`main.js` 静态 import 了 App+Admin，一次 build 同时校验用户端和管理端）。

---

## 12. 我这次（技能模块）的合规自评（诚实）

| 方面 | 状态 |
|---|---|
| 文件 I/O 带 encoding（ruff PLW1514） | ✅ 全部 `encoding="utf-8"` |
| 不硬编码 `~/.hermes`（用 `get_hermes_home`） | ✅ |
| 镜像现有 handler 模式 + 原子写 | ✅ |
| 安全：路径遍历校验、admin 白名单、不记密钥、`web_managed` 保护内置 | ✅ |
| 足迹阶梯：复用 `/v1/runs` 管线、不碰核心引擎、MCP 走 catalog | ✅（守住"腰部收紧"） |
| 跑 ruff/ty/pytest | ❌ 只跑了 `py_compile`（建议补 ruff） |
| 死代码 | ⚠️ 留了几处无用 import/computed（`normalizeSkill`/`skillColors`/`selectedSkillObjects`）——按项目实际启用规则不算违规，但更严标准会清掉 |
| `HERMES_WEB_ADMINS` env（非密钥配置） | ⚠️ 技术上违反"非密钥配置进 config.yaml"，属继承的历史边界情况，建议后续挪 config |

---

_本文档由对 `CONTRIBUTING.md` / `AGENTS.md` / `pyproject.toml` 的通读提炼而成；如与原文冲突，以原文为准。_
