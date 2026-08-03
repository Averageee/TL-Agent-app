# 工作总结：Hermes-2 后端 + prototype-front-2 前端联调与功能建设

## 2026-08-03：定时任务审批上下文隔离（✅ 已部署）

- 审批系统新增进程内隔离的 cron `ContextVar`，`run_job()` 在主执行段绑定并于 `finally` 恢复；上下文随 worker 传播，但不会污染同进程的网页 API Run。
- 严格删除 `HERMES_CRON_SESSION` 环境变量兼容；旧变量单独存在时不再具有 cron 身份，也不能覆盖明确的 `platform=api_server` 上下文。
- 危险命令、组合 guard 和 `execute_code` 统一使用新 cron 身份；新增成功/异常清理、旧变量失效、cron/API 并发及 API 人工审批事件回归测试，并修正审批专项测试的固定 session 拒绝状态隔离。
- 本地 `py_compile` 通过；生产 `py_compile` 与相关专项测试 `163 passed`。扩大测试发现的 4 个剩余失败属于既有定时会话化 mock、tick 并发和 WhatsApp Cloud 路由差异，不涉及本次审批上下文路径。
- 后端源码、测试和文档已部署，gateway 重启一次，nginx 未修改或 reload；最终两服务 active，首页/health/auth 为 `200/200/401`，新进程无持续错误。
- 未修改非 Git 配置、凭据或用户数据，不产生 backup；未执行 commit/push。
- 详见 `docs/releases/2026-08-03-定时任务审批上下文隔离-v1.zh-CN.md`。

## 2026-08-03：单次审批生产复测与审批绕过定位

- 复核 `BUG-QA-002` 的“仅本次允许后再次出现审批”：当前协议中 `once` 只授权当前一个工具调用，不缓存到同一 Run 的下一次独立调用。隔离实测第一次调用在 `once` 后只产生 1 个 `approval_id` 且正常返回；第二次独立调用产生新的 `approval_id`，而 `session` 选择下连续两次调用只产生 1 个审批。前端运行时实测相同 `approval_id` 连续投递只入队一次，完成后再被 SSE/状态轮询重放也不会重新弹出。现有 QA 记录未保留两次 `approval_id` 和工具调用 ID，不能据此确认是同一次调用重复弹窗。
- 生产普通用户 `u1001` 使用 GLM-5.2 多次严格触发单个 `execute_code`；最新一次只产生工具调用 `call_bebb77d0bdbc4b2d9eebcefa`，工具成功且 Run 返回最终回答，但 `approvals.mode=manual` 下从未出现第一次审批。独立 `terminal` 用例确认该工具未挂载，模型未执行命令；此前无损命令用例被模型改用一次 `execute_code` 后同样直接完成。默认 `deepseek-v4-pro` 在工具调用前因 Provider `402 Insufficient Balance` 失败，不计入审批结果。
- 已确认 gateway 实际运行 `/data/project/ai/app` 当前源码，未启用 `HERMES_YOLO_MODE`、`HERMES_GATEWAY_SESSION` 或 `HERMES_EXEC_ASK` 启动环境。根因定位为 gateway 内置 cron ticker 与网页 API 共用同一 Python 进程：`cron.scheduler.run_job()` 执行 `os.environ["HERMES_CRON_SESSION"] = "1"` 后从不恢复；首个定时任务运行后，该进程内所有网页 Run 都被审批 guard 优先误判为 cron。当前 `approvals.cron_mode=approve`，因此 `execute_code` 直接放行且不产生审批事件。最小复现确认即使 `platform=api_server` 上下文完整，只要残留该全局变量，`_is_gateway_approval_context()` 仍返回 `False`、guard 返回 approved。该审批绕过优先级高于原“重复审批”记录。
- 生产审批专项测试执行 50 项：47 通过、3 失败；失败来自 `test_execute_code_approval_cluster.py` 的固定 session key 未清理前序 `execute_code` 拒绝状态，后续 timeout、missing-notify 和 smart-mode 用例读到 `previously_denied`，属于测试隔离缺陷，不是本次真实浏览器链路的直接证据。随后单独执行 one-shot、session、无 ACK 等待、并发审批精确 ID 和 ACK 精确匹配 5 个关键用例，结果 `5 passed`。
- 测试前对本次会触及的 Session、响应库、登录会话库和 `u1001` 会话索引建立非 Git backup：`/usr/local/lib/agent-deploy/backups/approval-once-e2e-20260803_104815`，目录权限 0700、文件权限 0600。
- 已精确清理本次两轮诊断产生的 3 个测试 Session、15 条消息和 5 个 Run 投影；无损命令目标仍不存在，未改生产配置、凭据或其他用户数据。
- 本次只做生产诊断和同步本条 `WORK.md` 记录；未修改前后端代码，未构建、未部署、未重启 gateway、未 reload nginx，未执行 commit/push。

## 2026-07-31：定时任务会话化与自动化页面重构（✅ 已部署）

- 同一定时任务的定时执行、立即运行和后续人工追问统一追加到稳定 Session `cron_<job_id>`；SessionDB 只记录用户配置提示词，不展示内部 cron 指令。
- 新增归属校验后的任务会话物化接口，首次执行完成后可从详情“继续追问”进入同一对话；删除任务同步清理 Session 和前台会话索引，旧 Markdown 记录保持只读且不迁移。
- 自动化首页只保留“我的定时任务”行式列表；模板移入两步新建弹窗，详情改为桌面右侧抽屉和移动端全屏详情。
- 自动化配置的频率选择器增加绿色勾选、边框和 `aria-pressed`，执行时间、执行日期、下次执行改为分层布局；星期按钮在手机端两列换行，相关控件均不小于 44px。
- 修复从任务详情点击“编辑”后详情抽屉未关闭、与编辑弹窗重叠的问题；计划解析成功后先关闭详情，编辑弹窗保持唯一模态层，关闭后回到任务列表。
- 本地 `py_compile` 与最新前端构建通过（627 模块）；生产专项测试 `63 passed`，最新资源为 `index-BIZPAL3z.js`、`index-B0Em6YUN.css` 和 `answerChartRuntime-CvBwvmlO.js`。
- 生产浏览器验证列表、详情、两步创建、1440px/375px/667×375 响应式和 44px 操作高度，无横向溢出或控制台错误；未保存、删除或立即运行真实任务。
- 频率视觉修正后再次验证三档频率与星期按钮的选中/取消标识、44px 控件高度及 1440px/375px/667×375 布局；无横向溢出或控制台 warning/error，截图接口仍超时，改用 DOM 和实际计算样式验收。
- 生产浏览器复现“国内日报详情 → 编辑”，确认详情遮罩关闭后仅保留一个编辑 dialog，关闭编辑后回到列表；未保存真实任务，无横向溢出或控制台 warning/error。
- 前后端源码、测试、文档和前端资源已部署，gateway 重启一次，nginx 未修改或 reload；最终两服务 active，首页/health/auth 为 200/200/401，新资源 200 且 MIME 正确，新进程无 error。
- 未修改非 Git 配置、凭据或用户数据，不产生 backup；未执行 commit/push。
- 详见前后端 `docs/releases/2026-07-31-定时任务会话化-v1.zh-CN.md`。

## 2026-07-31：生产全量测试执行与用例回填

- 按生产测试表执行并回填 114 条用例：55 通过、7 失败、1 阻塞、51 未执行或跳过；结果文件为 `TL-Agent-production-QA-20260731.xlsx`。
- 失败项为：新会话上下文泄露、单次审批重复触发、拒绝审批后重新等待、TXT 附件服务端读取失败、重复业务系统 ID 状态码契约不符、损坏 PDF 返回 500、375/768px 响应式布局异常；分别记录为 `BUG-QA-001` 至 `BUG-QA-007`。
- 未执行范围包括 30 条以上消息历史、已过期 HTML 站内预览契约、按要求跳过的 Qwen 2.5 主观对比，以及缺少隔离故障注入/重启/负载环境、专用专家团队、外部数据库、业务系统、无效模型、embedding/rerank 和 SSRF 环境的项目。
- 已验证鉴权和双 Cookie 隔离、跨用户会话/Run/Artifact/审批隔离、停止与恢复、Markdown XSS/ECharts、Skill 安装和版本回滚、自动化、分享导出、反馈、PDF/DOCX/XLSX 知识库链路、用户生命周期及低并发 API 基线；临时用户、任务、技能、分享和知识库已清理。
- 修改运行期非 Git 数据前建立 `/usr/local/lib/agent-deploy/backups/production-qa-20260731-20260731_125855`，目录权限 0700，备份文件权限 0600；仅包含本次涉及的用户、自动化、反馈、技能安装和知识库运行数据。
- 本次未修改前后端代码和运行配置，未构建、未部署、未重启 gateway、未 reload nginx；仅同步本条 `WORK.md` 未提交记录并清理精确匹配的 QA 临时数据。
- 全部代码和文档保持未提交，未执行 commit/push。

## 2026-07-31：对话分享独立选择与高亮（✅ 已部署）

- 分享模式由整轮选择拆为问题、回答两个独立选择项；选中项分别显示蓝色描边和投影，底栏按“项”计数，默认选中最后一轮的两个项目。
- 追加修复浅色主题消息阴影覆盖选中态的问题：主题层显式保留更清晰的蓝色描边与投影，助手选中项增加白色承载面。
- 选中效果进一步收敛为勾选图标、2px 选择环、淡蓝承载面和轻量阴影，复选框扩展到 44px 等效点击范围，并补齐键盘焦点与减少动态效果支持；最新前端资源为 `index-_zdsKYz3.js` / `index-CgxSctg6.css`。
- 按参考图将最终选中态改为左侧黑色勾选框与整行中性浅灰背景，问题右对齐、回答保留正文布局，移除蓝色描边和光晕；最终前端资源为 `index-2lY0eEFe.js` / `index-K6rdjKCM.css`。
- 分享协议新增 `turn_selections` 与 `include_question` / `include_answer`，旧 `turn_indexes` 和 schema v1 快照保持兼容；仅选问题不会公开回答或文件，仅选回答不会公开问题。
- 生产 `py_compile` 与分享专项测试通过（`5 passed`）；本次唯一一次前端构建通过（627 个模块），资源为 `index-C6K-ipBE.js`、`index-BvoehRvU.css` 和 `answerChartRuntime-CvBwvmlO.js`。
- 前后端源码、测试、文档和前端产物已部署，gateway 重启一次，nginx 未修改或 reload；最终两服务 active，首页/health/auth 为 200/200/401，新资源 200 且 MIME 正确，新进程无错误。
- 生产浏览器加载新入口且无 warning/error；因无用户登录态，未执行登录后的选择与阴影实景点击。未产生非 Git backup，未执行 commit/push。
- 详见前后端 `docs/releases/2026-07-31-对话分享独立选择与高亮-v1.zh-CN.md`。

## 2026-07-31：工作面板产物文案（✅ 已部署）

- Agent 工作面板“生成文件”标题改为“产物”，空状态同步改为“本次对话暂无产物”；文件汇总、下载和接口行为不变。
- 本次唯一一次前端构建通过（627 个模块），资源为 `index-7-1Htz82.js`、`index-CPrEidWD.css` 和 `answerChartRuntime-CvBwvmlO.js`。
- 仅发布前端源码、release 文档和可重建产物；gateway 未重启，nginx 未修改或 reload，未产生非 Git backup，未执行 commit/push。
- 最终 gateway/nginx active，首页/health/auth 为 200/200/401，新 JS/CSS 为 200 且 MIME 正确；生产浏览器加载新入口且无 warning/error，因无登录态未执行工作面板实景点击。
- 详见前端 `docs/releases/2026-07-31-工作面板产物文案-v1.zh-CN.md`。

## 2026-07-30：知识库编辑弹窗视觉精修（✅ 已部署）

- 后台知识库编辑弹窗改为固定标题栏/操作栏和中部滚动表单，基础信息与索引检索分区展示；统一图标、边框、焦点、数值单位、模型入口和唯一主操作层级。
- 桌面弹窗稳定为最大 `760 × 720px`，移动端字段与操作按钮不小于 `44px`；保存逻辑、字段语义、知识库接口、文档数据和索引行为未修改。
- 差异检查与本任务唯一一次前端构建通过（627 个模块）；新资源为 `index-CxmjENsV.js`、`index-CPrEidWD.css` 和 `answerChartRuntime-CvBwvmlO.js`。
- 前端源码、文档和资源已部署；gateway 未重启，nginx 未修改或 reload。发布时 `dist/assets` 权限一度继承为 `0700`，已恢复 `0755`。
- 最终两服务 active，首页/health/auth 为 200/200/401，新资源 200 且 MIME 正确；生产浏览器在 1280px/375px 无横向溢出且无 warning/error。无管理员登录态，未验收登录后弹窗实景。
- 未修改非 Git 配置、凭据或用户数据，不产生 backup；未执行 commit/push。
- 详见前端 `docs/releases/2026-07-30-知识库编辑弹窗视觉精修-v1.zh-CN.md`。

## 2026-07-30：知识库卡片操作图标统一（✅ 已部署）

- 后台知识库卡片的编辑、文档管理、重建索引和删除操作统一为现有线性 SVG，移除 Unicode 字符与 PNG 混用；补齐一致按钮尺寸、危险色、键盘焦点、动态可访问名称和移动端 `44 × 44px` 触控面积。
- 差异检查与本任务唯一一次前端构建通过（627 个模块）；新资源为 `index-Bo6mkH_j.js`、`index-BDFlxjfM.css` 和 `answerChartRuntime-CvBwvmlO.js`。
- 前端源码、文档和资源已部署，gateway 未重启，nginx 未修改或 reload；最终两服务 active，首页/health/auth 为 200/200/401，新资源 200 且 MIME 正确，生产浏览器加载新入口、无横向溢出且无 warning/error。
- 当前无管理员登录态，未输入生产凭据，浏览器验收不包含登录后的知识库卡片实景；未修改非 Git 配置、凭据或用户数据，不产生 backup；未执行 commit/push。
- 详见前端 `docs/releases/2026-07-30-知识库卡片操作图标统一-v1.zh-CN.md`。

## 2026-07-30：后台技能目录刷新性能修复（✅ 已部署）

- `/v1/toolsets` 不再为 `vision` 配置状态解析真实 Provider，避免 OpenRouter 异常和 Nous 未认证时每次列表请求等待约 15 秒。
- 管理端初始化并行加载工具集与技能目录，工具集延迟不再阻塞技能卡片显示；技能目录仍保留独立失败状态。
- 后端语法与专项测试 `4 passed`、前端 SFC/template、差异检查和唯一一次前端构建通过；前后端已部署，gateway 重启一次，nginx 未修改或 reload。
- 最终 `/v1/toolsets` 从约 15.25 秒降至 0.251 秒，`/v1/skills` 为 0.236 秒；两服务 active，首页/health/auth 为 200/200/401，新资源 200 且 MIME 正确，浏览器加载新入口且无 warning/error。
- 未修改非 Git 配置、凭据或运行数据，不产生 backup；未执行 commit/push。
- 详见前后端 `docs/releases/2026-07-30-后台技能目录刷新性能修复-v1.zh-CN.md`。

## 2026-07-30：删除两个历史水务 Skill（✅ 已部署）

- 从生产 `HERMES_HOME` 删除无显式用户归属的“水监测数据分析”和“水厂数据导出”两个文件型 Skill；用户安装索引中无相关引用，未修改其他水务 Skill、个人业务工作流或历史记录。
- 删除前完整备份 4 个非 Git 文件到 `/usr/local/lib/agent-deploy/backups/remove-water-skills-20260730-110156`，备份目录及内容已限制为仅属主可访问。
- 本次仅变更运行时 Skill 数据和后端发布文档，无前端改动、构建、gateway 重启或 nginx reload；未执行 commit/push。
- 详见 `docs/releases/2026-07-30-删除历史水务Skill-v1.zh-CN.md`。

## 2026-07-30：后台用户自建技能管理（✅ 已部署）

- 技能管理新增“用户自建”一级领域，个人业务工作流不再落入“待分类”；按个人分类聚合，并以只读卡片显示归属姓名、工号和更新时间。
- 新增管理员专用 Workflow Skill 分页接口，支持姓名包含、工号前缀、分类筛选和 AND 语义，默认每页 24 条并按更新时间倒序；失败只影响用户自建领域。
- 用户停用或删除前永久清理其个人 Workflow Skill 和分类；停用保留公共 Skill 安装，删除账号时移除该用户安装记录。
- 本地语法、SFC/template 和差异检查通过；唯一一次前端构建通过（627 模块）；生产相关测试全部通过。
- 前后端源码、测试、运行时插件和资源已部署；资源为 `index-DTMqCqGn.js`、`index-etkRWeGq.css` 和 `answerChartRuntime-CvBwvmlO.js`，gateway 重启一次，nginx 未修改或 reload。
- 最终两服务 active，首页/health/auth 为 200/200/401，管理员 Workflow 未登录为 401，新 JS/CSS 为 200 且 MIME 正确；生产浏览器无横向溢出或控制台错误。
- 修复既有 `dist/assets` 目录 `0700` 导致 nginx 无法读取资源的问题；未修改非 Git 配置、凭据或现有用户 Workflow 数据，不产生 backup，未执行 commit/push。
- 详见前后端 `docs/releases/2026-07-30-后台用户自建技能管理-v1.zh-CN.md`。

## 2026-07-30：后台技能管理视觉精修（✅ 已部署）

- 技能管理筛选重组为一级领域、二级分类和搜索/来源三层，补充结果数；技能卡片保持 3/2/1 列并收紧至约 164px，完整保留名称、ID、摘要、领域、分类、来源和版本。
- 页面改为中性工作区，蓝/青/琥珀分别表达操作、自建和平台只读；移除卡片渐变及顶条，统一编辑/删除操作、焦点状态和分类弹窗视觉。
- 新增加载、失败保留旧数据、重试和筛选空态恢复；既有技能 API、分类映射、编辑器结构和权限未修改。
- Vue SFC/template 与差异检查通过；本任务唯一一次前端构建通过（627 模块），资源为 `index-Cpj_ExxR.js`、`index-dT5bpiPB.css` 和 `answerChartRuntime-CvBwvmlO.js`。
- 前端源码、文档和资源已部署；gateway 未重启，nginx 未修改或 reload。最终两服务 active，首页/health/auth 为 200/200/401，新 JS/CSS 为 200 且 MIME 正确。
- 当前浏览器无管理员登录态，未输入生产凭据，浏览器验收不包含登录后的技能卡片真实截图；未修改非 Git 配置或数据，不产生 backup，未执行 commit/push。
- 详见前端 `docs/releases/2026-07-30-后台技能管理视觉精修-v1.zh-CN.md`。

## 2026-07-30：前台知识库多选（✅ 已部署）

- 新任务聊天框支持连续选择、取消和清除多个知识库，按钮显示已选数量，输入框上方按库展示可移除标签。
- 新任务保留首个 `knowledgeBase` 对象兼容旧展示，同时保存完整 `knowledgeBases` 数组；专家/团绑定库与用户手选库继续合并去重后透传既有 `knowledge_bases` 接口。
- 后端代码、检索接口和全局混合召回/Top K 算法未修改；任务创建后，本对话知识库范围保持固定。
- 唯一一次前端构建通过（627 个模块）；新资源为 `index-BsBz4Uh_.js`、`index-BmiFy4cB.css` 和 `answerChartRuntime-CvBwvmlO.js`。
- 前端源码、文档和哈希资源已部署；gateway 未重启，nginx 未修改或 reload。最终两服务 active，首页/health/auth 为 200/200/401，新 JS/CSS 为 200 且 MIME 正确。
- 生产浏览器实际加载新资源，1280px 无横向溢出或控制台错误；因无生产登录态，未创建真实任务或执行登录后的多选点击。
- 未修改非 Git 配置、凭据或用户数据，不产生非 Git backup；代码和文档保持未提交，未执行 commit/push。
- 详见前端 `docs/releases/2026-07-30-前台知识库多选-v1.zh-CN.md`。

## 2026-07-29：自动化任务编辑（✅ 已部署）

- 自动化任务卡片新增编辑入口，复用创建表单修改名称、提示词、每日/星期、间隔、单次计划和生效日期范围；单次计划使用明确的北京时间日期时间并实时预览下次执行。
- 更新保留原 Job ID、运行历史、暂停状态和已经触发的运行快照；已完成的一次性任务不可编辑，单次/循环切换会同步归一化重复次数。
- 网页 PATCH 边界收紧为用户可见字段，继续执行工号隔离、提示词注入扫描、长度、日期和最小 30 分钟间隔校验。
- 本地 Python 语法检查与唯一一次前端构建通过（627 个模块）；生产 `py_compile` 和自动化任务 API 专项测试 `44 passed`。
- 前后端源码、测试和前端资源已部署；资源为 `index-D8cFrNG7.js`、`index-C_Al3oAN.css` 和 `answerChartRuntime-CvBwvmlO.js`，gateway 重启一次，nginx 未修改或 reload。
- 最终两服务 active，首页/health/auth 为 200/200/401，新资源 200 且 MIME 正确，新进程无错误；生产浏览器桌面/手机无横向溢出或控制台错误，因无登录态未修改真实任务。
- 未修改非 Git 配置、凭据或用户任务数据，不产生非 Git backup；代码和文档保持未提交，未执行 commit/push。
- 详见前后端 `docs/releases/2026-07-29-自动化任务编辑-v1.zh-CN.md`。

## 2026-07-29：前台后台运行与断线恢复（✅ 已部署）

- 任务切换、功能页切换、浏览器后台、进入 `/admin`、刷新或关闭页面后，服务端 Run 继续执行；前台返回时按持久化 `runId` 恢复，已完成直接显示服务端完整答案，不重新补播逐字动画。
- 终态 Run 的最小恢复投影按工号原子写入 `HERMES_HOME/web_run_results`，权限为 `0700/0700/0600`、保留 30 天；不保存推理或工具参数，跨工号不可读取。
- 待审批任务在列表明确标记，离页后继续使用既有 60 秒人工审批窗口且不自动批准；任一任务运行期间禁止发起其他任务，不开放并行。
- 本地 SFC/JS 语法检查与唯一一次前端构建通过（626 模块）；生产 `py_compile` 和 Run 整文件测试 `32/32` 通过。
- 前后端源码、测试和前端资源已部署；资源为 `index-Cd8B3Omg.js`、`index-neaU568D.css` 和 `answerChartRuntime-CvBwvmlO.js`，gateway 重启一次，nginx 未修改或 reload。
- 最终两服务 active，首页/health/auth 为 200/200/401，新资源 200 且 MIME 正确，新进程 error 为 0；生产浏览器加载新资源且无横向溢出或控制台错误。
- 未修改既有非 Git 配置、凭据或用户数据，未产生非 Git backup；代码和文档保持未提交，未执行 commit/push。
- 详见前后端 `docs/releases/2026-07-29-前台后台运行与断线恢复-v1.zh-CN.md`。

## 2026-07-29：静态 HTML 文件生成与下载（✅ 已部署）

- `artifact_create` 新增 `html`，支持完整 HTML5 文档和自动包装的片段；参考 `langchao.html` 所需的内联 CSS、响应式布局、表格、页内锚点与 HTTPS 跳转均可直接生成下载。
- HTML 限制为 1 MB 静态自包含页面；外链自动补 `noopener noreferrer`，脚本、事件、表单、嵌入页面、远程资源和 CSS 网络加载均拒绝。
- 登录态与七天公开分享快照均只提供 `attachment + nosniff` 下载，不在 TL-Agent 站内预览或执行 HTML；前端无需改动或构建。
- 本地 `py_compile` 和参考文件真实生成 smoke 通过；生产 `py_compile` 与工具、下载、分享专项测试 `26 passed`。
- 后端源码和测试已部署，`hermes-gateway` 重启一次，nginx 未修改或 reload；最终两服务 active，首页/health/auth 为 200/200/401，新进程无 error 日志。
- 未修改非 Git 配置、凭据或运行数据，未产生非 Git backup；代码和文档保持未提交，未执行 commit/push。
- 详见 `docs/releases/2026-07-29-静态HTML文件生成与下载-v1.zh-CN.md`。

## 2026-07-29：回答操作栏分享图标与详情（✅ 已部署）

- 回答操作栏分享入口改为弯箭头图标；“重新回答”后新增三点“详情”入口，按轮展示实际模型与北京时间完成时刻。
- 后端完成事件与轮询状态补齐实际模型和完成时间；新回答逐轮持久化，旧回答缺失时不猜测并显示“暂无记录”。
- 本地 `py_compile`、Vue SFC/差异检查和唯一一次前端构建通过（626 模块）；生产 Run 状态/SSE 专项测试 `2 passed`。
- 前后端源码、测试和新哈希资源已部署；资源为 `index-B4zKIXBc.js`、`index-Cl6OG3h-.css` 和 `answerChartRuntime-CvBwvmlO.js`，哈希资源先发布、`index.html` 最后覆盖。
- `hermes-gateway` 重启一次，nginx 未修改或 reload；最终两服务 active，首页/health/auth 为 200/200/401，新进程无 error 日志，生产桌面/手机无横向溢出或脚本运行错误。
- 未修改非 Git 配置、凭据或运行数据，未产生非 Git backup；代码和文档保持未提交，未执行 commit/push。
- 详见前后端 `docs/releases/2026-07-29-回答操作栏分享图标与详情-v1.zh-CN.md`。

## 2026-07-29：对话选择分享与只读公开页（✅ 已部署）

- 前台已完成回答增加分享入口，进入后按完整轮次选择，默认最后一轮；复制链接会复用当前会话唯一令牌并把有效期续到七天。
- 匿名分享仅展示选中的问题、最终回答、明确归属的附件和生成文件；不包含推理、工具、审批、反应、错误、员工工号、会话 ID 或源磁盘路径。
- 分享文件复制进独立快照；撤销或过期先返回 `410`，再删除消息与文件快照，后台定时清理残留。
- 新增只读 `/share/<token>` 页面和 `noindex` 保护；760px 以下任务区修复为单列，分享底栏在桌面与手机均无横向溢出或元素重叠。
- 本地语法/SFC/最终前端构建通过（626 模块）；生产后端分享与文件专项测试 `10 passed`。
- 前后端源码、测试和前端资源已部署；资源为 `index-BQ24rMrV.js`、`index-DpUFwuYa.css` 和 `answerChartRuntime-CvBwvmlO.js`，哈希资源先发布、`index.html` 最后覆盖。
- `hermes-gateway` 重启一次，nginx 未修改或 reload；最终 gateway/nginx active，首页与 `/health` 为 `200`，未登录 `/api/auth/me` 为 `401`，公开无效分享为 `410`，新进程无 error 日志。
- 未修改非 Git 配置或数据，未产生非 Git backup；代码和文档保持未提交，未执行 commit/push。
- 详见前后端 `docs/releases/2026-07-29-对话选择分享与只读公开页-v1.zh-CN.md`。

## 2026-07-29：工作面板生成文件下载链接（✅ 已部署）

- Agent 工作面板在“任务资源”下方新增“生成文件”区域，汇总当前任务全部对话轮次的结构化 artifact；实时事件、轮询恢复和历史会话均会更新列表，切换或新建任务时同步切换。
- 生成文件按 artifact ID 去重并全部显示为直接下载链接，不复用回答卡片或打开预览；下载地址继续受既有 artifact 路径白名单约束，文件较多时区域内部滚动。
- 本次唯一一次前端构建通过（623 个模块）；新资源为 `index-BOZ851k1.js` / `index-jCgif73L.css`，按哈希资源优先、`index.html` 最后发布。
- gateway 未重启，nginx 未修改或 reload；最终两服务 active，首页/health/auth 为 200/200/401，新 JS/CSS 为 200 且 MIME 正确，生产浏览器加载新资源且控制台无 warning/error。
- 未修改非 Git 配置、凭据或运行数据，未产生非 Git backup；源码和文档保持未提交，未执行 commit/push。
- 详见前端 `docs/releases/2026-07-29-工作面板生成文件下载链接-v1.zh-CN.md`。

## 2026-07-29：三个超大入口拆分与审批协议统一（✅ 已部署）

- `api_server.py` 的 Run 审批协议与路由迁入 `gateway/platforms/api_server_approval.py`；`App.vue` 的审批状态机迁入 `features/approval/useApprovalFlow.js`；`AdminApp.vue` 的模型管理状态、筛选分页和 CRUD 迁入 `features/admin/useModelManagement.js`。三个根入口保留原路由、模板和接口外观。
- Web 审批响应现在必须提交 `approval_id`，后端按 ID 精确解析队列；请求、ACK、`approval.responded`、Run 状态和工具完成清理携带同一 ID，不再按 FIFO 或工具名猜测。
- 并发审批进入显式队列，Run 状态返回 `pending_approvals` 并保留首项兼容字段；前端逐项展示和 ACK，只渲染产品允许且后端 `choices` 同时允许的操作。
- 本地 Python `py_compile` 与前端最终构建通过（623 个模块）；生产 `py_compile`、底层审批套件 26 项和本次协议/并发/ACK/清理专项 5 项通过。三文件整组测试中的既有 Run 启动用例会在 mock 退出后触发真实 Provider，未将该整组记为通过。
- 前后端源码和前端哈希资源已部署；资源按哈希文件优先、`index.html` 最后发布，gateway 实际重启一次，nginx 未修改或 reload。
- 未修改非 Git 配置、凭据或运行数据，未产生非 Git backup；源码、测试和文档保持未提交，未执行 commit/push。
- 详见 `docs/releases/2026-07-29-超大入口拆分与审批协议统一-v1.zh-CN.md` 与前端同日 release。

## 2026-07-28：文件生成与审批等待优化（✅ 已部署）

- 部署后发现生产 `api_server` 显式工具白名单过滤了归属通用 `file` 的 `artifact_create`；已新增独立 `artifacts` 工具集，并在所有网页 Run 完成平台/专家工具链收窄后强制保留，最终模型 Schema 探针确认可见。
- 工具可见性修复专项测试 `15 passed`，仅同步后端源码和测试；gateway 按独立修复任务重启一次，最终 PID `983561`、错误计数 0，nginx 与前端资源未修改。
- 新增受控 `artifact_create`，普通 XLSX、CSV、DOCX、PPTX、PDF、TXT、Markdown 和 JSON 直接写入当前工号 artifact 目录，不再通过 `execute_code` 或自行选择 `/root`。
- Web Run 持久化完整 `pending_approval`，新增浏览器 ACK；SSE 丢失时由状态轮询恢复弹窗，5 秒未 ACK 快速失败，用户响应最长等待由 300 秒降为 60 秒。
- `execute_code` 被拒绝、超时、通知失败或未确认送达后，同一 Run 立即禁止重试；审批作用域改为 Run 级，避免并发或后续会话互相影响。
- 生产安装 `python-pptx==1.0.2`；后端 `py_compile` 和专项测试通过（`8 passed, 2 warnings`），前端唯一一次构建通过（621 个模块）。
- `.hermes/config.yaml` 修改前备份到 `/usr/local/lib/agent-deploy/backups/file-generation-approval-latency-20260728-142509`，目录/文件权限为 0700/0600；未修改其他凭据、运行数据、nginx 或 systemd 配置。
- 前后端源码和前端哈希资源已部署，gateway 本轮重启一次，nginx 未 reload。最终两服务 active，gateway PID `971662`，首页/health/auth 为 200/200/401，新资源 200 且 MIME 正确，重启后错误计数 0，生产浏览器登录页控制台无错误。
- 详见 `docs/releases/2026-07-28-文件生成与审批等待优化-v1.zh-CN.md` 与前端同日 release。

## 2026-07-28：回答文件卡片、统一预览与结构化事件（✅ 已部署）

- 回答文件改用结构化 `artifact.created` 协议，实时 SSE、完成事件、状态轮询、历史会话和自动化结果统一保留文件元数据，并兼容旧 Markdown 下载链接。
- 文件卡片固定在完整回答下方、操作栏上方；同一轮 1 至 6 个文件独立显示，7 个及以上统一打包为带文件清单的 ZIP。
- 支持表格、图片、PDF、文本/JSON 预览，Word/PPT 经 LibreOffice 转 PDF，ZIP 显示安全文件清单；失败时降级为下载。
- 生产已安装 LibreOffice `7.3.7.2` 和 `Noto Sans CJK SC`；后端 `py_compile`、专项测试（`8 passed, 1 warning`）、真实中文 DOCX 转 PDF smoke 通过，前端唯一一次构建通过（621 个模块）。
- 前后端源码、运行时插件和前端哈希资源已部署；gateway 本轮重启一次，nginx 未修改或 reload。最终两服务 active，gateway PID `930509`，首页/health/auth 为 200/200/401，新资源均为 200，JS/CSS MIME 正确；生产浏览器登录页加载正常。
- 未修改运行配置、凭据或用户数据，未产生非 Git backup；当前浏览器无生产登录态，未创建测试账号或执行登录后的文件卡片交互测试。
- 详见 `docs/releases/2026-07-28-回答文件卡片与结构化事件-v1.zh-CN.md` 与前端同日 release。

## 2026-07-27：业务系统初次注册生命周期与已完成回答停止输出（✅ 已部署）

- 首次业务系统注册改为 `provisioning` 临时连接，只有自动发现成功发布已验证操作后才转为 `active`；失败、取消、启动失败及重启中断会清理临时 profile 和凭据。
- 已有正式连接重新发现失败继续保留原连接、凭据和已发布操作；业务查询与个人工作流只能使用 `active` 连接。
- 对话停止按钮继续显示到严格逐字回答队列清空；后端已完成时点击只停止本地剩余输出，不重复取消已完成 run。
- 前端唯一一次本地构建通过（619 个模块）；后端生产 `py_compile` 与专项测试通过（`24 passed, 4 deselected`）。
- 未修改现有业务数据、凭据内容、nginx、systemd 或运行配置，未产生非 Git backup。
- 前后端源码、运行时插件和前端哈希资源已部署；gateway 本轮重启一次，nginx 未 reload。最终两服务 active，首页/health/auth 为 200/200/401，新 JS/CSS 为 200 且 MIME 正确，生产浏览器控制台无 warning/error。
- 详见 `docs/releases/2026-07-27-业务系统初次注册生命周期修复-v1.zh-CN.md` 与前端同日 release。

## 2026-07-27：复杂业务系统登录请求重放修复（✅ 已部署）

- 真实净水厂系统的登录按钮先请求验证码配置，再提交账号、密码、空租户名和记住登录标记；旧发现器错误选择第一个辅助 POST 作为登录模板。
- 登录证据改为只认含真实密码字段的 POST，并由登录 DOM 显式传递非标准字段名、按凭据字段选择模板；用户名、密码、验证码和 Token 继续完全脱敏，只保留重放所需的安全固定标量字段。
- 新增辅助 POST 排除、登录模板选择及固定字段重放回归；生产 `py_compile`、专项测试 `21 passed`、真实 Chrome integration `4 passed`。
- 最新净水厂连接正式重新发现后，8 个候选中 7 个通过只读验证并发布、1 个安全跳过；登录请求数恢复为 1，已发布操作均有 `rows_path`。
- 后端 Git 源码和可重建运行时插件已部署，gateway 本轮重启一次；前端与 nginx 未修改。运行数据最小备份位于 `/usr/local/lib/agent-deploy/backups/complex-login-replay-20260727-102125`。
- 最终 gateway/nginx active，gateway PID `607621`、`NRestarts=0`、`Result=success` 且最近 10 分钟无 error；首页与 `/health` 为 200，未登录 `/api/auth/me` 为 401。
- 详见 `docs/releases/2026-07-27-复杂业务系统登录请求重放修复-v1.zh-CN.md`。

## 2026-07-27：复杂 SPA 业务系统首屏加载超时修复（✅ 已部署）

- 业务系统浏览器发现不再把默认 20 秒 REST API 超时直接用于复杂 SPA 页面导航；首屏和后续同源页面导航统一获得至少 60 秒的有界加载时间。
- 真实净水厂系统从生产服务器访问正常，但约 14 MB 首屏脚本使 `domcontentloaded` 约 21 秒才触发，Vue 登录表单还会继续异步挂载；原 `Page.goto: Timeout 20000ms exceeded` 属于发现器提前终止。
- 网页表单认证在页面生命周期完成后会再有界等待应用渲染，避免导航超时修复后紧接着误报“未检测到登录表单”。
- 首屏仍超时时改为无地址、无凭据的中文诊断；前端、运行配置和凭据均不修改。
- 生产 `py_compile` 和相关测试通过（`19 passed`）；无凭据真实 Chrome 验证在 `19.478` 秒内显示登录页、1 个密码框和 1 个登录按钮。
- 后端 Git 源码和可重建运行时插件已部署，最终 gateway 已加载新代码；前端与 nginx 未修改，未产生非 Git backup。
- 最终 gateway/nginx active，gateway PID `593785`、`NRestarts=0`、`Result=success` 且最近 10 分钟无 error；首页与 `/health` 为 200，未登录 `/api/auth/me` 为 401。
- 详见 `docs/releases/2026-07-27-复杂SPA业务系统首屏加载超时修复-v1.zh-CN.md`。

## 2026-07-23：业务系统后台统一配置（✅ 已部署）

- 业务系统连接从用户级配置迁移为管理后台统一配置；`business_systems.json` 使用 `$shared` 保存平台级系统目录，所有已登录用户复用现有自然语言只读查询链路，个人 WorkflowRecipe 继续按工号隔离。
- 普通用户和模型只能列出、查询及运行个人 Workflow；登记、删除、重新发现、保存目录和测试连接同时受网关管理员登录态与插件服务端授权保护，普通 `auto_query` 不再修改共享目录。
- 用户端移除“业务系统”入口，后台新增 `/admin/business-systems` 管理页；唯一一次前端构建通过（619 模块），最终资源为 `index-CFUQm9FB.js` / `index-Bq4Q1eDa.css` / `answerChartRuntime-CvBwvmlO.js`。
- 生产 8 个既有连接无冲突迁入共享目录，凭据无明文输出地迁移到共享 Provider；最小备份位于 `/usr/local/lib/agent-deploy/backups/shared-business-systems-20260723-182220`。
- 生产 `py_compile` 通过，插件与网关专项测试最终为 `16 passed`、`21 passed`；前后端源码、运行时插件和前端资源已部署，gateway 本轮只重启一次，nginx 未修改或 reload。
- 最终 gateway/nginx active，gateway PID `3520732`、`NRestarts=0` 且重启后无 error；首页与 `/health` 为 200、未登录 `/api/auth/me` 为 401，新 JS/CSS 为 200 且 MIME 正确，生产浏览器控制台无 warning/error。

## 2026-07-23：业务系统传统表单登录发现修复（✅ 已部署）

- 修复“网页账号密码”只稳定支持同页 SPA 登录的问题：传统 POST 表单整页导航后会重新校验同源并安装网络捕获器，继续发现登录后的安全 GET JSON 查询。
- 登录提交前只保留无密 DOM 模板；同页 SPA 仍优先使用真实网络证据。跨域、写操作、非 JSON 和无对象数组响应继续拒绝，不扩大自动发现权限。
- 首次表单登录发现跳过无法认证的 OpenAPI 重放，错误摘要不再重复显示 `form login has not been discovered yet`。
- 失败信息增加无敏聚合诊断：页面导航、表单 action、安全点击及同源 GET/POST、2xx JSON、对象数组计数；不记录 URL、按钮文字、响应值、Header 值或凭据。
- 生产 `py_compile` 和专项测试通过（`16 passed`），真实 Chromium 覆盖原有 SPA 与新增传统表单/Cookie 会话链路，诊断回归确认不泄露目标域名或响应值。
- 后端源码、测试和运行时插件已部署，gateway 本轮只重启一次；前端与 nginx 未修改，未产生非 Git backup。
- 最终 gateway/nginx active；gateway PID `3469575`、`NRestarts=0` 且重启后无 error，首页与 `/health` 为 200、未登录 `/api/auth/me` 为 401。

## 2026-07-23：个人 Skill 稳定录制与可读说明（✅ 已部署）

- “保存为 Skill”升级为明确 Run 协议：原请求携带 `capture_workflow=true`；事后保存直接使用最近临时候选，缺失或过期时由用户确认后重新执行录制，不再作为普通对话处理。
- `auto_query` 和 `call_operation` 均生成可重放步骤；探索失败可由同系统后续成功恢复，残缺多系统流程返回明确原因。
- 临时候选只在内存保留 30 分钟，每用户最多 3 个，不保存参数值、查询结果或接口响应；保存后的 WorkflowRecipe 才进入用户级 `business_workflows.json`。
- 个人 Skill 同时生成无密 `instructions_markdown`；“我的技能”和顶部已安装中的个人卡片可点击查看说明并填写运行参数，旧 Skill 动态生成兼容说明。
- 生产 `py_compile` 和后端专项测试通过；删除交互补充后的前端唯一一次构建通过（617 模块，最终资源 `index-DDopoAI6.js` / `index-7Ld1cmlI.css` / `answerChartRuntime-CvBwvmlO.js`）。
- 前后端源码、测试、运行时插件和前端资源已部署，gateway 本轮只重启一次；nginx 未修改或 reload，未产生非 Git backup。
- 个人 Skill 删除采用“先卸载、后删除”：已安装卡片只显示“卸载”，未安装后才在“我的技能”卡片右侧显示删除图标和“安装”；后端同步用 `409 workflow_installed` 阻止绕过前端删除已安装 WorkflowRecipe。

## 2026-07-22：个人 Skill 生成链路修复（✅ 已部署）

- 修复前台模型把业务查询 SOP 通过 Hermes 原生 `skill_manage` 写入全局 `.hermes/skills` 的错误路径；前台 Run 不再暴露全局 Skill 写工具，生成操作统一落到当前用户 WorkflowRecipe。
- 工作流候选按系统和指标生成中文概括名；原请求包含“生成 Skill”时，查询完成自动打开保存窗口，保存后刷新并默认展示“我的技能”。
- 从状态库恢复 u1001 最近一次四水厂查询的 4 个确定性只读步骤，迁移为“四水厂水位汇总”个人 Skill，并移除错误全局副本；最小备份位于 `/usr/local/lib/agent-deploy/backups/business-workflow-skill-routing-20260722-173721`。
- 前端唯一一次构建通过（617 模块，最终资源 `index-j7ha-Wxo.js` / `index-D66PJPUP.css` / `answerChartRuntime-CvBwvmlO.js`）。
- 生产 `py_compile` 和专项测试通过（`30 passed`）；受控 SSE 浏览器验收确认原请求包含“生成 Skill”时自动打开保存窗口，预填“四水厂水位汇总”，控制台无错误。
- 前后端源码、测试和前端资源已部署，gateway 本轮只重启一次；nginx 未修改或 reload。

## 2026-07-22：技能市场与我的技能分区（✅ 已部署）

- 技能页增加“技能市场 / 我的技能”双页签，位置和样式对齐专家页“专家 / 专家团”；切换时复用现有搜索、分类和普通 Skill 卡片。
- 顶部原“已安装”区保持不变；公共市场过滤当前用户的 `business_workflow`，“我的技能”只展示当前账号由对话总结生成的个人工作流，不再误用已安装集合。
- 新生成的个人 Skill 自动安装后会同时出现在顶部“已安装”和下方“我的技能”；移除安装状态不删除个人 Skill，后端既有用户归属与运行权限校验不变。
- 本次语义纠正唯一一次前端构建通过（617 模块，最终资源 `index-BijT1f7i.js` / `index-D66PJPUP.css` / `answerChartRuntime-CvBwvmlO.js`）。
- 最终构建产物浏览器验收确认顶部已安装区保留、市场与个人 Skill 分离，桌面布局无横向溢出、文字重叠或控制台错误。
- 前端源码和资源已部署；gateway 未重启，nginx 未修改或 reload，未产生非 Git backup。

## 2026-07-22：前台结果区内部滚动修复（✅ 已部署）

- 业务系统第一次修复把滚动放到了整个页面；按最终交互要求改为顶部表单、分类和排序固定，仅下方结果区滚动。
- 业务系统表格、技能目录、专家卡片分别成为内部滚动容器；业务表头 sticky，窄屏专家页恢复整页滚动的历史覆盖已删除，不增加分页状态或重复列表组件。
- 技能页标题与“已安装”之间的间距从 48px 收紧到 8px，已安装区和技能市场整体上移 40px，下方技能目录获得更多可用高度。
- 浏览器使用三组 18 条结果验收，内部区域分别可滚动约 1050px、694px、769px；外层页面始终不滚动，连接表单、技能分类和专家分类坐标不变，控制台无 warning/error。
- 间距调整任务唯一一次前端构建通过（617 模块，最终资源 `index-BogclS5L.js` / `index-J5qZkkNC.css` / `answerChartRuntime-CvBwvmlO.js`）。
- 前端源码和资源已部署；gateway 未重启，nginx 未修改或 reload，未产生非 Git backup。

## 2026-07-22：确定性冗余清理（✅ 已部署）

- 删除管理端 `AdminApp.vue` 中已被 `catalogSeeds.js` 共享目录替代且无任何引用的三个本地种子数组，共 453 行；未触碰旧 mock 会话分支、兼容接口或其他待确认审查项。
- Vue SFC 解析、差异检查和唯一一次前端构建通过（617 模块）；最终资源仍为 `index-BvTgh9sN.js` / `index-CtDnz6ah.css` / `answerChartRuntime-CvBwvmlO.js`，确认不改变运行行为。
- 前端源码和产物已同步生产；源码 dist 删除 53 个不可达旧文件（22,903,204 字节），nginx Web 根另删除 2 个（729,467 字节），两处最终均只保留资源图中的 4 个文件；staging 清理 11 个已完成条目并为空。以上均为可重建或临时内容，未产生非 Git backup。
- gateway 未重启，nginx 未修改或 reload；最终两服务 active，内部首页与 `/health` 为 200、未登录 `/api/auth/me` 为 401，JS/CSS/字体资源为 200。JS/CSS MIME 正确，字体仍为现有 nginx 的 `application/octet-stream`；公网 `443` 从当前验收网络连接关闭，浏览器结果相同，未调整外层映射。

## 2026-07-21：多水厂模拟系统扩展（✅ 已部署）

- 在现有 A 水厂基础上增加 B/C/D，四个水厂各 3 个同源只读接口：覆盖水位、泵站、流量、水质、能耗、管网压力和告警，共 12 个；同类接口使用不同字段与嵌套路径测试语义选择和 Schema 识别。
- 复用唯一 `BusinessLab`、`/lab-api/`、表单登录转 Bearer 和 `LabApp`，后端由一个水厂注册表和共享 handler 驱动，前端由一个路由配置和动态表格驱动，没有增加平行模拟服务或重复四套页面逻辑。
- 生产 `py_compile` 和专项测试通过（`6 passed`）；临时 `HERMES_HOME` 对生产四个 SPA 的真实受控发现均得到 3 个接口，12 个 `rows_path` 全部正确且未写生产用户数据。
- 唯一一次前端构建通过（617 模块，`index-BvTgh9sN.js` / `index-CtDnz6ah.css`）；生产浏览器操作四组登录及全部 12 个按钮均返回预期数据。
- 前后端源码和前端资源已部署，gateway 本轮只重启一次，nginx 未修改或 reload，未产生非 Git backup。最终 gateway/nginx active，PID `2837515`、`NRestarts=0` 且重启后无 error；内部首页、健康接口、四个水厂页面和新资源正常，公网 `443` 从当前验收网络仍超时。

## 2026-07-21：前台同名会话切换修复（✅ 已部署）

- 根因是前台使用任务标题作为选中标识和当前会话查找条件；标题相同会同时高亮，并始终读取第一条。
- 当前会话改用 `conversation.sessionId` 稳定标识，统一覆盖列表 key、单选高亮、正文切换、继续追问、停止、重命名和删除；无 sessionId 的旧任务使用页面内稳定 ID，不改服务端数据结构或接口。
- 唯一一次前端构建通过（617 模块，`index-NA1obKKi.js` / `index--h5XN1PM.css`）；最终构建产物浏览器验收确认两个同名会话往返切换时始终只有一条高亮，正文各自独立。
- 前端源码和资源已按哈希资源优先、`index.html` 最后发布；gateway 未重启，nginx 未修改或 reload，未产生非 Git backup。最终 gateway/nginx active，内部首页、健康接口、未登录鉴权及新资源状态/MIME 正常；公网 `443` 从当前验收网络仍超时。

## 2026-07-21：业务系统受控自动发现（✅ 已部署）

- 用户在前台“业务系统”页首次录入地址和凭据后，可直接要求 Agent 查询近七天水位等数据；`auto_query` 会受控发现同源只读接口、完成语义选择、时间与分页参数解析、数组路径识别和表格数据返回。
- 复用唯一的 `business_system`、`RestJsonConnector`、目录、凭据池、Excel 和 `BusinessLab`；旧低层入口调用同一实现并从模型 Schema 隐藏，没有新增平行连接器、目录或模拟服务。
- OpenAPI 失败后复用 Hermes `agent-browser` 捕获真实 Fetch/XHR 证据，限制同源、只读语义页面和最多 12 个动作；不扫端口、子域名或路径字典，不记录凭据、Token、Cookie 或敏感响应值。
- 实验场新增无 OpenAPI 的 `/lab/water`；生产快速专项测试 `33/33 passed`，真实 Chromium integration 测试 `1/1 passed`。修复“连接并发现”依赖浏览器原生表单提交而可能静默无响应的问题：改为显式点击处理、前端 URL/认证校验、即时保存/发现进度，并确保发现失败提示不被列表刷新清除；构建产物交互测试覆盖保存成功、列表立即新增及发现失败提示持久显示。
- 固定 `agent-browser 0.26.0` 和 Chrome for Testing `151.0.7922.34` 已作为可重建运行依赖安装；未修改 `.env`、`config.yaml`、systemd 或 nginx，未产生非 Git backup。
- 前后端源码、运行时插件和前端哈希资源已同步生产，`hermes-gateway` 仅重启一次且新进程 PID `2746339`、`Result=success`、`NRestarts=0`；nginx 未 reload。服务器内部虚拟主机首页、健康接口、未登录鉴权、新页面及新资源状态/MIME 正常；公网 `https://ai.tsingluo.cn` 在当前验收网络 TCP 阶段超时，未擅自修改既有 nginx `8888` 监听和外层 `443` 映射。
- 按钮修复后的前端资源为 `index-eUdaCqfc.js` / `index-DIgMDQa5.css`，仍为 617 个模块；只重新发布前端源码和可重建产物，未重启 gateway、未 reload nginx。测试前按非 Git 数据策略备份业务系统目录、凭据池和 Web 登录库至 `/usr/local/lib/agent-deploy/backups/business-system-create-button-fix-20260721-141403`。
- 修复实验场水位系统错误的 Agent Base URL：原 `http://127.0.0.1:8642/lab/water` 命中 gateway 404，导致浏览器发现无法观察登录和水位请求；现改为 nginx SPA 入口 `http://127.0.0.1/lab/water`，继续复用现有 `/lab-api/` 反代和唯一 `BusinessLab`。
- 真实生产 Chromium 进一步发现侧栏“A 水厂液位系统”导航会被水务关键词误判为查询控件并触发页面重载；发现器现排除导航、页头和侧栏控件，现有 integration fixture 加入同名导航回归场景。
- 修复服务器内 nginx 同源 `/lab-api/` 请求被 gateway CORS 全局列表误拒绝 403：只在实验场路径且代理协议/Host 与 `Origin` 完全一致时放行，跨域和其他 API 仍拒绝。
- 修复专项测试 `8 passed`，带导航干扰的 Chromium integration `1 passed`；生产真实 SPA 自动发现 1 个水位接口并重放查询返回 7 行。源码和运行时插件已同步，gateway 最终 PID `2786445`、`NRestarts=0` 且无持续错误；nginx 未修改或 reload，本轮未产生非 Git backup。
- 修复前台“连接并发现”因共享忙碌状态、静默 disabled 和浏览器自动填充未同步而看似无响应：创建与行状态拆分，点击时同步表单值，空字段显示字段级错误，禁用状态具有明确视觉反馈。
- 行尾拆为“测试连接”和“重新发现”；新增 `/api/business-systems/{system_id}/test` 复用唯一插件和现有只读目录验证地址、凭据与响应路径且不回传业务数据，手工目录不再默认执行自动发现。
- 生产 `py_compile` 和专项测试通过（`25 passed`），前端唯一一次构建通过（617 模块，`index-BbrnxXtj.js` / `index--h5XN1PM.css`）；最终构建产物浏览器验收覆盖字段错误、手工目录操作可见性和 `/test` 请求，控制台无 warning/error。
- 错误历史记录 `lab-cache` 已通过现有插件结构化删除；删除前最小备份位于 `/usr/local/lib/agent-deploy/backups/business-system-connection-actions-20260721-154418`。前后端源码、运行时插件和前端产物已部署，gateway 本轮只重启一次，nginx 未修改或 reload。
- 最终 gateway/nginx active；gateway PID `2798834`、`NRestarts=0` 且最近 10 分钟无 error。内部 TLS 首页与 `/health` 为 200、未登录 `/api/auth/me` 为 401，新 JS/CSS 为 200 且 MIME 正确；公网 `443` 从当前验收网络仍为 `000/连接关闭`，未调整外层映射。
- 新增原子“连接并发现”：网页只发送一次创建请求，后端先在内存中受控发现，成功后才提交 profile、凭据引用和目录；失败返回 422 且不留下空记录或凭据。新旧登记入口共用准备/提交实现，没有重复连接器或平行目录。
- 生产 `py_compile` 与专项测试通过（`26 passed`，14 warnings）；最终构建 617 个模块，资源为 `index-yUonrv3L.js` / `index--h5XN1PM.css` / `answerChartRuntime-CvBwvmlO.js`。浏览器验收确认失败提示含“未保存记录”、连接数仍为 0，且只有一次创建请求、无额外 `/discover`。
- 按用户授权直接删除 5 条接口目录为空的仓储历史记录，未创建非 Git backup；正确仓储连接仍可读取 6 条。原子流程前后端源码、运行时插件与资源已部署，gateway 本轮只重启一次，nginx 未修改或 reload。
- 最终 gateway/nginx active；gateway PID `2818189`、`Result=success`、`NRestarts=0`，重启后无 error。内部首页与 `/health` 为 200、未登录 `/api/auth/me` 为 401，新 JS/CSS/图表块均为 200 且 MIME 正确；公网 `443` 从当前验收网络超时，未调整既有 nginx 或外层映射。

## 2026-07-21：业务系统同 ID 覆盖保护（✅ 已部署）

- 已有 `system_id` 的 Base URL、连接器、认证方式或 API Key Header 变化时，`register_system` 默认拒绝，原系统、接口、工作流和凭据均不修改；系统仍支持用不同 ID 登记任意多个连接。
- 只有用户明确同意并传入 `replace_existing=true` 才允许替换连接身份；明确覆盖后清空旧操作目录和工作流，工具说明要求模型遇到冲突时不得自行重试覆盖。
- 专项测试共 `15 passed`，`py_compile` 通过；生产重放错误的 `lab-crm` 库存登记已被拒绝。
- 已再次恢复 `lab-crm/listCustomers` 和 `lab-inventory/listInventory`，两个系统分别查询 6 条；已同步源码和运行时插件、重启 gateway，未修改前端/nginx。
- 用户目录与凭据最小备份位于 `/usr/local/lib/agent-deploy/backups/business-system-id-replace-guard-20260721-090204`，目录 `0700`、文件 `0600`。

## 2026-07-21：业务系统登记旧接口污染修复（✅ 已部署）

- 修复模型把库存地址错误登记到已有 `lab-crm` 后，`register_system` 继续保留 CRM `listCustomers` 操作的问题；同一 ID 的 Base URL 或连接器变化时现会清空旧操作和工作流。
- `register_system` 现可同时保存用户已经提供的 `operation_id / path / parameter_names / rows_path`；工具说明明确已知 GET 路径时直接手工登记，不再重复尝试 OpenAPI。
- 新增回归测试后，业务系统插件、实验场和 Excel 产物专项测试共 `15 passed`，`py_compile` 通过。
- 已恢复 `u1001` 的 `lab-crm` 并新建独立 `lab-inventory`，两个系统分别查询 6 条；已同步源码和运行时插件、重启 gateway，未修改前端/nginx。
- 用户目录与凭据最小备份位于 `/usr/local/lib/agent-deploy/backups/business-system-inventory-registration-20260721-084614`，目录 `0700`、文件 `0600`。

## 2026-07-20：异构业务系统实验场第一批（✅ 已部署）

- 已完成用户确认的第一批五项，不再只停留在连接器架构：通用数据模型和连接器接口、异构实验场控制台、前三个 REST 模拟系统、`business_system` 端到端查询、多系统合并与 Excel 下载。
- gateway 新增只含假账号和假数据的 `/lab-api/`：CRM 模拟 Basic + OpenAPI + 分页，仓储模拟表单登录换 Bearer + 无文档 REST，资产模拟自定义 API Key Header + 不同分页结构；控制端支持目录、重置、故障注入和脱敏日志，并要求管理员登录。
- 前端新增 `/lab/control`、`/lab/crm`、`/lab/inventory`、`/lab/assets` 四个独立实验场页面；生产资源为 `index-BWaX35Ov.js` / `index-Bt7WneH1.css`，唯一一次构建通过，共 617 个模块。
- 后端 `py_compile` 和专项测试 `14/14` 通过；生产端到端验证三个系统分别读取 6 行，跨系统归一化合并与 Excel 导出成功，临时凭据和产物已自动删除。
- 已同步前后端源码、运行时插件和前端产物，已重启 gateway；nginx 增加 `/lab-api/` 透传并完成配置校验和 reload。非 Git 配置备份位于 `/usr/local/lib/agent-deploy/backups/business-lab-first-batch-20260720-165947/tl-agent-locations.conf`。

## 2026-07-20：异构业务连接器架构阶段一（✅ 已部署）

- 新增 `SystemProfile / CredentialRef / OperationCatalog / WorkflowRecipe` 四类无密数据契约；新 profile 使用 `schema_version: 1`，旧版目录保持可读并只在用户下一次保存时迁移。
- 新增 `BusinessConnector` 统一接口和连接器注册表；现有 OpenAPI、手工 GET、Basic/Bearer/API Key、查询、字段路径和脱敏全部迁入首个 `rest_json` 连接器，不再堆在工具 action 中。
- 凭据仍只存 Hermes `auth.json`；运行期 profile 中的 Credential Provider 会按当前网页用户和 system ID 强制归一，防止篡改目录后跨用户引用凭据。
- URL 在归一前拒绝 `..`，继续保持同源、禁止重定向、2 MB 响应和 200 行结果上限；连接异常不返回请求头或凭据。
- 阶段二实验场技术规格已确定：一个隔离服务、`/lab/control` 控制台和 CRM/仓储/资产/工单/分析/ERP/报表/台账八个逻辑系统。
- 本地语法/差异/安全模式检查和生产专项测试 `10/10` 通过；已同步运行时插件并重启 gateway，未修改前端/nginx/非 Git 配置，未产生 backup。

## 2026-07-20：业务系统工具 Schema 修复（✅ 已部署）

- 修复 `business_system` 插件把完整 OpenAI function 结构交给会自动包装的 Hermes 注册器，导致模型只看到空 Schema、反复猜 action 并返回 `unsupported action` 的问题。
- 工具现在向模型暴露完整 `register_system / discover_openapi / save_operation / call_operation / export_xlsx` 参数；新增注册契约测试防止回归。
- OpenAPI 失败边界已明确：只能向用户索要接口文档或已知 GET 路径，不得改用 terminal、browser、web_extract 或猜测路径扫描目标系统。
- 测试所用 `https://117.68.66.101:8888/admin/` 是 TL-Agent SPA 后台页面，不是 JSON REST API，也不使用 HTTP Basic，不能作为水厂系统 OpenAPI 测试地址。
- 本地语法/差异检查和生产专项测试 `7/7` 通过；已同步运行时插件并重启 gateway，未修改前端/nginx/非 Git 配置，未产生 backup。

## 2026-07-17：业务系统自学习初版（✅ 已部署）

- 新增用户级 `business-systems` 插件，统一接入接口结构不同的 REST 系统；支持无认证、Basic、Bearer、API Key，OpenAPI GET 自动发现及无文档 GET 手工登记。
- 凭据进入 Hermes `auth.json` 凭据池，系统目录与操作定义不含密钥；连接、查询结果和 Excel 下载均按网页用户隔离。
- 新增只读调用保护、同源限制、响应大小/行数上限、敏感字段脱敏及 Excel 公式注入防护；生成结果可通过登录态链接下载。
- 成功工作流继续复用既有 `skill_manage` 审批生成 Skill，Skill 只引用 `system_id` 和操作步骤，不保存密码、Token 或 API Key。
- 生产 `py_compile` 和专项测试 `6/6` 通过；Hermes 已识别并启用插件，已重启 gateway，未 reload nginx。`.hermes/config.yaml` 备份位于 `/usr/local/lib/agent-deploy/backups/business-systems-v1-20260717-181129`。
- 初版暂不支持浏览器录制、表单登录、Cookie 续期、验证码、复杂 SSO 和组织级共享连接。

## 2026-07-17：回答文字图谱显示修复（✅ 已部署）

- 修复回答中的 ASCII/Unicode 树状图继承全局 `pre` 的 500px 最小高度和浅青文字色，导致大面积空白且文字在浅色背景上几乎不可见的问题。
- `.answer-md pre` 现按内容自适应高度并使用主题正文色；保留等宽排版与横向滚动，实时回答、历史会话和自动化结果同时生效。
- 前端唯一一次构建通过，共 614 个模块；生产资源为 `index-BR2AXYAi.js` / `index-qxQ48XPL.css`，未重启 gateway、未 reload nginx、未产生非 Git backup。

## 2026-07-17：前后台登录态双 Cookie 隔离（✅ 已部署）

- 修复前台 `/` 与后台 `/admin` 共用 `hermes_session` 导致后台登录覆盖前台身份、新会话被保存到管理员账号的问题。
- 前台使用 `hermes_user_session`，后台使用 `hermes_admin_session`；管理员登录/退出不再影响用户端，Session 表增加 `user/admin/legacy` 类型约束。
- 旧 Cookie 最长兼容 7 天且只能用于用户端；关键 Run、附件和会话请求增加页面预期账号校验，身份不一致返回 409，不再静默串号。
- 前端聚焦时复核用户身份并清理旧标签状态；后台会话自动刷新、会话正文和其它业务数据保持不变。
- 前端唯一一次构建通过，资源为 `index-CtTXVmj8.js` / `index-Gh7xDFL_.css`；生产 `py_compile`、scoped `git diff --check`、专项测试 `23/23` 和 Run 定点测试 `1/1` 通过。
- 已重启 gateway，未 reload nginx；`web_auth.sqlite3` 备份位于 `/usr/local/lib/agent-deploy/backups/dual-web-session-cookies-20260717_154706`（目录 `0700`、文件 `0600`）。

## 2026-07-17：历史会话末尾定位与懒加载（✅ 已部署）

- 前台点击历史会话时改为默认展示最近一批消息并定位到最后一条回复；向上滚动接近顶部时分批补载更早消息，并保持当前阅读位置。
- 25 轮模拟长会话验证首次只渲染最近 10 轮，向上滚动后补载为 20 轮且视口稳定；唯一一次前端构建通过，生产资源为 `index-CrKZsmKM.js` / `index-Gh7xDFL_.css`。
- 本次只修改前端 Git 内容，不涉及后端接口、生产配置或用户会话数据；未重启 gateway、未 reload nginx，未产生非 Git backup。

## 2026-07-17：后台会话 LLM 输出状态库回填（✅ 已部署）

- 截图对应会话已保存 761 字前台回答，但旧浏览器标签未写入 `llmOutput` 字段；`state.db` 中仍保留该轮最后一个无工具调用的 assistant 消息，并非模型内容丢失。
- 管理员详情在已保存字段缺失时，按用户轮次从权威 transcript 回填真实模型输出；不使用处理后的 `answer`，并排除工具调用、工具结果和 reasoning。
- 回填仅位于管理员只读接口，普通用户保存接口不能借任意 `sessionId` 查询状态库；run 完成提取器同步兼容文本数组内容。
- `git diff --check`、`py_compile` 和两组专项测试通过，合计 `37 passed`；截图对应真实生产会话只读验证恢复 759 字输出，未读取或打印正文。
- 本次无前端和非 Git 数据修改，不产生 backup；已重启 gateway，未 reload nginx。

## 2026-07-17：后台会话自动同步（✅ 已部署）

- 生产文件确认新会话已在 11:07 写入 `admin` 账号，后台内容并非静态；问题是查看页只在首次打开时请求一次，打开后没有任何同步触发。
- 仅在管理员查看某个用户、会话管理页处于可见状态时每 5 秒刷新该用户摘要；选中会话的轮数、状态或时间变化时才刷新详情，不轮询其他用户和正文。
- 窗口重新聚焦和重新进入会话标签时立即同步，查看页增加手动刷新图标；历史管理继续使用 GET，不使用 SSE、不调用模型。
- `git diff --check` 和唯一一次前端构建通过，共 614 个模块；资源为 `index-CPbs0MFI.js` / `index-Gh7xDFL_.css`。
- 本次只修改前端 Git 内容与可重建资源，不修改生产会话数据或配置，不产生非 Git backup，不重启 gateway、不 reload nginx。

## 2026-07-17：前后台会话同步与账号隔离修复（✅ 已部署）

- 确认后台接口并非固定数据，而是前台为新账号注入 5 条演示任务并保存到生产文件；同时异步加载和 600ms 防抖保存未绑定任务所属工号，生产已出现跨账号重复 `sessionId`。
- 新账号改为空列表，旧无 `sessionId` 演示项在加载时过滤；增加任务所属工号、加载代次和保存就绪状态，阻断过期响应与跨账号延迟保存。
- 新建会话和追问立即保存，后续流式变化继续防抖；保存按快照串行执行并检查 HTTP 状态，退出登录等待最终快照落盘。
- 不自动删除无法判定真实归属的历史重复会话；生产会话 JSON 已备份到 `/usr/local/lib/agent-deploy/backups/conversation-sync-isolation-20260717_105338`（目录 `0700`、文件 `0600`）。
- 前端唯一一次构建通过，资源为 `index-2WYhcfwc.js` / `index-CQl0uvEE.css`；已部署且浏览器后台路由正常挂载，控制台无 warning/error，未重启 gateway、未 reload nginx。

## 2026-07-17：后台会话刷新缓存修复（✅ 已部署）

- 生产会话文件检查确认新对话已成功写入，后台未显示是管理员摘要/详情 GET 使用默认浏览器缓存策略造成的旧数据命中。
- 前端两个请求增加 `cache: no-store`，后端成功响应增加 `Cache-Control: no-store`；不改会话数据、权限或 LLM 输出采集。
- 前后端 `git diff --check`、唯一一次前端构建、生产 `py_compile` 和用户支持专项测试 `14/14` 通过；生产资源为 `index-Cq120Z2W.js` / `index-CQl0uvEE.css`。
- gateway/nginx active，首页和 `/health` 200，未登录 `/api/auth/me` 401，资源 MIME 和浏览器挂载正常。gateway PID `1177707`、`Result=success`、`NRestarts=0`；未 reload nginx，未产生非 Git backup。

## 2026-07-17：后台会话 LLM 原始输出与卡片自适应（✅ 已部署）

- 修正“LLM 输出”口径：从 run 本轮消息中提取最后一个不带工具调用的 assistant `content`，位于 TL-Agent 页脚、异常解释和插件转换之前；仍保留推理隔离和密钥脱敏。
- 新字段经 `run.completed` SSE 与状态轮询同时传递，前台按轮保存；后台详情不再回退展示处理后的最终回复。
- 历史会话明确显示未记录，不能从 `answer` 反推；短问答卡片改为内容高度自适应，长文本继续换行和区域滚动。
- 前后端 `git diff --check`、唯一一次前端构建和生产 `py_compile` 已通过；run 生命周期与用户支持专项测试 `36/36` 通过。桌面/720px 窄屏布局实测单句卡约 80.6px 高且无横向溢出。
- 生产资源为 `index-CxzqnoJy.js` / `index-CQl0uvEE.css`；gateway/nginx active，首页和 `/health` 200，未登录 `/api/auth/me` 401，资源 MIME 和浏览器挂载正常。gateway 新进程 PID `1168931`、`Result=success`、`NRestarts=0`；未 reload nginx，未产生非 Git backup。

## 2026-07-16：后台会话管理 v1（✅ 已部署）

- 后台新增独立“会话管理”导航和 `/admin/conversations` 路由；用户列表复用用户管理的筛选、字段与服务端分页，每行只提供“查看会话”。
- 点击用户后按需加载双栏只读工作区：左侧为保存的会话摘要，右侧按轮展示用户输入与 LLM 最终输出；历史查看不使用 SSE、不重新调用模型。
- 新增管理员专用会话摘要/详情接口，响应严格排除 history、推理过程、工具参数、附件、内部状态和凭据；非管理员返回 403，读取错误日志不记录正文。
- 本地前端唯一一次 `npm run build` 与 `git diff --check` 已通过；生产 `py_compile` 和用户支持专项测试 `14/14` 通过。生产资源为 `index-C0CJm0KY.js` / `index-48YCatmA.css`，已重启 gateway，未 reload nginx，未产生非 Git backup。
- 最终 gateway/nginx active，首页和 `/health` 200，未登录 `/api/auth/me` 401，新资源 200 且 MIME 正确；浏览器访问 `/admin/conversations` 正常挂载，无登录态显示登录页，控制台无 warning/error。gateway 新进程 PID `940838`、`Result=success`、`NRestarts=0`。

## 2026-07-16：明细、删除、上传图标替换（✅ 已部署）

- 前台与管理后台使用用户提供的透明 PNG 替换文件明细、现有图标式删除和上传入口；其它图标、接口与业务逻辑保持不变。
- 按三张源图不同透明边距分别校准视觉尺寸：明细 16px、删除 20px、上传 22px，删除确认 26px，上传拖拽区 38px。
- 根据生产截图将删除图标统一左移 1px 做光学居中，尺寸和按钮布局保持不变。
- `npm run build` 与 `git diff --check` 通过，最终生产资源更新为 `index-BLPD6R_W.js` / `index-BqH4Zk13.css`，生产后台挂载和浏览器控制台正常。
- staging 使用 `/usr/local/lib/agent-deploy/staging/2026-07-16/icon-detail-delete-upload-20260716_171957`，部署完成后已清理；仅修改 Git 内容和可重建 dist，未产生非 Git backup，未重启 gateway，未 reload nginx。

## 2026-07-16：工作面板推理步骤概括（✅ 已部署）

- 右侧“推理步骤”不再直接展示模型 `reasoning.available` 流式片段、过程消息或回答正文，改为根据现有任务状态和工具调用归纳任务级里程碑。
- 重复工具按公开资料检索、网页核对、知识库查询、业务数据查询、任务文件分析等类别去重；连同任务分析、结果整理和回答生成，最多展示 6 个大步骤，并区分进行中、完成和失败状态。
- 本次只修改该步骤卡片的数据投影和状态样式；中间推理流、SSE、后端事件、回答播放、工具/MCP、知识库命中及模型状态保持不变。
- `git diff --check` 和前端构建通过，资源为 `index-5r7oozJA.js` / `index-D-UXKz_c.css`；未重启 gateway、未 reload nginx、未产生非 Git backup。

## 2026-07-16：模型回填与角标精简（✅ 已部署）

- 修复模型编辑器直接使用列表数据导致已保存 Base URL 为空：新增管理员单模型详情接口，点击编辑时实时读取脱敏连接配置；API Key 仍不回显，留空保存保留原凭据。
- 对话、Embedding、Rerank 模型新增/编辑页统一移除“倍率/角标”和“角标文字”，创建和更新请求不再提交这两个展示字段。
- 前台首页与任务追问区的模型选择器同步移除角标和倍率，只保留图标、名称及选中状态。
- 生产 `py_compile` 和单模型详情权限/脱敏测试 `2/2` 通过；前端资源为 `index-COiBcHLq.js` / `index-86QOG5-1.css`，最终 MIME 与浏览器挂载正常。已重启 gateway，未 reload nginx，仅修改 Git 内容和可重建 dist，未产生非 Git backup。

## 2026-07-15：技能管理二级分类（✅ 已部署）

- 修正首版按旧 `category` 推断领域造成的误分类：逐项核对生产实际 63 个技能的名称、描述和原始目录，最终为水务业务 11、通用能力 33、平台工具 18、待分类 1；污泥膨胀诊断、水质趋势分析等已正确归入水务。
- 一级领域改为分类栏右侧下拉框，左侧只保留一行二级分类标签并复用原一级样式；切换领域后动态显示对应场景和数量。
- “全部领域”只保留“全部分类”并全量展示，不支持跨领域二级筛选；分类管理只在选择水务、通用或平台工具后启用。
- 水务二级分类为工艺运行、水质监测、环保合规、设备运维、报告交接；未知技能统一进入待分类，不再根据模糊字段猜测。
- 分类管理与当前一级领域联动，只显示、添加、改名和删除该领域的二级分类；目录新增 `skillCategoryDomains` 和 `skillClassificationOverrides` 兼容字段，新建或迁移技能会保存明确归类。
- 技能来源从分类体系中独立出来，统一为“后台自建 / 平台预置”；卡片同时显示领域、场景和来源，搜索与来源筛选可叠加使用。
- `npm run build`、层级目录契约测试和本地分类管理联动验收通过；生产资源更新为 `index-CwPx5clY.js` / `index-D8szCkqY.css`，未重启服务、未 reload nginx、未产生非 Git backup。

## 2026-07-15：知识库原文件双栏预览（✅ 已部署）

- 后台知识库“文件明细”由弹窗改为页内双栏工作区：左侧文件列表与搜索，右侧选中文件的原始内容和下载入口。
- PDF 原样内嵌，TXT/MD/CSV 以纯文本查看；DOCX/XLSX 明确降级为原文件下载。上传、删除、重建索引等原有操作保留。
- 新增管理员原文件接口 `GET /api/kb/{kb}/documents/{doc_id}/file`，按 `namespace + kb_name + doc_id` 隔离并限制在 KB 原文件目录内；预览和下载均通过带鉴权请求头的 Blob 获取，不在 URL 暴露身份。
- Vue SFC 解析与唯一一次前端构建通过；生产 `py_compile` 和新增测试 `5/5` 通过。生产资源更新为 `index-vCAomZgg.js` / `index-B3GrLV81.css`，gateway 新进程 PID `537085`，服务、资源 MIME、关键接口和浏览器加载正常。
- staging 已清理；仅修改 Git 跟踪源码、测试和 release 文档，未产生非 Git backup，未 reload nginx。

## 2026-07-15：前台输入框回车发送（✅ 已部署）

- 首页任务输入框和任务页追问输入框统一改为 Enter 直接发送、`Shift+Enter` 换行。
- 输入法处于候选词组合状态或浏览器报告 `keyCode=229` 时不发送，避免中文选词被误提交。
- 发送按钮、空内容、附件上传和运行中并发保护保持不变；无后端 API、配置或数据变更。
- `npm run build` 通过，生产主资源更新为 `index-CH35SiZx.js`；资源/MIME、关键接口和浏览器检查正常，staging 已清理，未重启服务且未产生非 Git backup。

## 2026-07-15：概览模型名称按目录标准归一（✅ 已部署）

- 修复“模型调用占比”按原始字符串大小写分别统计，导致 `deepseek-v4-pro` / `Deepseek-V4-Pro`、`kimi-k2.6` / `Kimi-K2.6` 重复展示的问题。
- 聚合键使用 `casefold()` 合并，展示名称严格取后台模型目录的 `model` 原值；不强制改写模型 ID 大小写，避免影响模型管理与 Provider 连接。
- 历史 Run 指标、模型配置、Provider 和凭据均不改写；新增接口合约测试覆盖大小写合并与标准名称选择。
- 生产 `py_compile` 与相关测试 `12/12` 通过；重启后 gateway 新进程无错误，服务与关键接口正常。临时 staging 已清理，未产生非 Git backup。

## 2026-07-15：回答 ECharts 图表（✅ 已部署）

- 回答图表右上角新增下载按钮，使用 ECharts 画布导出 2 倍像素、白色背景 PNG；文件名取图表标题并清理非法字符，按钮本身不进入图片。
- 图表画布和操作按钮改为分层容器，实时回答、历史对话与自动化结果共用；本地样例按钮位置、画布尺寸和点击运行正常，生产资源更新为 `index-DPuPHfMk.js` / `index-C8CvyXjV.css` / `answerChartRuntime-CvBwvmlO.js`。
- 图表文字清晰度优化：中文字体栈与页面对齐，坐标轴、图例和饼图标签使用 `13px / 600`，单位 `12px / 600`，标题 `16px / 700`，并加深辅助文字颜色；不新增字体资源。生产资源更新为 `index-yo1_o_1u.js` / `answerChartRuntime-Dlwg5tIn.js`，验证正常且未重启服务。
- 首次真实提问发现模型将合法饼图协议放进 `json` 围栏，前端因只识别 `echarts/chart` 而显示为代码块；现兼容 `echart`、`json`、`application/json` 和空围栏，通用围栏仍须完整通过图表协议校验，普通 JSON 不会误转。兼容测试与构建通过，生产主资源更新为 `index-aQl7Xskv.js`，未重启服务。
- 前台新增受控 `echarts` JSON 协议，支持柱状图、折线图和饼图；模型只提供数据结构，前端完成校验和 option 映射，不执行模型生成的 HTML、函数或任意 ECharts 配置。
- ECharts 运行时仅在最终回答确实包含合法图表时动态加载；实时回答、历史对话和自动化结果共用渲染链路，并在 DOM 更新或卸载时销毁实例。
- 图表支持响应式尺寸、ARIA 描述和错误回退；回答中的 Markdown 图片同步增加自适应宽度，避免超出内容区。
- TL-Agent prompt 增加使用时机、严格 JSON 示例与数据真实性要求：仅在趋势、差异或构成更适合图形表达时使用，禁止编造、补齐或推测数值。
- 本地前端构建、图表结构校验及桌面/移动端浏览器样例通过；生产后端 `py_compile` 与相关测试 `11/11` 通过。
- 生产资源更新为 `index-BElhZPxw.js` / `index-CfF8Nw7n.css`，图表运行时为 `answerChartRuntime-kj6vu_aa.js`；公网资源、MIME、浏览器控制台、服务和关键接口验证正常。
- 临时 staging `/usr/local/lib/agent-deploy/staging/2026-07-15/answer-echarts-20260715_111023` 已清理；仅修改 Git 跟踪内容和可重建 dist，未产生非 Git backup。

## 2026-07-15：部署备份策略收口与历史清理（✅ 已完成）

- 恢复策略改为 Gitee 管理可重建源码，`backups` 只保存 `.env`、Hermes 运行状态、凭据、nginx/systemd/MCP 和实际变更的数据；前端 dist 不再备份，回滚时从 Gitee 重新构建。
- staging 仅作为临时上传/构建目录，任务成功后立即清空，不再作为长期交接或恢复来源；Codex 不自动创建分支、提交或推送。
- 新建运行基线 `/usr/local/lib/agent-deploy/backups/runtime-baseline-20260715_103443`，记录后端 `6f04219`、前端 `cd2aa7e`，压缩包约 31.5MB、958 个条目，SHA-256/gzip/必需路径/排除项验证通过。
- staging 从约 1.1GB 清空；backups 从 811MB 收口到约 449MB，只保留 `.gitkeep`、运行基线和 419MB XMRig 安全事件证据，合计释放约 1.46GB。服务、接口和 Git 状态正常。

## 2026-07-15：回答 Markdown 与视觉标识规范（✅ 已部署）

- TL-Agent 全局 prompt 新增最终答案格式规则：除一句话简单回答外，使用 Markdown 二/三级小标题、关键内容加粗、列表和必要表格，改善不同模型/专家输出结构不一致的问题。
- 小标题或关键提示使用少量语义化 emoji/图标标识，每区块最多一个且不堆叠；Markdown 图片只允许使用真实、公开可访问的相关 URL，禁止编造地址、装饰图或占位图。
- 用户明确要求纯文本、JSON、代码、表格或其他格式时仍以用户要求为准；不修改前端 renderer、CSS、SSE 或 run API。
- staging `/usr/local/lib/agent-deploy/staging/2026-07-15/answer-markdown-format-20260715_094550`；backup `/usr/local/lib/agent-deploy/backups/answer-markdown-format-20260715_094550`。`py_compile`、prompt 合约测试、用户支持测试和生产健康检查通过；源码与文档保留未提交。

## 2026-07-15：回答恢复严格逐字播放（✅ 已部署）

- 正式回答改为固定每 28ms 消费 1 个 Unicode 字符，取消队列积压提速和 run 完成后约 6 帧追平；SSE delta 或最终 output 均进入同一逐字队列。
- 自动化“立即运行”的实时回答同步接入单字队列，移除 delta 直接拼接和完成态整段覆盖，避免遗漏路径继续批量输出。
- reasoning 保持原自适应批量策略；回答操作栏仍在队列清空后出现，失败/取消的异常 flush 行为、后端 API、历史记录与重试逻辑不变。
- 本地 `npm ci`、`npm run build`、`git diff --check` 和浏览器构建预览通过；生产资源更新为 `index-DS7JA_T7.js` / `index-qGQsMJQ7.css`。
- staging `/usr/local/lib/agent-deploy/staging/2026-07-15/answer-fixed-interval-20260715_090759/dist`；backup `/usr/local/lib/agent-deploy/backups/answer-fixed-interval-20260715_090759`。公网资源、MIME、控制台、服务和关键接口验证正常；源码与文档保留未提交，由维护者按需提交。

## 2026-07-14：Tavily 搜索与网页提取（✅ 已部署）

- 生产 `web.search_backend` 与 `web.extract_backend` 已同时切换为 `tavily`，替代只支持搜索的免费 Bing/ddgs 后端；复用项目内置 Tavily provider，无 Python 源码、前端或 API 合约变更。
- `/data/project/ai/app/.env` 中的 `TAVILY_API_KEY` 已取消注释并由 gateway 加载，文件保持 `0600 root:root` 且不进入 Git；行为配置仍位于 `.hermes/config.yaml`。
- 真实 `web_search_tool` 返回成功；真实 `web_extract_tool` 可提取 `https://example.com` 正文。Tavily 对 `https://www.tsingluo.cn` 本次仍返回 `Failed to fetch url`，属于第三方抓取节点对特定站点的限制，不是 provider 配置或能力缺失。
- staging `/usr/local/lib/agent-deploy/staging/2026-07-14/tavily-web-20260714_175646`；backup `/usr/local/lib/agent-deploy/backups/tavily-web-20260714_175646`。`hermes-gateway`、nginx active，HTTPS 首页与健康检查 200，未登录 `/api/auth/me` 401。

## 2026-07-14：生产源码 Git 收口与 Gitee 交接（✅ 已完成）

- 当前生产后端 `/data/project/ai/app` 与前端 `/data/project/ai/web` 已分别对齐 Gitee 私有仓库 `master`，两个生产工作区均为 clean；后续可直接在生产机按任务分支修改、验证、提交和推送。
- 后端 Gitee `master` 以当前生产源码快照重建，旧 2026-07-10 `v8` 保存在 `legacy-master-20260710`；前端从旧 `master` 正常快进。两仓库均保留 `prod-2026-07-14` 标签。
- Git 仅保存可重建源码、发布文档和 `deploy/hermes-home/plugins/kb-search`；`.hermes`、venv、node_modules、dist、用户目录、数据库/MCP 密钥、二进制及历史部署备份均不入库。
- 中文 `README.zh-CN.md` 仅在“快速安装”内新增 TL-Agent 生产部署小节，记录 `/data/project/ai` 目录、Python/Node 依赖、systemd、nginx、构建和鉴权验证要求，其余上游 README 内容保持不变。
- 回滚点：`/usr/local/lib/agent-deploy/backups/source-reconcile-20260714_145006`；源码包和旧 `.git` 均有 SHA-256 校验。Gitee 新分支经全新克隆复验，后端 `py_compile`、`10 passed`，前端 `npm ci` 与 `npm run build` 通过，资源仍为 `index-BTKwjb9D.js` / `index-qGQsMJQ7.css`。
- 本次不改变运行代码、配置或数据，不重启服务；收口后 `hermes-gateway`、nginx active，HTTPS 首页 200，未登录 `/api/auth/me` 401。

## 2026-07-13：免费 Web 搜索固定 Bing 后端（✅ 已部署）

- `ddgs 9.14.4` 的默认 `auto` 会选择 Startpage、Brave、Google、Yahoo 等搜索端点；生产网络对这些端点存在 DNS 污染、超时或路由不可达，单次失败约 20–25 秒，模型连续调用时会额外等待约一分钟。
- `ddgs 9.14.4` 自带的 Bing 引擎默认 disabled，强制注册后其 TLS 客户端仍偶发 `SelectedUnofferedKxGroup`；现保留 `ddgs` provider 槽位和工具合约，但网络实现改用项目已有的 `httpx + lxml` 直连并解析 Bing，中文查询使用中文区域参数。
- Bing 网络调用增加进程内串行锁和 60 秒失败冷却；第一次网络失败后，同一 gateway 进程中的重复调用立即返回冷却错误，不再连续承担完整网络超时。
- 过滤 Bing 偶发返回的无 URL 占位项；全部结果为空时返回明确失败，允许模型改用其它关键词快速重试，不把不可用结果误报为成功。
- `ddgs` 仍是 search-only provider；`web_extract` 不在本轮伪造或降级实现，后续需要 Tavily、Exa、Firecrawl 或 Parallel 等支持提取的 provider。
- staging `/usr/local/lib/agent-deploy/staging/2026-07-13/ddgs-bing-20260713_174438`；backup `/usr/local/lib/agent-deploy/backups/ddgs-bing-20260713_174438`。

## 2026-07-13：回答延迟三项优化（✅ 已部署）

- 辅助模型自动链新增本地凭据预检：生产未配置 OpenRouter key 和 Nous 认证时，在进入 provider resolver 前直接跳过，消除每 60 秒重复的误导性 payment/credit 告警与无效回退；显式指定 provider 仍保留原诊断行为。
- `/v1/runs` 通过 ContextVar 注入本轮原始用户问题；`kb_search` 的 `query` 缺失或仅空白时自动使用该问题，显式 query 保持不变，且运行结束后上下文清空，不跨会话串值。
- 前端 reasoning/answer 打字机改为 `requestAnimationFrame` + 自适应批量消费，不再每次 `Array.from().shift().join()` 重建整个队列；积压越多批量越大，run 完成后约 6 帧追平，回答操作栏仍只在队列清空后显示。
- 后端隔离配置完整回归 `223 passed`；`py_compile`、本地及生产 `npm run build` 通过。生产新资源 `/assets/index-BTKwjb9D.js`，浏览器加载无控制台错误。
- staging `/usr/local/lib/agent-deploy/staging/2026-07-13/response-latency-20260713_162447`；backup `/usr/local/lib/agent-deploy/backups/response-latency-20260713_162447`。`hermes-gateway`、nginx active，HTTPS 首页/健康检查/新资源 200，未登录 `/api/auth/me` 401。

## 2026-07-13：XMRig 安全事件取证、止损与持久化审计（✅ 第一、二阶段完成）

- `/etc/fail2ban/fail2ban` 已确认为伪装的 `XMRig 6.26.0` Monero 矿机，使用全部 4 核并外联 TCP/44444；同源 `/etc/fail2ban.gz` tar 载荷也已识别。
- 证据、SSH/认证日志、原文件和完整审计结果保存于 `/usr/local/lib/agent-deploy/backups/security-incident-xmrig-20260713_154124`，目录 700、证据 600/受目录保护，并生成 SHA-256 清单。
- 矿机 PID `1868313` 已停止且未复活；二进制、配置、压缩载荷移入 `quarantine/`，原 `/etc` 路径不再存在恶意文件。
- 已阻断矿池、TCP/44444、初始可疑来源和审计期间持续暴力破解来源；`security-incident-blocks.service` enabled/active，规则重启可恢复。
- SSH 已关闭 password/keyboard-interactive，root 只允许已验证的 ED25519 公钥；`sshd -t`、reload 和新的 BatchMode 公钥登录均通过。
- 审计未发现额外 UID 0 账号、额外 root key、cron/timer/service 持久化、第二个矿机副本、异常近期 SUID、`ld.so.preload` 注入或核心可执行文件替换。
- CPU 从约 395% 恢复到正常业务水平，load 从约 4 降至约 1；`hermes-gateway`、nginx、ssh active，HTTPS 首页和 `/health` 200，未登录 `/api/auth/me` 401。
- 第三、第四阶段的凭据轮换与干净系统迁移尚未执行，待后续决策。

## 2026-07-13：回答结束操作栏（✅ 已部署）

- 每条成功回答在逐字输出队列完全结束后显示复制、喜欢、不喜欢、导出、重试 5 个图标，作为明确的回答完成标志；运行中不显示。
- 复制只取当前回答，赞踩互斥并随对话保存，导出复用原完整对话下载并从右上角移至回答末尾，重试在当前对话中按原问题新增一轮且禁止并发。
- 前端中英文 tooltip/无障碍名称、成功态、选中态和禁用态已补齐；未修改后端 API、Session、SSE 或 run 合约。
- staging `/usr/local/lib/agent-deploy/staging/2026-07-13/answer-actions-20260713_150336`，backup `/usr/local/lib/agent-deploy/backups/answer-actions-20260713_150336`；生产资源 `index-Bol247AX.js` / `index-qGQsMJQ7.css`。
- 本地与生产构建通过，HTTPS 首页/新 JS/新 CSS/健康检查均为 200，`hermes-gateway` 与 nginx active。

## 2026-07-13：滚动条目标修正与前后端冗余清理（✅ 已部署）

- `#8b8b8b` 不是颜色覆盖：此前滚动条规则绑定在不滚动的 `.conversation`，实际滚动容器是 `.task-screen .workbench`，浏览器因此显示系统原生深灰滚动条。
- 已将 Firefox/WebKit 规则迁移至 `.workbench`；生产 CSSOM 确认常态色为 `#f3f4f6`、悬停色为 `#dde2e8`，资源为 `index-Cfxf8_dk.js` / `index--ihI2Eo8.css`。
- 前端删除无引用导入及无调用者的旧 `runJobNow()`；后端删除 `_call_tool_async()`、`_utc_iso_from_ts()` 和已废弃的 `_require_web_user_key()`。只清理有静态证据的死代码。
- 后端用户支持测试已改用真实临时 SQLite Session/Cookie，并新增 header 伪造身份返回 401 的断言；服务器结果 `10 passed, 10 warnings in 1.28s`。
- 运行代码 staging `/usr/local/lib/agent-deploy/staging/2026-07-13/scrollbar-target-dead-code-20260713_143720`，backup `/usr/local/lib/agent-deploy/backups/scrollbar-target-dead-code-20260713_143720`；测试文件使用独立同日 staging/backup。生产 `py_compile`、前端构建、HTTPS 首页/健康检查均通过，`hermes-gateway` 与 nginx active。

## 2026-07-13：回答区对齐内容右边界与滚动条再浅（✅ 已部署）

- 回答消息从固定 1024px 上限改为 `width: 100%; max-width: none`，随对话内容区铺满，右边界对齐用户提问气泡所在的内容边界。
- 对话滚动条常态最终使用 `#f3f4f6`，Chrome/Edge 悬停为 `#dde2e8`，Firefox 同步。
- 常态色最终部署 staging `/usr/local/lib/agent-deploy/staging/2026-07-13/scrollbar-f3f4f6-20260713_140426`；本地/生产构建通过，最新资源 `index-llTaHHTA.js` / `index-B06d1lkN.css`，HTTPS 资源正常。

## 2026-07-13：回答区放宽与对话滚动条浅色化（✅ 已部署）

- 浅色主题回答消息由 896px 放宽到 1024px，并设置 `width: 100%`，过程面板和正文统一覆盖用户标注的阅读宽度。
- 对话滚动条补齐 Chrome/Edge WebKit 样式；滑块常态 `#d1d5db`、悬停 `#bfc5cc`，Firefox 同步使用浅灰滑块。
- staging `/usr/local/lib/agent-deploy/staging/2026-07-13/answer-width-scrollbar-20260713_134133`，备份 `/usr/local/lib/agent-deploy/backups/answer-width-scrollbar-20260713_134133`；本地/生产构建通过，最新资源 `index-CIvQaP0p.js` / `index-BmEVcx9X.css`，HTTPS 资源正常。

## 2026-07-13：回答头像统一为品牌 Logo（✅ 已部署）

- 回答消息头不再硬编码机器人 `workbuddy-mark.svg`，实时回答和历史示例均复用左上角的 `brand.logoDataUrl`，未配置时才使用原 SVG 兜底。
- 回答头像保持 32×32，使用 `object-fit: contain` 并取消圆形裁切，完整显示现有 WebP 品牌标志。
- staging `/usr/local/lib/agent-deploy/staging/2026-07-13/assistant-brand-logo-20260713_125242`，备份 `/usr/local/lib/agent-deploy/backups/assistant-brand-logo-20260713_125242`；本地/生产构建通过，最新资源 `index-37TqNqHQ.js` / `index-z1BXvzB9.css`，HTTPS 资源正常。

## 2026-07-13：任务页追问输入框与初始页对齐（✅ 已部署）

- 修复初始页 `.composer-panel` 与任务页 `.followup-composer` 使用不同尺寸导致发送后输入框明显缩小的问题。
- 追问框对齐为 964px 宽、151px 最小高度、18px 内边距、64px 文本区和 42px 工具栏；响应式上限保持 `calc(100% - 48px)`。
- staging `/usr/local/lib/agent-deploy/staging/2026-07-13/followup-composer-align-20260713_122358`，备份 `/usr/local/lib/agent-deploy/backups/followup-composer-align-20260713_122358`；本地/生产构建通过，最新资源 `index-DdCZwPuo.js` / `index-BTlPCvKY.css`，HTTPS 页面与 CSS 正常。

## 2026-07-13：可见思考中文提示增强（✅ 已部署）

- 针对 `deepseek-v4-pro` 偶发输出英文 reasoning，将中文规则提升到临时 system prompt 首段并标记最高优先级，明确覆盖每个 reasoning/thinking delta。
- 英文工具 schema、搜索结果、网页内容和内部草稿必须先改写为中文；显式禁止 `The user is asking`、`Let me search` 等英文规划句式，专有名词、URL、工具名和代码可保留英文。
- SSE 仍原样透传，不做翻译或过滤，因此保持真实 reasoning；提示词增强能提高中文概率，但不提供 100% 协议级保证。
- staging `/usr/local/lib/agent-deploy/staging/2026-07-13/reasoning-language-prompt-20260713_113632`，备份 `/usr/local/lib/agent-deploy/backups/api_server.py.bak.20260713_113632.reasoning-language-prompt`；生产 `py_compile`、运行 prompt 断言、HTTPS 首页/健康检查均通过，`hermes-gateway` 与 `nginx` active。

## 2026-07-13：免费 Web 搜索与前台运行审批（✅ 已部署）

- 排查两次“结合网上公开资料”失败：生产未配置 Web 搜索 provider，模型错误降级到 `kb_search`、`search_files` 和需审批的 `execute_code`；主聊天审批 UI 未接入，导致一轮显示“未知错误”、另一轮显示 `.hermes` 权限错误。
- 生产安装免费、无需 API Key 的 `ddgs 9.14.4`，设置 `web.search_backend: ddgs`；保留 `/data/project/ai/app/.hermes` 的 `root:root 0700` 安全边界，不以放宽权限修复错误搜索范围。
- 前台接入运行审批弹窗，支持拒绝、仅本次允许、本次任务允许；审批接口会抛出真实 HTTP 错误，run 最终错误优先于较早工具错误。
- staging `/usr/local/lib/agent-deploy/staging/2026-07-13/web-search-approval-20260713_110206`，备份 `/usr/local/lib/agent-deploy/backups/web-search-approval-20260713_110206`；后端 provider `py_compile`、本地/生产前端构建均通过。
- 生产真实 `web_search_tool` 返回 `success: true`；最新资源 `/assets/index-bjF-XqD9.js`、`/assets/index-DlfFUg1i.css`；`hermes-gateway`、`nginx` active，HTTPS 首页/健康检查/新资源均正常。

## 2026-07-12：服务端 Session 登录鉴权（✅ 已部署）

- 公网生产鉴权从“前端声明 `X-Hermes-Session-Key` 工号”切到服务端 session：`/api/auth/login` 使用工号 + 密码登录，后端签发 `hermes_session` HttpOnly/Secure/SameSite=Lax cookie，有效期 7 天；新增 `/api/auth/me` 与 `/api/auth/logout`。
- 新增 `/data/project/ai/app/.hermes/web_auth.sqlite3`，保存 `web_sessions` 与 `login_failures`；密码哈希使用 PBKDF2-SHA256，写入 `web_users.json.password_hash`，接口只返回 `password_configured`，不回传 hash。
- `X-Hermes-Session-Key` 长期保留但只用于 memory scope / 兼容传参，不再作为鉴权凭据。`/v1/runs`、run 状态/SSE/审批/停止、历史对话、我的技能、偏好、反馈、附件、自动化任务等用户数据接口均按 session 当前用户隔离。
- 管理员权限改为 session 当前用户 + `HERMES_WEB_ADMINS` 白名单；后台用户管理新增“重置密码”，新增用户必须设置初始密码；停用/删除用户会清理该用户 session，实现立即踢下线。
- 前台登录页改为“工号 + 密码”，启动时用 `/api/auth/me` 恢复登录，不再把 `hermes_uid/hermes_uname` 存 localStorage；后台登录页改为“管理员工号 + 密码”，登录后要求 `is_admin=true`。
- 生产部署：staging `/usr/local/lib/agent-deploy/staging/2026-07-12/session-auth-20260712_223700`，备份 `/usr/local/lib/agent-deploy/backups/*20260712_223700.session-auth`，后端 `py_compile` 通过，前端 `npm run build` 通过，最新 JS `/assets/index-RzqtxBaR.js`。
- 验证：未登录 `/api/auth/me` 返回 401；未登录但伪造 `X-Hermes-Session-Key: admin` 调 `/v1/runs` 返回 401；`admin` 正确密码登录 200；测试用户带伪造 header 启动 run 后 owner 仍为测试用户，管理员读取该 run 返回 403，测试用户读取返回 200；重置密码后旧密码 403、新密码 200；停用测试用户后旧 session 失效；弱密码创建返回 400 `weak_password`；`hermes-gateway` 与 `nginx` active。

## 2026-07-12：前台真实思考 SSE 链路（✅ 已部署）

- 撤回上一版前端本地固定进度文案方案，恢复 `/data/project/ai/web/src/App.vue` 并重新 `npm run build`，当前生产前端回到 `index-B2vjhHbp.js`；生产源码和 dist 均不再包含“已收到问题，正在创建任务。”等假进度逻辑。
- 后端补通真实 reasoning 链路：`gateway/platforms/api_server.py` 新增 `_reasoning_progress_callback()`，把 `AIAgent.reasoning_callback(text)` 桥接成现有 SSE `reasoning.available` 事件；`_create_agent()` 与 `_run_agent()` 增加 `reasoning_callback` 参数透传。
- 前端未新增 fake timer；为适配 DeepSeek token 级 reasoning delta，`prototype-front-2/src/App.vue` 新增 `appendReasoningProcess()`、`reasoningQueue` 和打字机定时器，把连续 `reasoning.available` 追加到上一条 `think` 过程项，并以约 28ms/字显示到回答区。过程面板保持默认折叠；回答区新增 `live-reasoning`，运行中统一显示“正在思考”：有真实 reasoning 时逐字展示，首段 reasoning 尚未到达时显示“等待模型输出思考过程...”，不再露出“正在执行，请稍候…”。生产前端最新 JS 为 `/assets/index-BEa4arhd.js`，最新 CSS 为 `/assets/index-_Qvlur4T.css`。
- 后端 TL-Agent 身份提示补充中文 reasoning 要求：可见 reasoning/thinking 必须使用简体中文，英文思考草稿应改写为中文后再输出为可见思考内容；生产实测 `deepseek-v4-pro` run `run_b866b5fac0c743658862714ff3ed55b5` 收到中文 reasoning：“这是第一个问题非常简单直接。1+1等于2。”
- 正式回答也改为逐字显示：`message.delta` 入 `answerQueue`，约 22ms/字写入 `answer`；`run.completed` 的完整 output 只作为未收到流式 delta 时的兜底，避免覆盖已流式输出的回答。
- `/v1/runs` 用户态鉴权补齐：启动 run 必须是已登记且启用的前台用户；run 状态、SSE、审批、停止接口校验请求工号等于 run owner。验证：未登记工号启动返回 403；`u1001` 的 run `run_76e665d4631945ba8ba08f0b64a7c76b`，`u1002` 读取返回 403，`u1001` 读取返回 200。
- 生产部署：staging `/usr/local/lib/agent-deploy/staging/2026-07-12/reasoning-sse/api_server.py`，备份 `/usr/local/lib/agent-deploy/backups/api_server.py.bak.20260712_165036.reasoning-sse`，`py_compile` 通过后覆盖 `/data/project/ai/app/gateway/platforms/api_server.py` 并重启 `hermes-gateway`。
- 验证：`hermes-gateway` 与 `nginx` active，`https://ai.tsingluo.cn/api/models` 正常；服务器内直接调用桥接函数，输入 `thinking text` 输出 `("reasoning.available", "_thinking", "thinking text", None)`；真实 `deepseek-v4-pro` 探测 run `run_cd7b08a4834e44b299164040f135996c` 收到多条 `reasoning.available`、`message.delta` 和 `run.completed`。

## 2026-07-10：nginx 共享 AI 入口配置（✅ 已部署）

- 为避免新增端口时重复复制 `/api`、`/v1`、`/ai` 和 SPA fallback 配置，新增 `/etc/nginx/snippets/tl-agent-locations.conf`，集中管理 TL-Agent 路径规则。
- 80 默认站点 `/etc/nginx/sites-enabled/default` 现在只保留 `listen/root/index`，并 `include /etc/nginx/snippets/tl-agent-locations.conf`；8888 HTTPS 站点 `/etc/nginx/sites-enabled/ai.conf` 只保留 `listen/server_name/ssl/root/index`，同样 include 共享 snippet。
- 以后新增端口仍需在 nginx 和云平台显式监听/放行该端口，但只需新建极薄 server block 并 include 共享 snippet，不再手工复制整段 location，避免再次漏配 API 反代导致 405。
- 备份点：`/usr/local/lib/agent-deploy/backups/*.bak.20260710_174504.dedupe-ai-locations`。验证：`nginx -t` 通过，80 与 8888 的 `/ai/`、`/ai/admin`、`/api/models` 正常，8888 登录 `u1001/u1001` 返回 200，`nginx` 与 `hermes-gateway` active。

## 2026-07-10：HTTPS 8888 反代修复（✅ 已部署）

- 现象：`https://ai.tsingluo.cn:8888` 可以加载前端登录页，但用户登录显示 `登录失败 405`。
- 根因：8888 的 nginx server block 只有静态 `location /`，缺少 `/api/` 与 `/v1/` 反代；浏览器的 `GET /api/*` 实际拿到 `index.html`，`POST /api/auth/login` 被静态站点处理并返回 405。
- 修复：`/etc/nginx/sites-enabled/ai.conf` 补齐 `/api/`、`/v1/` 代理到 `127.0.0.1:8642`，并保留 `/ai` 前缀入口；`nginx -t` 通过后 reload。
- 备份点：`/usr/local/lib/agent-deploy/backups/ai.conf.bak.20260710_173334.add-8888-api`。
- 验证：8888 `/api/users` 返回后端 JSON；服务器本地 Python 请求 `POST https://127.0.0.1:8888/api/auth/login`，`u1001/u1001` 返回 200 与 `web_user` 数据；`nginx` 和 `hermes-gateway` active。

## 2026-07-10：AI 前缀访问上下文（✅ 已部署）

- 服务器 80 端口新增 `/ai` 访问上下文：`/ai` 301 到 `/ai/` 并进入前台，`/ai/admin` 返回同一份前端入口并由前端挂载后台；原 `/`、`/admin`、`/api`、`/v1` 保持可用。
- 前端入口 `src/main.js` 增加 `window.location.pathname.startsWith("/ai/admin")` 判断，避免 `/ai/admin` 被识别为用户端前台。
- nginx 默认 80 站点和 `ai.tsingluo.cn` 站点均新增 `/ai` 前缀匹配，`try_files $uri $uri/ /index.html`；首次写入时 `$uri` 被本地 shell 展开为空导致 `/ai/` 301 到 `/`，已修正并 reload。
- 前端 `npm.cmd run build` 通过，最新构建产物为 `index-tq8sdUN8.js` / `index-Cp5pk9yD.css`，已覆盖 `/data/project/ai/web/dist`。备份点：`/usr/local/lib/agent-deploy/backups/web-dist.bak.20260710_164700.tar.gz`；nginx 配置备份点：`default.bak.20260710_164719`、`ai.conf.bak.20260710_164719` 及 `*.fix-uri`。
- 服务器内侧验证：`/ai` 301，`/ai/` 200，`/ai/admin` 200，`/assets/index-tq8sdUN8.js` MIME 正常，`/api/models` 正常，`nginx` 与 `hermes-gateway` active。公网 80 是否能访问仍取决于云平台安全组/NAT/HTTP 策略是否真正转发到本机 nginx。

## 2026-07-10：技能回退确认弹窗精修（✅ 已部署）

- 后台技能编辑页点击“回退到此版本”后，确认弹窗打开期间隐藏编辑页目录导航，避免“基础信息 / 技能正文 / 可用工具 / 数据库授权 / 版本历史”继续出现在确认层后方。
- 技能回退确认弹窗从 420px 放宽到 560px，主确认文案和说明文案改为单行显示，解决技能 ID 与版本号中英文混排时正文换行的问题。
- 版本历史列表拆成“查看内容”和“回退”两个动作：默认恢复为全宽版本列表；点击“查看内容”后切换到该版本的满区内容预览页，展示该版本的描述、数据库授权和正文，不改变当前生效版本；点击“回退”才弹确认并调用回退接口，避免误判每个版本内容都一样。
- 未修改后端接口、技能版本数据结构或回退逻辑；仍复用现有 `GET /api/skills/{name}/versions` 与 `POST /api/skills/{name}/rollback`。后端新增契约测试覆盖创建 v1、保存 v2、回退 v1 后 `/api/skills` 返回的 `version/description/content/database_bindings/database_scopes` 均恢复为 v1 快照。
- 后端顺手清理 v3 数据库管理迁移后退化的旧 Skill 嵌入式数据库直连代码：删除 `metadata.hermes.database_connections` 读路径、`skill-db-*` 动态 MCP 物化、`runtime/skill-databases/<skill>.json` 同步和公开脱敏回传逻辑；现行 `database_bindings/database_scopes` 中心 profile 绑定与 `_reload_skill_database_mcps` 活跃刷新逻辑保留。
- 模型管理补齐删除和改 ID：除 `Auto` 外后台模型列表均显示删除入口；后端允许删除默认/迁移来源模型并写入 tombstone，避免下次读取默认清单又恢复；编辑模型时 `模型 ID` 不再只读，后端 `PUT /api/models/{old_id}` 支持保存为新 ID、校验重名，并在重写连接时清理旧 `custom:web-*` provider。
- 前台 `/v1/runs` 统一追加 TL-Agent 产品身份提示：面向用户必须自称“TL-Agent，由清洛数字开发的水务 Agent”；只有用户明确询问技术底座/二次开发来源时，才说明基于 Hermes 二次开发，避免直接回答“我是 Hermes”。
- 前台对话框输入区的已选技能标签右侧新增小 `×`，点击即可取消该技能；已选知识库也同步显示在输入区标签带中，使用淡绿色样式与技能区分，底部知识库选择器保留用于选择/切换。
- 后台专家管理卡片对齐技能管理/工具管理：专家卡片网格从自动 4 列改为桌面 3 列，统一卡片列宽、间距、滚动容器和最小高度；取消专家页单独固定 205px 行高，避免视觉上比前面模块更窄更小。
- 前端 `npm.cmd run build` 通过，最新构建产物为 `index-B2vjhHbp.js` / `index-Cp5pk9yD.css`；前后端 `git diff --check` 通过；服务器 `py_compile` 通过并已部署生产。备份点：后端 `/usr/local/lib/agent-deploy/backups/api_server.py.bak.20260710_133712`，最新前端 `/usr/local/lib/agent-deploy/backups/web-root.bak.20260710_141221.tar.gz`。发布后 `hermes-gateway` active，`/health` 200，`/` 与 `/admin` 200，新 JS/CSS MIME 正常。生产 API 已删除废弃模型 `hy3-preview`，删除后 `/api/models` 从 10 条变 9 条且不再返回该模型；重复删除同一模型现在幂等返回成功，不再显示 `model not found`。通用确认弹窗已放宽到 640px，用户删除说明缩短为单行。生产实测 `run_7fd6a9c41ad8481b9a647d32a6aaad6e` 回答“我是 TL-Agent，由清洛数字开发的水务 Agent。” 本机 Python 仍为 WindowsApps 占位程序，后端 pytest 未在本机执行。

## 2026-07-10：后台技能搜索中文本地化修复（✅ 已部署）

- 修复后台技能管理搜索只匹配技能 ID、原始描述和分类，未匹配页面显示的中文技能名，导致搜索“每日运行报告”找不到 `daily-operations-report` 的问题。
- 技能搜索文本统一纳入技能 ID、原始描述、中文展示名、中文描述、展示分类和标签；专家编辑页的技能选择搜索复用同一逻辑。
- 专家编辑页技能选择器改为显示中文技能名和中文描述，并保留英文技能 ID 标签，便于搜索后核对具体绑定对象。
- 已检查后台其它主要搜索栏：模型、数据库、专家、知识库、工具/插件、用户、反馈基本匹配页面可见字段；本次问题集中在技能本地化展示字段漏搜。

## 2026-07-09：后台分页文案/颜色与用户反馈后端分页（✅ 已部署）

- 后台分页按钮统一中文化：模型管理 `Prev/Next` 改为“上一页/下一页”，数据库页保持中文；分页按钮普通态改为新增按钮同系蓝色，当前页保持实心蓝，禁用态淡蓝。
- 用户管理新增分页 footer，显示当前范围、总数、当前页和总页数；前端传 `page/page_size/q/name/employee/department/status`，后端 `GET /api/users` 按筛选结果分页返回。
- 意见反馈新增分页 footer，显示当前范围、总数、当前页和总页数；前端传 `page/page_size/status=pending/category/q/user/message/contact`，后端 `GET /api/feedback` 返回未完成反馈（`new` + `processing`）的分页结果和分类数量。
- 处理完成反馈后重新刷新当前页，保证当前列表、总数和概览待处理统计一致；前端保留防御性过滤，即使连接到未包含 `status=pending` 过滤结果的服务，也会过滤 `resolved`，避免“处理”后刷新又出现。
- 分页按钮当前页蓝色统一为新增按钮同款 `#409eff`；按钮整体下移 10px，按钮高度、内边距和圆角按顶部页签比例收紧。
- 前台历史任务删除、自动化任务删除从浏览器原生 `confirm()` 改为站内确认弹窗；构建产物曾为 `index-ChpJlnwq.js` / `index-yY6RuR51.css`，已随图片附件错误透传修复一起发布到生产。
- 前端 `npm.cmd run build` 与前后端 `git diff --check` 通过；清理前端分页冗余别名后最新本地构建产物为 `index-ftmh7eID.js` / `index-D4WPsCsd.css`。已部署生产并重启 `hermes-gateway`，后端备份点 `api_server.py.bak.20260709_133636`，前端备份点 `web-root.bak.20260709_133636.tar.gz`；服务器健康检查 `/health` 200、`/` 200、`/admin` 200、`/v1/models` 200，JS/CSS MIME 正常。本机 Python 仍为 WindowsApps 占位程序；服务器 venv 已安装 pytest 并执行 `tests/gateway/test_api_server_user_support.py`，结果 `8 passed, 8 warnings in 0.61s`。
- 服务器清理：正式源码目录 `/usr/local/lib/hermes-agent/gateway/platforms` 仅保留当前 `api_server.py`，历史 `api_server.py.bak*` 已从正式源码目录删除；发现并停止非 systemd/nginx/cron 管理的孤立 `/data/python_data/api_server.py --port 18050` 进程，目录已移至 `/usr/local/lib/agent-deploy/backups/orphan-python_data.20260709_ssh_backend_cleanup`。SSH 偶发连不上确认为 sshd `MaxStartups` 被未完成认证连接占满，已将 drop-in 调整为 `MaxStartups 50:30:200`、`LoginGraceTime 20` 并 reload sshd。
- 图片附件问题修复：上传图片后问答失败的直接日志为模型/子任务尝试用 `read_file` 读取 `.png`，同时 `auxiliary.vision=auto` 选择的 `openrouter/nous` 视觉辅助通道返回 payment/credit error。已将附件提示改为图片必须使用 `vision_analyze`，委派子任务时也必须明确要求 `vision_analyze`；SSE 工具失败事件现在带 `error_detail`，前端会保留并展示具体工具错误，不再只显示“未知错误”。已部署生产：后端备份 `api_server.py.bak.20260709_vision_attachment_fix` / `run_agent.py.bak.20260709_vision_attachment_fix`，前端备份 `web-root.bak.20260709_vision_attachment_fix.tar.gz`，最新生产资源 `index-C0fYUAz2.js` / `index-yY6RuR51.css`；服务器 `py_compile` 通过，`hermes-gateway` active，生产冒烟 `/`、`/health`、`/admin`、`/v1/models` 均 200，服务器 pytest `8 passed, 8 warnings in 0.67s`。
- 版本兼容修复：生产 `agent/conversation_loop.py` 已调用 `AIAgent._drop_thinking_only_and_merge_users(..., drop_codex_reasoning_items=...)`，但 `run_agent.py` forwarder 签名仍为旧版，导致运行报 `unexpected keyword argument 'drop_codex_reasoning_items'`。已补 `run_agent.py` 透传参数并部署重启；备份点 `run_agent.py.bak.20260709_drop_reasoning_signature_fix`。服务器确认签名为 `(messages, *, drop_codex_reasoning_items=True)`，`/health` 200、`/v1/models` 200，pytest `8 passed, 8 warnings in 0.60s`。
- Kimi/非 Codex Responses 模式继续触发 reasoning 清理链路时，又暴露 `AIAgent._is_thinking_only_assistant(..., drop_codex_reasoning_items=...)` 签名仍旧版。已补 `run_agent.py` 内层签名、同步本地 `agent/agent_runtime_helpers.py` 新版参数透传，并部署 `run_agent.py` / `agent_runtime_helpers.py`；备份点 `run_agent.py.bak.20260709_thinking_signature_fix2`、`agent_runtime_helpers.py.bak.20260709_thinking_signature_fix2`。服务器确认 `_is_thinking_only_assistant` 与 `drop_thinking_only_and_merge_users` 均支持 `drop_codex_reasoning_items`，`/health` 200、`/v1/models` 200，pytest `8 passed, 8 warnings in 0.62s`。
- 图片链路全量排查：上次用本地旧版 `agent_runtime_helpers.py` 覆盖生产后，丢失生产已有的 `repair_message_sequence_with_cursor`，导致上传图片问答时报 `cannot import name 'repair_message_sequence_with_cursor'`。已从备份 `agent_runtime_helpers.py.bak.20260709_thinking_signature_fix2` 恢复完整新版 helper，并保留 `run_agent.py` 的两个 `drop_codex_reasoning_items` 签名修复；坏文件备份为 `agent_runtime_helpers.py.bak.20260709_restore_repair_helper_broken`。服务器确认：`repair_message_sequence_with_cursor` 可 import，`_is_thinking_only_assistant` / `drop_thinking_only_and_merge_users` 签名正确，`compileall`、关键 imports、`/health`、`/v1/models`、pytest 均通过。链路检查结果：图片文件/manifest 正常，`_resolve_run_attachments` 能解析到 `UI.png`，注入提示要求 `vision_analyze`；Kimi 模型 id `kimi-k2.6` 可解析到 Moonshot 自定义 provider。剩余看图能力取决于 `vision_analyze` 辅助视觉通道，当前 `auxiliary.vision=auto` 且日志仍显示 openrouter/nous payment/credit/auth 不可用。
- Kimi 模型 404 修复：报错 `HTTP 404: Not found the model Kimi-K2.6 or Permission denied` 的原因是后台模型配置把展示名 `Kimi-K2.6` 当成 Moonshot API 模型 ID 传出；Moonshot CN endpoint 当前接受小写 `kimi-k2.6`。已同步修复 `/root/.hermes/web_models.json` 与 `config.yaml` 中 `web-kimi-k2-6-aae2bf7d` 的 `model` 字段，并修复 `_resolve_configured_model_runtime()` 的合并顺序，保证网页模型目录里的真实模型 ID 不再被 provider 旧字段覆盖。生产备份点：`api_server.py.bak.20260709_kimi_model_slug_runtime_fix`、`config.yaml.bak.20260709_kimi_model_slug_runtime_fix`、`web_models.json.bak.20260709_kimi_model_slug_runtime_fix.post_json_fix`；验证：运行态解析为 `model=kimi-k2.6`，Moonshot 最小 chat 请求 200，`/health` 200，服务器回归断言通过，`tests/gateway/test_api_server_user_support.py` 为 `8 passed, 8 warnings in 0.60s`。
- 图片问答视觉通道修复：截图中回答“缺少图像分析工具 vision_analyze”的根因是 `auxiliary.vision=auto` 下 openrouter 余额/支付不可用、nous 未认证，导致 `check_vision_requirements=False`，工具不会暴露给模型。实测 Moonshot `kimi-k2.6` 支持图片输入，已将生产 `auxiliary.vision.provider` 指向 `custom:web-kimi-k2-6-aae2bf7d`、`model=kimi-k2.6`，并修复 `agent/auxiliary_client.py` 的命名 custom provider 解析，使辅助路由能读取后台模型管理写入的 `custom:<name>` credential pool，避免把密钥写进 `config.yaml`。同时删除 `auxiliary.vision.base_url`，避免二次解析把命名 provider 降级成匿名 `custom`。生产备份点：`auxiliary_client.py.bak.20260709_aux_vision_kimi_pool_fix`、`config.yaml.bak.20260709_aux_vision_kimi_pool_fix`、`config.yaml.bak.20260709_aux_vision_remove_base_url`；验证：`check_vision_requirements=True`，`vision_analyze` 出现在工具列表，单工具真实识别 `logo.png` 成功，完整 `/v1/runs` 附件问答调用 `vision_analyze` 并返回清洛/Tsingluo logo 描述。
- 图片问答最终产品策略修正：内部员工使用场景不默认引入额外付费视觉通道。已将生产 `auxiliary.vision` 恢复为 `auto` 空配置，网页上传图片时不再提示或追加 `vision_analyze`，也不再把 `vision` toolset 加入本次 run。后端会先判断当前选择模型是否支持原生多模态：支持则把图片编码为原生 `image_url` 内容随用户消息发给当前模型；不支持则立即完成 run，输出“当前选择的模型不支持多模态图片输入，请切换到支持图片的多模态模型后再提问。”，不进入 agent 循环、不调用辅助视觉工具。为让 Kimi 原生路径被 AIAgent 识别，运行态保留后台模型 provider 名 `custom:web-kimi-k2-6-aae2bf7d`，并在 `config.yaml` 的该 custom provider 下标记 `kimi-k2.6.supports_vision=true`。生产备份点：`api_server.py.bak.20260709_native_image_no_paid_vision`、`api_server.py.bak.20260709_native_image_provider_identity_fix`、`config.yaml.bak.20260709_native_image_no_paid_vision`、`config.yaml.bak.20260709_native_image_provider_identity_fix`；验证：Kimi 图片问答直接识别清洛/Tsingluo logo 且 `tool_calls=[]`，DeepSeek 图片问答 0.01s 返回不支持多模态且 `tool_calls=[]`，服务器 pytest `8 passed, 8 warnings in 0.60s`，`/health` 200。

## 2026-07-08：后台页面视觉与连接稳定性修复（✅ 本地完成，未部署）

- 左侧后台菜单 hover 由黑/灰底改为比点击态更深的蓝色；后台卡片、按钮、状态、标签、分页、图标等颜色按后续要求恢复上一版；卡片顶部横杠统一为浅蓝，技能/工具分类选中按钮、分类数量徽标和卡片图标块统一为新增按钮同款蓝色。
- 概览页 KPI 图标恢复业务状态色；知识库命中率接口返回空值或纯问号 label 时，前端使用已加载知识库名称兜底。
- 专家团删除页头标题/说明，协作画布与右侧列表上移铺满工作区；新增/编辑为页面式表单，入口为右侧搜索栏连体 `+` 图标按钮；修复右侧卡片在窄宽度下内容和按钮挤压。
- 删除左下角“服务运行正常 / 管理员”状态块。
- 模型管理、数据库管理、技能管理、专家管理、专家团进入新增/编辑页时隐藏原列表搜索/筛选/分类栏，表单铺满工作区；目录导航统一横向放在标题右侧同一行并固定定位，正文与输入区字号整体放大约 2px。
- 新增/编辑页标题与目录导航进一步靠近并垂直居中，标题/导航、正文小标题、正文内容按大中小三级字号重新拉开层级。
- 新增/编辑页标题、目录导航、正文小标题和正文内容在上一轮基础上整体收小 1.5px；前台用户头像改为圆形用户线框图标。
- 新增/编辑页字号按页签正文重新定级：正文/目录导航 14.5px、字段标题 15.5px、页面标题 16.5px；前台用户头像等比缩小到与用户名行高一致。
- 新增/编辑页除页面大标题外的目录导航、字段标题、提示和正文统一为顶部页签同级 14px；目录导航 hover/选中态统一改为新增按钮同款蓝色。
- 后台顶栏右侧管理员信息框高度、内边距和圆角压到与退出按钮一致。
- 用户管理新增/编辑用户弹窗的目录导航移到标题右侧同一行，弹窗加宽并放松表单、权限行和底部按钮区间距，避免内容过挤。
- 数据库新增/编辑页隐藏标题下方说明行，并微调目录导航位置，使页面大标题与导航按钮垂直居中对齐。
- 已通过无密码保存 `tl_mysql_server` 重新物化恢复 `db-profile-tl_mysql_server` MCP；MCP 服务删除改为二次确认，所有 MCP 保持可删除，确认后再调用原删除接口。
- 已恢复误删的「运行日报专家团」；后台模型、技能、技能分类、专家、专家团、知识库文档等删除入口统一接入站内二次确认，前台历史任务和自动化任务删除增加确认提醒。
- 知识库新建弹窗步骤导航上移并给右侧关闭按钮让位，导航底色改为白色，步骤之间增加 `>>` 分隔。
- 知识库设置弹窗目录导航移到标题右侧同一行，导航底色改为白色，并为右侧关闭按钮保留空间。
- 知识库设置弹窗头像改为与知识库卡片一致的蓝色数据库图标；用户新增/编辑弹窗删除说明文字，目录导航与标题居中对齐，底部改白并统一取消/保存按钮样式。
- 用户新增/编辑弹窗移除目录导航；登录权限说明独立放到底部分隔线前，取消/保存按钮右下角对齐并使用同系蓝色按钮样式。
- 用户新增/编辑弹窗底部分割线移除，登录权限说明上移到表单底部，取消/保存按钮固定在弹窗右下角并保留按钮间距。
- 用户新增/编辑弹窗登录权限块下移到表单底部留白区域，并将标题与说明间距增加 5px。
- 用户新增/编辑弹窗登录权限块整体再下移 10px。
- 用户新增/编辑弹窗登录权限块进一步下移，标题与说明间距增至 10px。
- 用户新增/编辑弹窗登录权限块改用相对位移下压 24px，避免普通 margin 在底部留白中视觉不明显。
- 反馈详情弹窗头部只保留左侧“反馈详情”，删除右侧重复标题，并将日期放到关闭按钮左侧。
- 知识库创建成功页隐藏顶部步骤导航，成功内容上移并放松间距，右上角增加关闭按钮。
- 知识库文件明细弹窗改为顶部信息区 + 底部操作区排版，沿用蓝白配色；上传/重建索引按钮仅保留中文和图标。
- 知识库设置弹窗删除目录导航；知识库文件明细恢复顶部标题区和底部文档列表，仅保留中间信息/操作区的新排版。
- 知识库文件明细中间操作区按钮按 0.75 倍收小并同步压缩区域高度，上传按钮改回新增按钮同款亮蓝色。
- 知识库文件明细顶部知识库标识改为蓝色数据库图标。
- 所有页面式新增/编辑页统一将标题行高度收至 76px，目录导航按按钮高度居中对齐，正文顶部预留减少 20px。
- 模型管理三类列表搜索占位和供应商筛选改为中文；模型新增/编辑页将模型类型并入页面标题括号中显示，去掉标题下方独立类型行。
- 模型新增/编辑页标题恢复上一版“标题 + 下方模型类型”结构；模型管理列表中文搜索与供应商筛选保持不变。
- Vite 开发代理延长请求窗口；前台 SSE 断开后不再立即判失败，继续依赖 `/v1/runs/{run_id}` 状态轮询恢复终态。
- 前端 `npm.cmd run build` 与 `git diff --check` 通过；最新本地构建产物为 `index-Bkm9mxBy.js` / `index-CTIOch7J.css`。本轮调整删除确认、知识库新建/设置/文件明细弹窗、页面式新增/编辑页标题导航对齐、模型管理文案、知识库创建成功页、用户新增/编辑弹窗与反馈详情样式，并本地恢复 dbmcp 与「运行日报专家团」，未部署生产。

## 2026-07-07：上线前回归问题修复（✅ 本地与生产 nginx 入口补测完成，未部署新构建）

- 修复前端 Vite 开发代理 Bearer 注入：`/api` 与 `/v1` 共用代理配置，由代理层注入 `Authorization`，浏览器代码不暴露 API key；本地验证 `/api/auth/login` 200、`/api/user-preferences` 200、`/v1/runs` 202。
- 前台 dev server 与 `scripts/start-dev.cjs` 改为监听 `0.0.0.0`，修复 `http://192.168.0.111:5173/` 局域网入口连不上；本机访问该地址返回 200。
- 前台追问输入区模型按钮补齐下拉选择逻辑，复用现有模型列表与选中状态；任务页右上角顶栏新增可见“导出结果”按钮，并移除当前布局里 0×0 的旧导出入口。
- 后台模型管理、数据库管理分页由静态外观改为真实翻页，筛选条件变化时自动回第一页。
- 本地 Vite 入口补测通过：登录、发送真实消息、导出真实对话、后台基础设置保存、用户新增后删除；前端构建与 `git diff --check` 通过。
- 生产 nginx 入口经 `ssh -L 8080:127.0.0.1:80 hermes` 补测通过：请求侧不带 Authorization 时 `/api/auth/login` 200、`/api/user-preferences` 200、`/v1/runs` 202，真实 Run/SSE 返回 `nginx smoke ok`，真实对话导出、基础设置保存、用户新增后删除均通过。
- 追加生产补测：临时知识库上传/重建/清库通过，长回答模型质量冒烟通过，真实 MySQL 只读 schema 通过，临时 SQLite 创建/schema/删除通过；未删除或停用真实业务用户、真实知识库、真实数据库连接。当前生产静态包尚未包含新导出按钮，部署后需复点生产导出。

## 2026-07-07：后台内容铺满与前台侧栏细节修复（✅ 本地完成，未部署）

- 后台模型管理三类页面取消主内容区外层缝隙，工作页从标签栏下方铺满右侧区域；模型管理父级菜单支持再次点击收起/展开，子菜单选择保持展开。
- 后台专家团页面取消外层留白并略微放大标题、节点、右侧专家团列表字号，保持原有专家团选择、编辑、新增和顺序协作展示逻辑不变。
- 前台 TL-Agent 品牌区在侧栏顶部居中；历史任务条目改为普通字重，仅“任务”分区标题加粗；Chat 标题图标放大 1.5 倍；移除空状态下无业务逻辑的编辑/更多按钮空壳。
- 删除意见反馈旧统计卡、旧单搜索框、旧类型按钮的冗余 CSS；本次未修改后端接口、鉴权、数据结构或部署配置。
- 前端 `npm.cmd run build` 与 `git diff --check` 通过；最新本地构建产物为 `index-BLI5oNU7.js` / `index-CcR7v_md.css`。

## 2026-07-06：后台专家卡片与管理表格补充修复（✅ 本地完成，未部署）

- 专家分类卡片固定为 205px 并顶部排列；管理内容区适配 56px 顶栏与 40px 动态标签栏，不再遮挡或越出视口。
- 用户管理、意见反馈均改为四组字段级筛选；原有业务操作保持不变。
- 前端构建、静态检查与浏览器回归通过，资源为 `index-EjgDG3w8.js` / `index-BbKl4y_s.css`。

## 2026-07-06：后台多级菜单、动态标签与前台滚动修复（✅ 本地完成）

- 模型管理改为侧栏二级菜单：对话模型、Embedding 模型、Rerank 模型分别使用 `/admin/models/chat|embedding|rerank` 独立地址，支持刷新直达和浏览器前进/后退；新增模型收为搜索栏右侧 `+` 按钮。
- 后台新增动态页面标签栏：访问模块自动生成标签，可切换、关闭，概览固定保留；导航、标签、筛选、状态和操作按钮统一为脚手架式 `#409eff / #ecf5ff` 淡蓝选中态。
- 用户管理和意见反馈改为白色筛选区 + 全宽企业表格，按钮未选中为白色、选中为淡蓝色，移除反馈分类的多色视觉。
- 前台附件按钮与专家/技能/知识库按钮统一为图标 + 单行横排文字；修复专家和技能页面因父级 `overflow: hidden` 无法下滑的问题，两页现使用独立纵向滚动容器。
- 删除不可达的旧模型页内分类切换 CSS、旧模型顶栏 CSS，以及前台未使用的 `scenarios` / `useTemplate` 死代码。构建、`git diff --check` 与浏览器真实数据回归通过；尚未发布生产。

## 2026-07-06：Easy Admin 风格后台重构试用（✅ 本地完成）

- 参考用户提供的 `easy-admin-ui` 重构后台外壳：白色 224px 侧栏、紫蓝选中态、56px 顶栏、浅灰画布、Element Plus 式卡片/表格/按钮和管理员在线状态。
- 保留原 `AdminApp.vue` 的 11 个模块、真实 API、独立路由与全部增删改查函数，仅新增独立 `easy-admin-theme.css` 作为最终视觉覆盖层，并微调品牌区与面包屑结构。
- 源脚手架为 GPL-3.0；本次未复制其组件源码、未引入其依赖栈，仅参考视觉语言自行实现 CSS，避免许可证传染和包体膨胀。
- 生产构建、`git diff --check`、概览真实数据及用户管理 8 条真实记录浏览器回归通过；尚未发布生产。

## 2026-07-06：前台试用阿里巴巴普惠体（✅ 本地完成）

- 前台工作空间接入阿里巴巴普惠体 2.0 Regular WOFF2，本地静态打包并设置 `font-display: swap`；苹方、微软雅黑和通用无衬线继续作为回退。
- 仅调整前台字体，不改后端、业务结构和交互。浏览器确认 `document.fonts.check` 为 true，构建通过；字体资源约 4.15MB，尚未发布生产。

## 2026-07-06：前台样例 HTML 与视觉稿严格复刻（✅ 本地完成）

- 以用户提供的 `test.html` 和 1902×879 视觉稿为唯一视觉基准，撤销上一轮额外的字号 `+5px` 与输入区 `1.5x` 放大，恢复样例原始 Tailwind 尺寸。
- 前台统一为 Inter/中文系统字体、14px 正文、10/11/12px 辅助字号、256px 左栏、320px 右栏、56px 顶栏、768px 输入区上限，以及样例的灰白底色、蓝色强调、边框、圆角和阴影。
- 保留现有真实业务模块、接口和侧栏拖动能力；默认 1280×720 浏览器实测布局通过，生产构建通过。尚未发布生产。
- 收到同尺寸对比图后修正首轮判断：按像素比例放大左右栏和输入区，取消任务消息列表的整体居中收缩，并为任务页追问框补回完整工具栏；最新构建为 `index-2jaVtdt_.js` / `index-IdP3pYf-.css`。

## 2026-07-06：前台参考主题比例校准（✅ 本地完成）

- 按用户 `test.html` 二次校准前台比例：默认侧栏回到 256px、右栏保持 320px、顶栏 56px；忽略旧 `hermes_sidebar_width` 保存值，改用 `hermes_workspace_sidebar_width_v2`，避免历史拖拽宽度把主区挤窄。
- 首页提示区收紧为 768px 容器与 14px 普通文本，输入框改为 `width: 100%; max-width: 768px`，在 1280 视口下按 256/704/320 三栏推导输入区约 656px，对齐参考 HTML 的 `max-w-3xl + p-6` 行为。
- 侧栏导航、对话正文和助手名称统一到 14px；右侧 Agent 工作面板卡片间距调为 16px。前端 `npm.cmd run build` 通过，尚未发布生产。
- 追加修复非首页/对话页面仍预留右侧 Agent 工作面板空列的问题：专家、技能、自动化等页面现在按两栏布局铺满右侧，只有首页/对话页在面板展开时保留 320px 右栏。
- 追加按参考 HTML 精修输入区 `p-3 / h-12 / mt-2` 结构、textarea 14px、侧栏 24px 节奏、账号 14px 和右侧代码卡 10px 标题；最新前端构建产物为 `index-CfefVu3L.js` / `index-Cchz7bHp.css`。
- 追加按 Tailwind 默认规则精确映射普通 CSS：字体补齐 line-height，间距按 4px 栅格，圆角按 4/8/12/16/9999px，三栏固定 256px / 1fr / 320px；最新前端构建产物为 `index-CNGznhJ-.js` / `index-DBtvSm3M.css`。
- 最终复刻收口后最新前端构建产物为 `index-DYJ50A_3.js` / `index-9lBi17NE.css`。
- 按用户要求继续覆盖前台主题：所有显式字号整体 +5px，主输入框/追问输入框及内部按钮小框按 1.5 倍放大；最新前端构建产物为 `index-CCceQc3v.js` / `index-ItW64k-6.css`。
- 恢复左侧栏拖动调宽：默认 256px，拖动/键盘范围 180–360px，grid 重新由 `--sidebar-width` 驱动；最新前端构建产物为 `index-BSwmM6-N.js` / `index-Q7qOTUED.css`。

## 2026-07-06：前台冗余代码清理（✅ 本地完成）

- 前台删除旧版 `hermes_tasks_*` localStorage 启动清理、旧后端无 `run_id` 时的轮询兜底，以及旧 MCP 配置 screen 的专属 CSS；保留当前专家弹窗复用的 `mcp-overlay` / `mcp-close-button` / `mcp-cancel-button`。
- 当前自动化立即执行路径收紧为必须返回 `run_id`，随后订阅 `/v1/runs/{run_id}/events`；如果接口未返回 `run_id`，前端明确报错，不再静默兼容旧协议。
- 前端 `npm.cmd run build` 通过，`git diff --check` 无空白错误；尚未发布生产，未做浏览器实测。详见前后端 `docs/releases/2026-07-06-前台冗余代码清理-v1.zh-CN.md`。

## 2026-07-05：后台精修与 Agent 工作面板生产发布（✅ 已部署）

- 2026-07-03 至 2026-07-05 的后台视觉、卡片/列表比例、弹窗目录导航、11 个 `/admin/*` 独立路由及前台 Agent 工作面板真实状态已发布。
- 后端通过服务器 `py_compile`、SHA-256 一致性、gateway 健康检查；前端 11 个后台路径及根路径均由 Nginx 返回 200，正式入口浏览器验证 `/admin/users` 首次登录加载 8 条真实用户且控制台无错误。
- Nginx 现有 SPA 回退、API 反代、SSE 关闭缓冲和 600 秒超时已满足要求，本次未改配置。回滚点：`api_server.py.bak.20260705_165343`、`web-root.bak.20260705_165811.tar.gz`。

## 2026-07-05：后台独立路由（✅ 已部署）

- 后台 11 个模块改为 `/admin/*` 独立地址，支持刷新直达、复制链接和浏览器前进/后退；旧 `/admin` 与未知后台地址回落到 `/admin/overview`。
- 未增加 Vue Router 依赖，继续复用现有单页模块状态与业务函数；生产发布时需确认 Nginx 对 `/admin/*` 执行 `index.html` 回退，且 `/api`、`/v1` 反代优先。
- 前端生产构建、本地及正式入口浏览器路由回归通过，已随本次生产发布上线。

## 2026-07-05：Agent 工作面板真实状态与后台顶格布局（✅ 已部署）

- 前台 Agent 工作面板接入现有 `GET /v1/runs/{run_id}` 真实状态：后端按 run 保存活动轨迹、工具调用状态/耗时、模型、工具集、技能、知识库、专家团成员和附件数量；前端按 run_id 轮询并以 SSE 为即时回退，终态自动停止。
- 基础设置取消外层 margin，顶边与 64px 顶栏衔接、右侧仅留 8px；数据库、技能、工具、专家管理删除独立介绍/按钮行，紧凑按钮并入搜索栏右侧，四页内容扩展到近全宽。
- 前端生产构建、`git diff --check` 与 1280×720 浏览器布局验证通过；服务器 `py_compile`、gateway 健康检查和正式入口回归均通过，现已发布生产。

## 2026-07-05：用户与反馈管理页精修（✅ 本地完成）

- 用户管理和意见反馈统一为数据库管理式全屏平铺：顶部操作、单行筛选、紧凑企业表格，数据较少时按内容高度收口。
- 用户页新增真实启用/停用筛选，保留新增、编辑、启停、删除；反馈页由双栏详情改为表格 + 查看弹窗，保留刷新、搜索和分类筛选，未伪造处理状态。
- 生产构建通过；1280×720 浏览器实测用户 8 条、反馈 1 条及反馈详情弹窗正常，两页无整体纵向溢出且控制台无错误或警告。当前尚未发布生产。

## 2026-07-04：知识库卡片化精修（✅ 本地完成）

- 知识库页统一为顶部真实统计卡 + 搜索筛选 + 三列紧凑卡片；卡片展示文档数、向量化进度、Embedding、Rerank、负责人、分类与更新时间。
- 文档总数继续来自 `/api/kb/stats`，向量化就绪率改为按真实知识库状态计算；召回测试保持禁用占位，不伪造结果。编辑、文档上传/管理、重建索引和删除链路全部保留。
- 生产构建通过；1280×720 浏览器实测 6 个真实知识库、13 份文档、约 235px 卡高，选中卡片后顶部重建索引正确启用，整页无纵向溢出且控制台无错误或警告。当前尚未发布生产。

## 2026-07-04：专家团协作画布精修（✅ 本地完成）

- 专家团页升级为左侧顺序协作画布 + 右侧专家团选择器；画布按真实 `members` 数组顺序生成专家节点和箭头，表达上一位处理完成后交给下一位。
- 右侧保留真实专家团搜索、状态、成员数、分类、编辑与删除；点击任一专家团会立即切换左侧名称、说明、节点和连线，新增与保存链路未改。
- 生产构建通过；1280×720 浏览器实测 4 个真实专家团，3 节点/2 连线与 4 节点/3 连线切换正确，整页无纵向溢出且控制台无错误或警告。当前尚未发布生产。

## 2026-07-04：工具管理页精修（✅ 本地完成）

- 工具管理最终按产品要求回退为与技能管理一致的三列紧凑卡片，顶部提供全部、系统、MCP、插件四类真实数量切换，并保留搜索与状态筛选。
- 卡片展示真实工具标识、说明、调用方式、来源与状态；系统/插件只读，MCP 删除、刷新工具、新增工具等原功能保留。
- 生产构建通过；1280×720 浏览器实测 68 张真实卡片、三列布局、184px 卡高，整页无纵向溢出且控制台无错误或警告。当前尚未发布生产。

## 2026-07-04：技能管理卡片化精修（✅ 本地完成）

- 技能管理页恢复卡片式浏览，并统一为当前水务后台的深蓝、青绿低饱和配色；移除重复大标题，延续右侧全屏平铺布局。
- 保留分类管理、新增、分类切换、搜索、来源筛选、编辑、删除和系统技能只读区分；数据继续来自现有真实技能接口，未修改后端与数据结构。
- 生产构建通过；浏览器 1280×720 实测 70 条真实技能、三列卡片、页面无纵向溢出，网页技能操作入口正常。当前尚未发布生产。
- 追加修正单条分类卡片被拉高的问题：卡片改为约 203px 的内容自适应紧凑高度，减少内边距与描述占行。

## 2026-07-04：数据库管理页精修（✅ 本地完成）

- 按参考图精修数据库管理，并延续概览式右侧全屏平铺：同步/新增工具条、类型/状态/关键词筛选、企业表格和单页计数。
- 表格显示真实数据库类型、连接名称/ID、地址、端口、凭据/只读配置状态、最后更新和操作；保留新增、同步、测试连接/查看结构、编辑、删除及引用守卫。
- 不伪造连通性状态：列表状态表示配置就绪情况，真实连接仍由 schema 调用测试。数据较少时表格按内容高度收口，不铺大片空白。
- 生产构建通过；浏览器实测 2 个筛选器、1 个搜索框、7 列表格和真实 MySQL 连接正常，页面无溢出且控制台无错误。当前尚未发布生产。

## 2026-07-04：模型管理页精修（✅ 本地完成）

- 按参考图精修模型管理列表：标题、说明、新增模型、搜索/供应商/状态筛选、表格、状态开关和操作入口统一为水务企业后台风格。
- 新增对话模型、Embedding 模型、Rerank 模型三类切换，直接复用现有 type 真实字段和 filteredModels；每类显示真实数量，未复制数据或新增虚假模型。
- 保留原模型创建、测试/查看、编辑、启停、删除和凭据持久化链路；启停入口移至状态列开关。
- 生产构建通过；浏览器实测三类数量 8 / 1 / 1，Embedding/Rerank 切换各显示 1 条对应真实记录，页面无溢出、控制台无错误。当前尚未发布生产。
- 基础设置与模型管理追加概览式全屏平铺：删除两页大标题/说明区，工具按钮并入首行，工作区边距收紧为 12–18px；两页实测无 h1 残留且无纵向溢出。

## 2026-07-04：基础设置页精修（✅ 本地完成）

- 按水务后台参考图重构基础设置：顶部标题、说明、恢复默认与保存配置，下方仅保留“公司 / 系统名称”和“浏览器标题”两块等宽配置卡。
- 两个字段增加用途说明、长度提示和实时预览；保留原 `brandForm` 字段、恢复默认、保存 catalog 与鉴权链路，未改数据结构。
- 修正首轮信息架构误删：侧栏 Logo 和网页 Logo/Favicon 的上传、清除、回显全部恢复，分别收入两张现有配置卡；页面仍保持两块且无纵向溢出。
- 生产构建通过；浏览器实测仅 2 个输入框、实时预览正常，控制台无错误或警告。当前尚未发布生产，详见前后端 `docs/releases/2026-07-04-基础设置页精修-v1.zh-CN.md`。

## 2026-07-04：后台概览页精修（✅ 本地完成）

- 按水务 Agent 参考图重构概览：顶部 6 项现有真实 KPI，中部 Agent 调用趋势与模型占比，底部知识库命中率与最近操作记录。
- 最近操作已接入现有 `/api/publish-logs`；趋势、模型占比、命中率的三个独立 API 已实现，数据来自持久化的真实 run 最小统计事实，不记录提示词和回答；前端已移除模拟回退。
- 未引入新图表依赖；生产构建、浏览器布局与 24h/7d/30d 切换验证通过，控制台无错误或警告。当前尚未发布生产，详见前后端 `docs/releases/2026-07-04-概览页精修-v1.zh-CN.md`。
- 根据首轮实机截图追加修正：环图 100% 已回到中心，概览收口为无下滑的单屏布局，侧栏改为 230px 紧凑参考图样式；1542 × 670 实测无页面溢出。
- 侧栏再压深为 `#032f4f`，选中态为无描边的 `#0b456f` 深蓝实底。真实指标从本版上线后的新 run 开始累计，无历史时显示空状态。

## 2026-07-03：水务后台企业级 UI 重构（✅ 本地完成）

- 按参考图设计语言重构“水务 Agent 后台管理系统”展示形态：深蓝左侧导航、白色顶栏、浅灰主内容区、统一卡片/表格/状态标签/操作按钮组。
- 保留概览、基础设置、模型管理、数据库管理、技能管理、工具管理、专家管理、专家团、知识库、用户管理、意见反馈全部模块与原业务入口。
- 模型、数据库、技能、工具、知识库、用户等管理型页面统一为企业后台表格形态，保留新增、编辑、查看/测试、启停、删除、上传、重建索引等原动作。
- 专家管理保留分类 + 搜索 + 卡片方式，但升级专家卡片视觉；专家团升级为 Multi-Agent 协作节点图，展示专家定位、模型与 Active / Standby / Alert 状态。
- 全局补齐页面标题区、筛选条、数据表格、状态徽标、统计卡、专家节点卡等统一组件风格；未改后端 API、鉴权、字段提交结构或数据存储。
- 未新增 ECharts 依赖，避免改变包锁；Dashboard 图表先采用 CSS 化的克制表达，后续如允许新增依赖可接入真实 ECharts。
- npm.cmd run build 通过；本地 Vite 后台服务 http://127.0.0.1:5174/ HTTP 200。当前尚未发布生产，详见前后端 docs/releases/2026-07-03-水务后台企业级UI重构-v1.zh-CN.md。

## 2026-07-03：前台工作空间视觉升级（✅ 本地完成）

- 前台 light 主题参考桌面 Agent 工作台重构视觉：侧栏收窄为浅灰导航区，主工作区改为纯白背景，主操作统一为蓝色强调。
- 品牌区补充 Logo、产品名与“智能工作空间”副标题；任务搜索、导航、历史记录和账号区改为更紧凑的桌面工具布局。
- 首页保留场景快捷卡、模型、专家、技能、知识库、附件及发送功能，输入框收口为悬浮式工作台；对话页同步重排标题栏、消息气泡、执行过程和追问输入框。
- 桌面端补齐参考图的三栏结构：主区增加 Chat 顶栏，右侧 Agent 工作面板投影当前任务、推理步骤、工具/MCP、知识库、模型与附件状态；窄屏自动隐藏右栏。
- 右侧面板支持收起并从 Chat 顶栏恢复；左侧栏支持 180–360px 拖拽调宽并保存偏好；首页输入工作台进一步按参考图收窄、降高。
- 输入工作台最终实测为 510 × 78.6px（输入区 42px、底栏 35px），附件恢复文字按钮，全部工具保持单行，并补齐淡蓝渐变与轻阴影。
- 按完整页面比例二次校准输入工作台：主区宽度 92%、最大 700px、高约 104px，右栏展开时响应收缩、收起时放大，避免宽屏下比例过小。
- 最终宽屏尺度提升：输入工作台最大 820px、高约 120px，快捷卡 78px 高，侧栏导航、标题、卡片、按钮与右侧面板字体统一放大一级，并上提快捷区缓解页面空旷。
- 按最终产品要求删除首页快捷场景卡；消息输入组件单独调整为轻量圆角卡片（实测 760 × 97.6px），保留原文案、模型/专家/技能/知识库/附件/发送结构和全部交互逻辑。
- 未修改接口、状态、路由或业务逻辑；`npm.cmd run build` 通过，浏览器实测首页与历史对话页正常，控制台无错误或警告。当前尚未发布生产，详见前后端 `docs/releases/2026-07-03-前台工作空间视觉升级-v1.zh-CN.md`。

## 2026-07-03：后台列表、目录与视觉优化（✅ 本地完成）

- 用户管理从卡片网格改为逐行表格列表，原有搜索、新增、编辑、启停、删除能力保持不变。
- 修复编辑用户弹窗透明问题，恢复白色面板、24px 内边距、圆角和阴影。
- 模型、数据库、技能、专家、专家团的新建/编辑页增加吸顶“配置目录”，支持点击平滑跳转到对应配置段。
- 后台外壳调整为深蓝侧栏、白色顶栏、浅灰工作区和蓝色强调色；已有业务卡片、字段、接口与后端数据均未改动。
- 已按《约束.md》二次校准：配置目录统一移到五类编辑器主标题右侧；外壳收口为 240px 深蓝侧栏、64px 白色顶栏、低圆角、弱阴影和蓝色主操作，清除绿色运营台主题残留。
- 前端生产构建通过；浏览器实测用户列表 8 行、旧卡片 0、用户弹窗白底生效。当前尚未发布生产，详见前后端 `docs/releases/2026-07-03-后台列表目录与视觉优化-v1.zh-CN.md`。

## 2026-07-02：用户管理模块（✅ 已部署）

- 后台新增用户管理卡片模块，支持搜索、新增、编辑、启停和删除前台账号。
- 前台登录升级为服务端“工号 + 姓名”白名单校验；账号未登记或被停用时拒绝访问，已有浏览器登录状态启动时重新校验。
- 后端新增 `web_users.json` 注册表、用户 CRUD/登录 API 和统一访问中间件；首次启用从已有对话、技能、偏好及管理员名单迁移工号。
- 删除账号只撤销访问权，不删除历史数据；管理员账号不可删除，当前管理员不可停用。
- 后端 `py_compile`、gateway 重启、健康检查、8 个旧工号迁移及用户新增→登录→停用拒绝→删除 E2E 均通过；临时账号已清理。
- 用户注册表 `/root/.hermes/web_users.json` 已收紧为 `0600`；最终后端回滚点为 `api_server.py.bak.20260703_084118`。
- 前端已发布到 nginx `/var/www/html`，正式前台 `/`、后台 `/admin`，`/api` 与 `/v1` 由 nginx 注入服务端密钥后反代至 gateway。服务器内与 SSH 8080 隧道验证通过；公网 80 仍需云安全组放行。详见前后端 `docs/releases/2026-07-02-用户管理模块-v1.zh-CN.md`。

## 2026-07-02：知识库交互与资源中文化（✅ 本地完成）

- 前台知识库选择器支持再次点击已选知识库取消选择。
- 技能中文展示收口到共享映射，覆盖前台技能市场、已安装技能、聊天选择器和后台技能管理；插件管理同步中文化，英文技术 ID 保留用于定位与接口传参。
- 新建知识库支持多文件选择/拖入并逐文件真实上传；成功后刷新统计并回写文档数，部分失败时只保留失败文件重试，不再展示“成功但空库”的假状态。
- 多文件现支持分批累加、去重、逐项展示和单项移除；知识库删除改用站内确认弹窗；资源卡片不再展示英文技术 ID。
- `npm.cmd run build` 通过；已随用户管理模块一并发布到生产 nginx。详见前后端 `docs/releases/2026-07-02-知识库交互与资源中文化-v1.zh-CN.md`。

> 范围：基于 Hermes（v0.16.0）二次开发的网页版 Agent，面向 100+ 内部用户。
> 后端 `Hermes-2/hermes-agent-main`（Python，gateway/api_server），前端 `prototype-front-2`（Vue 3 + Vite，用户端 5173 / 管理端 5174）。
> 云端：`hermes-gateway` systemd 服务（root，`/usr/local/lib/hermes-agent`），config/数据在 `/root/.hermes`。
> 本文件 = **唯一对接总览**（前后端合一，重开窗口/交接用，一看就知道干了啥、还有啥没干），位于后端 `docs/releases/WORK.md`。各模块详细版本说明（前/后端各一份）+ 代码规范在各仓库 `docs/releases/`。

## 2026-07-02：后台卡片中文化与操作优化（✅ 本地 5174 已生效）

- 技能和系统工具卡片增加中文名称与说明，英文技术 ID 保留用于定位。
- 工具卡片统一内容占位高度，修复长标题造成的视觉下沉。
- 模型和数据库卡片统一为专家卡片同款纯图标按钮，并修复 SVG 路径缺失造成的白色空按钮。
- 数据库删除确认改为站内弹窗，不再调用浏览器原生 `confirm`。
- 浏览器 E2E 与前端生产构建通过；详见前端 `docs/releases/2026-07-02-后台卡片中文化与操作优化-v1.zh-CN.md`。

## 2026-07-02：服务器部署目录收口（✅ 已部署）

- `hermes-gateway.service` 的 `WorkingDirectory` 已改为 `/usr/local/lib/agent-deploy`，进程 cwd 实测一致。
- `/root` 下 10 个 TL-Agent 上传、测试和 wheel 产物已迁入 `/usr/local/lib/agent-deploy/staging/2026-07-02/`，对应残留为 0。
- 后续临时上传统一放 `agent-deploy/staging/<日期>/`，回滚放 `agent-deploy/backups/`；禁止再用 `/root` 做部署中转。
- `/root/.hermes` 仍是 Hermes 正式运行配置/凭据目录，不迁移、不作为工作目录。

## 2026-07-02：Skill 数据库表级授权（✅ 已部署）

### 五类数据库连接适配（✅ 已部署）

- 数据库管理现完整支持 MySQL、PostgreSQL、SQLite、Oracle、TimescaleDB 的类型化表单、校验、凭据和 MCP 配置。
- SQLite 强制只读并已用真实临时库完成新增/结构读取/删除 E2E；Oracle 与 TimescaleDB 配置链路已验证，待有真实实例时补网络查询 E2E。
- 五类均接入 Skill 库表选择和运行时 SQL 表级守卫。详见前后端 `2026-07-02-五类数据库连接适配-v3.zh-CN.md`。

- Skill 编辑器现按“连接 -> 库/Schema -> 表”选择；范围写入 `database_scopes` 并进入版本快照。
- 运行时用 `sqlglot` 解析 SQL，只允许读取所选表；未选表、写操作和旧 MCP 绕过均拒绝。
- 结构接口实测为 3 个业务库、4 张表；临时 Skill 创建/列表/版本持久化闭环通过并已清理。
- 旧 `mysql-demo` 已移除；per-profile MCP 以 `hermes_dbmcp` 降权运行，配置位于 `/etc/hermes-mcp/profiles`。
- TL-Agent 当前真实支持 MySQL/PostgreSQL。SQLite/Oracle/TimescaleDB 仅为 FreePeak 上游能力，仍待接入。
- 详见前后端 `docs/releases/2026-07-02-Skill数据库表级授权-v2.zh-CN.md`。

## 2026-07-02：Skill 数据库 MCP 运行隔离修复（✅ 已部署）

- 修复普通聊天选择数据库 Skill 时 `run_toolsets=None` 导致平台全部默认 MCP（含旧 `mysql-demo`）仍被暴露的问题。
- 只要 Skill 声明 `database_bindings`，本次 run 的工具集即收窄为该 Skill 声明的工具集与绑定的 `db-profile-*` MCP。
- `daily-operations-report` 发布 1.2.4：移除遗留 `mysql-demo`，描述/正文/输出只保留运行与化验两库，并明确禁止查询 `tl_equipment`。
- 注意：`tl_mysql_server` 的数据库账号仍拥有三库权限；应用层收窄防止旧设备 MCP 泄漏，但不可绕过的库级隔离仍应使用数据库 GRANT 仅授权目标两库的专用账号。

## 2026-07-02：数据库表结构可视化修复 v2（✅ 已部署）

- 修复 MySQL 服务器连接默认库为空时，`schema` 工具把连接 ID 当库名并返回空表的问题。
- 后端改为先 `SHOW DATABASES`，再从 `information_schema.columns` 查询账号获权业务库，返回结构化的库、表、字段信息。
- MCP 调用改走 Hermes 标准后台循环与 RPC 锁，避免跨事件循环直接调用 session 导致 `query` 超时。
- 前端表标题显示 `库名.表名`，并补充空结果提示；构建通过。
- 线上实测返回 3 个业务库、4 张表、25 个字段；管理页浏览器点击与弹窗展示通过。
- 详见前后端 `docs/releases/2026-07-02-数据库表结构可视化修复-v2.zh-CN.md`。

## 2026-07-01：数据库表结构查看功能 v1（✅ 本地完成）

- 数据库管理卡片新增"查看表"按钮（眼睛图标），点击查看该连接的所有表结构。
- 后端新增 `GET /api/db-profiles/{profile_id}/schema`，调用对应 MCP 的 schema 工具获取表信息。
- 前端弹窗展示表结构：支持字符串/数组/对象三种格式，数组格式以表格形式展示（表名、列名、类型、可空、默认值、备注）。
- 仅管理员可访问；加载状态与错误提示；智能适配不同 MCP 返回格式。
- 前端构建通过（412.67 kB）；后端语法校验通过；**当前未部署生产**。
- 详见前后端 `docs/releases/2026-07-01-数据库表结构查看-v1.zh-CN.md`。

## 2026-07-01：数据库服务器连接 v4（✅ 已部署）

- 重新定义数据库资源：后台管理 MySQL / PostgreSQL **服务器连接**，Skill 只绑定连接 ID，运行时注入该连接对应的 FreePeak stdio MCP。
- MySQL 默认库可空，可 `SHOW DATABASES` 后用 `database.table` 查询账号授权范围内的全部库表；PostgreSQL 指定默认 database，可查询其中全部授权 Schema / 表（跨 database 需另建连接）。
- 后端支持 `mysql / postgres`、`default_database`、PostgreSQL `ssl_mode`；旧 `database` 字段兼容迁移，密码仍只入凭据池。
- 线上三个同服务器单库 Profile 已合并为 `tl_mysql_server`；`daily-operations-report` 1.2.0 只绑定该连接，旧 runtime/MCP/凭据已清。
- 真实 MCP 跨库查询通过：同一连接同时查询运行、化验、设备三个库均返回 3 行；前端构建与表单浏览器验证通过。
- 详见前后端 `docs/releases/2026-07-01-数据库服务器连接-v4.zh-CN.md`。**取代 v3 的“一个 Profile = 一个逻辑库”语义。**

## 2026-07-01：管理后台 NiMaBo Dashboard 视觉优化 v1（✅ 本地完成）

- 纯 UI 改造：白色侧栏、80px 顶栏、浅青/浅蓝驾驶舱背景、四色 KPI 卡片、统一圆角/阴影/面板层级和三档响应式布局。
- API、数据、路由、表单和交互逻辑均未修改；概览与模型管理页浏览器实测正常，`npm run build` 通过。
- 当前未做生产 nginx 发布。详见前后端 `docs/releases/2026-07-01-管理后台视觉优化-v1.zh-CN.md`。

## 2026-07-01：用户端 NiMaBo 工作台视觉优化 v1（✅ 本地完成）

- 用户端 light theme 升级为白色侧栏、浅青工作区、悬浮场景卡片、圆角输入工作台和统一蓝绿按钮体系。
- 专家、技能、自动化、任务会话与集成页面同步复用卡片规范；保留暗色主题，增加三档响应式布局。
- API、数据和交互逻辑均未修改；首页/专家/技能/自动化浏览器实测正常，控制台无错误，`npm run build` 通过。
- 当前未做生产 nginx 发布。详见前后端 `docs/releases/2026-07-01-用户端视觉优化-v1.zh-CN.md`。

### 用户端视觉细节修复 v2（✅ 本地完成）

- 修复侧栏搜索区 flex 收缩问题，筛选按钮不再越出侧栏。
- 任务回答区取消误加的白色卡片背景，Agent 正文直接融入工作区；用户需求由深色气泡改为淡绿色气泡。
- `npm run build`、首页与已有任务对话页浏览器回归通过，控制台无错误；当前未发布生产 nginx。
- 详见前后端 `docs/releases/2026-07-01-用户端视觉细节修复-v2.zh-CN.md`。

## 2026-07-01：数据库管理模块（中心化）v3 —— 取代嵌入式（✅）

把数据库连接从"嵌在每个 Skill"改成**独立中心管理模块**，照搬模型管理模式（中心注册表 + 密钥入 `auth.json` 凭据池 + 响应脱敏 + 按 ID 引用）。修掉 v2 三大缺陷：密码冻进不可变版本历史轮换不掉、无法跨 skill 复用同一库、配置散落无处治理。

- **中心注册表** `web_database_profiles.json`（无密码）+ `GET/POST/PUT/DELETE /api/db-profiles`（仅管理员）。密码只入凭据池（`source:manual:web-db`，与模型 API key 同机制、明文落盘）；创建/更新事务化、失败回滚；**删除有引用守卫**（被技能绑定则 409）。
- **每个 profile 一个 stdio MCP** `db-profile-<id>`（单连接、0600、`-lazy-loading`）→ **强隔离**：技能绑哪些就只注入哪些工具集，结构上够不到没绑的库。进程数=库数量非 skill 数量。
- **技能改为按 ID 引用**：只存 `database_bindings`，退掉嵌入式 `database_connections` 写入路径 → **明文密码彻底离开 SKILL.md 和不可变版本快照**（核心安全修复）。运行时绑定 ID 解析优先选 `db-profile-*`（不依赖 config 顺序，与旧全局演示库同名连接不冲突）。
- **前端** 新增「数据库管理」tab（卡片列表 + 内联编辑器，密码"留空不改"同模型）；技能编辑器改为**勾选已登记的库**（原逐条填 Host/账号/密码的嵌入编辑区移除）。
- **迁移** `daily-operations-report`：一次性脚本（未烤进网关启动）把 3 条嵌入连接迁为中心 profile（bindings 同名零改绑定）、scrub 版本快照明文、删旧 `skill-db-*` MCP 与 runtime 文件。
- **E2E 全过**：密码不进注册表/config/日志（零命中）、留空保留、删除守卫 409、迁移后旧路径全清、3 个 `db-profile-*` MCP 在跑。**真实 agent-run 查库待模型余额恢复**（结构隔离已就位）。
- 备份点：`api_server.py.bak.20260701_121109`（Phase1 增量）、`…122952`（退嵌入）、`…133421`（选路优先）。
- 详见前后端 `docs/releases/2026-07-01-数据库管理模块-v3.zh-CN.md`。**取代** `2026-07-01-Skill动态数据库MCP-v2`。

---

## 2026-06-30：技能版本、附件与数据库 MCP

### 技能版本控制（✅）

- 管理员发布技能时手填版本号；全部历史版本保留、可查看、可回退，回退不删除历史。
- 用户端只使用最新版本并显示版本号；内置技能继续只读。
- 回退确认改页面内弹窗，不再使用浏览器原生确认框。

### 用户端输入框与附件（✅ 核心链路）

- 模型/技能/知识库等浮层点击页面其它区域即可关闭；移除假的“切换工作路径”按钮。
- 附件数量不设产品上限，前端每页 10 个、3 路并发；文件按 5 MB 分片、失败重试、显示上传/解析状态。
- 后端按工号和 session 存到 `/data/users/<uid>/.tl_agent_uploads`，对应 `hermes_<uid>` 可读；旧目录自动迁移。
- 大文件异步解析并写 manifest + FTS5；新增门控 `attachment_search`。`/v1/runs` 仅接受本工号本 session 的 ready 附件。
- 默认单文件 1 GB、保留 2 GB 磁盘余量，可由 `web_attachments` 调整；“数量不限”不代表磁盘无限。

### FreePeak 数据库 stdio MCP（🟡 演示完成，生产功能未完成）

- 官方 `db-mcp-server v1.10.0` 已从源码构建到 `/opt/db-mcp-server/server`；独立账户 `hermes_dbmcp` 通过 stdio 运行。
- 已接只读 SQLite 演示库 `db-demo`，只注册 `query_demo / schema_demo / performance_demo`；后台可显示并给专家勾选。
- 实测查询返回 3 条演示日报；写入被 SQLite `readonly database` 拒绝。
- `GET /api/mcp-servers` 对 stdio 只返回安全工具摘要，不泄露 command、args、配置路径或凭据。
- **未完成**：真实业务库、生产只读角色/脱敏视图、受控数据库 MCP 管理表单、Secret 存储、查询行数/慢查询/审计治理、启停/测试/轮换 UI、真实专家自然语言 E2E、版本升级与监控。
- 详细见前后端 `docs/releases/2026-06-30-技能版本附件与数据库MCP-v1.zh-CN.md`。

---

## 一、自动化「立即运行」改造

**问题**：点「立即运行」后长时间无反馈、且会卡死。

- **流式化**：`/api/jobs/{id}/run-now` 重写为复用 `/v1/runs` 的 SSE 事件流水线——分配 `run_id` + 队列，实时推 `reasoning / tool.started / tool.completed / message.delta / run.completed`；前端 `triggerJob` 改用 `streamRunEvents` 订阅，「运行记录」弹窗实时显示过程，结束落盘。以**创建者工号**身份执行（uid + 记忆隔离）。
- **存活秒表**：首个事件到达前显示「执行中…（已 N s）」，避免看起来卡死。
- **审批放开**：原卡死是因为任务要跑 `execute_code` 触发审批、但无审批 UI。
  - run-now：会话级 yolo（`enable_session_yolo`，**锁单次 run** `run_id`，不波及该工号并发聊天）自动放行。
  - 定时（scheduled）：`approvals.cron_mode: deny → approve`（config.yaml，mtime 即时生效、无需重启）。
  - 硬底线危险操作（删库 / 改 .ssh / 改 config）yolo 与 cron approve 都绕不过。

**根因澄清**：滞后主要是 agent 真实执行时间（冷启动 ~4s + LLM + 工具），非"等 tick"；冷启动优化（复用常驻 agent）评估后**未做**。

- **最小执行间隔收紧为 30 分钟（2026-06-29，✅）**：前端“按间隔”分钟输入最小为 30，切换单位/失焦时自动校正，提交时再校验；后端 `POST/PATCH /api/jobs` 同时拒绝 `every 29m` 和 `*/5 * * * *` 等小于 30 分钟的重复调度。单次、每天/每周任务不受影响；已有高频任务不静默改写。详见 `docs/releases/2026-06-29-自动化最小间隔-v1.zh-CN.md`。

---

## 二、专家模块（核心，五层）

WorkBuddy 式「专家」= **配置模板**（非常驻 Agent，运行时按配置临时实例化）。五层：①人设 ②方法论 ③工具链/技能 ④知识库 ⑤专家团。

### 阶段 1：人设 + 方法论 + 输出格式（✅）
- `catalogStore.js` 专家 schema 扩成五层全量（`rolePrompt/methodology/outputSchema/toolsets/skills/knowledgeBases/team`）+ `composeExpertInstructions()`（合成 system prompt，缺人设时用 role/description 兜底）。
- 管理端表单加 人设/方法论/输出格式；用户端「召唤」专家 → 合成 instructions 透传 `/v1/runs`（后端 hook 现成，零改动）。
- 实测：人设/方法论/输出约束全部生效。

### 全员共享存储（✅）
- 原管理目录存浏览器 cookie（不跨设备）。改为**后端全局存储**：`GET /api/catalog`（全员可读）+ `PUT /api/catalog`（仅管理员），存 `{HERMES_HOME}/web_catalog.json`。
- 鉴权：工号白名单 env `HERMES_WEB_ADMINS=<管理员工号>`（空则拒所有写）。
- 前端 `fetchAdminCatalog/saveAdminCatalog`，App/Admin 改异步加载。

### 管理端登录（✅）
- 管理端加登录页（工号 `admin`、无密码、同前台信任模型，存 localStorage），去掉原"右上角填工号"输入；登录工号作为写入的 `X-Hermes-Session-Key`。

### 阶段 2：工具链（✅）
- `_create_agent` 加 `toolsets` 参数，做 **请求 ∩ 平台默认** 交集收窄（只能限制不能越权）；`/v1/runs` 解析 body `toolsets` 透传。
- 管理端表单加工具链勾选器（喂 `/v1/toolsets`，只列平台已启用的）；绑的是**真实 Hermes 工具集**。
- 实测：`toolsets:['web']` → 日志 `run toolsets narrowed: ['web'] (from 12)`。

### 阶段 B：技能（专家绑技能）（✅）
- 专家可绑**真实 Hermes 技能**（`/v1/skills`）。后端 `_load_skills_preamble()`（`skill_view` 加载技能内容，镜像 cron）+ `/v1/runs` 解析 `skills` 把内容追加进 instructions。
- 管理端表单加技能勾选器（带**搜索框** + 已选计数）。实测 `skills:['dogfood']` 生效。

### 阶段 4：专家团（✅ Level B，一等实体）
- **专家团 = 与专家平级的一等实体**：后台独立「专家团」管理 tab 编辑（团名/描述/分类/团长编排说明/成员=从已有专家选）；前台"专家团"标签自动出现、可直接召唤整团。存于 catalog `teams`（`/api/catalog` 持久化，端点 shape-agnostic 无需改后端）。
- 召唤一个团时，前端解析成员完整配置作 `team_members` 透传；后端 `_compose_team_preamble()` 服务端加载成员技能内容、拼成完整套件（人设+方法论+技能+工具集）+ 编排指令追加到团长 system prompt，自动加 `delegation` 工具集。团长用**现成 `delegate_task`**（未改核心 `delegate_tool.py`）派发并整合。
- 实测：带 team_members 的 run → 团长 `delegate_task` ×2、子代理返回、整合输出。
- **取舍**：忠实（成员是真实完整配置）但派发由团长 LLM 驱动；完全服务端可复现需改核心委派引擎，生产网关风险过大，故未做。
- **已写入 4 个示例专家团**（成员引用真实种子专家，写进 `/api/catalog`，全员可见）：运行日报 / 工艺调参 / 管网泵站 / 达标合规。

---

## 三、技能模块（用户端闭环 + 网页自建 + 统一分类）✅

**问题**：后端/管理端早已是真实技能，但**用户端整块是装饰**——市场是写死的营销卡片（假下载量/评分/SkillHub/套件 tab）、"已安装"是种子假数据、聊天框「选择技能」选了**根本没进 run**（死代码）；且无法在网页建技能、分类前后台对不上、后台列表一大坨。本模块做成端到端闭环。

### 用户端真实技能市场（✅）
- 市场页数据源改为 `GET /v1/skills`，列真实技能（名/描述/分类）+ 搜索 + 真实分类筛选；**删掉全部假数据**（下载量/评分/SkillHub/套件三 tab）。
- `App.vue`：`allSkills` ← `fetchSkills()`，enrich 出首字母图标 + 稳定配色。

### 按工号 opt-in 安装（✅）
- 新增 `GET/PUT /api/my-skills`：每工号独立"已安装"集合，存 `{HERMES_HOME}/web_user_skills.json`，**只读写本工号那格**。
- 用户在市场点"安装/移除"即时落盘（乐观更新 + 失败回滚）；"已安装" = 真实技能 ∩ 本工号已装。

### 聊天真正用上技能（✅，关键修复）
- 聊天框「选择技能」由摆设改为**多选**；发消息时 `skills = 去重(专家自带技能 ∪ 用户手选)` 透传 `/v1/runs`，后端 `_load_skills_preamble` 把技能内容加载进 system prompt，agent 按 SOP 执行。
- **这是原型最大缺陷的修复**——技能从"能看见"变"真能用"。

### 网页建文本 SOP 技能（✅，管理员）
- 管理员网页"新建技能"：填 名/分类/版本/描述/Markdown 正文 → 后端写为 `~/.hermes/skills/<分类>/<名>/SKILL.md`。端点 `GET/POST/PUT/DELETE /api/skills`。
- **安全边界（代码 vs 非代码）**：只写**纯文本 Markdown**（不含可执行代码）；frontmatter 打 `metadata.hermes.web_managed: true` 标记，**编辑/删除只认带标记者** → 内置/打包技能永不会被网页删。校验：名 `[A-Za-z0-9_-]{1,64}`、分类路径安全（允许中文、禁 `/ \ ..`）、正文 ≤200KB、重名拒 409。

### 统一分类系统 + 分类管理（✅）
- 分类有了**唯一来源** `catalog.skillCategories`（存全局目录，管理员写、前台读）——**后台建技能选的分类 = 前台市场筛选的分类**，一套。`catalogStore.normalizeCatalog` 加该字段 + 常量 `SYSTEM_SKILL_CATEGORY="系统/内置"`（首次用 7 个默认分类兜底）。
- 64 个内置技能（英文分类 apple/mlops/creative…）统一归保留大类「系统/内置」，中文业务分类区保持干净。
- 「管理分类」弹窗（技能管理页入口）：**新建**（应用内弹窗，非浏览器 `prompt`）、**改名**（级联——把在用该分类的技能逐个移到新分类，前台同步）、**删除**（仍有技能在用则拦截、提示先迁移）；新建技能下拉「＋ 创建新分类」走同款弹窗、建好回选；编辑技能可改其分类（即删除前迁移技能的方式）。
- 后端 `PUT /api/skills/{name}` 扩展支持改 `category`：分类变化时**移动技能目录** `skills/<新分类>/<名>/` + 改 frontmatter。

- **取舍**：① 预置 64 个技能**全留**（多为通用/国外工具，对污水场景是噪音但不碍事；要收窄改 `config.skills.disabled` 即可、即时生效可回滚）。② 改名级联为前端逐个 `PUT`（技能量大时小概率部分失败、会提示重试）。
- **数据流**：管理员建技能/管分类 → 写 `~/.hermes/skills/` + `catalog.skillCategories` → 用户端市场拉 `/v1/skills`（按统一分类归类，内置归"系统/内置"）→ opt-in 安装 `/api/my-skills` → 聊天勾选 → 透传 `/v1/runs` → agent 加载技能执行。
- 详见 `docs/releases/2026-06-24-技能模块-v1.zh-CN.md`（前/后端各一份）。

---

## 四、知识库 / RAG 模块（阶段 3，✅）

专家五层配置的第④层。从"`kb_search` 仅骨架"做到端到端：上传→切块→索引→混合检索→rerank→作答。详见 `docs/releases/2026-06-25-知识库RAG模块-v1.zh-CN.md`（前/后端各一份）。

### 阶段 3a：FTS5-first 关键词检索（✅）
**问题**：第④层是空壳——`plugins/kb-search` 只有骨架、`_query_vector_store` 未实现；无任何入库链路；前端 `knowledgeBases` 纯装饰、`/v1/runs` 不解析。
- 新增 `gateway/kb_store.py`：单 SQLite `{HERMES_HOME}/kb/index.sqlite` + 原文留底；解析(txt/md/pdf/docx/xlsx)→切块(~500字/重叠80)→ FTS5(trigram) 索引 + bm25 检索。隔离靠列(`namespace`=public/`user_<工号>` + `kb_name`)，查询恒带 WHERE。
- `/v1/runs` 解析 `knowledge_bases`：注入会话 `HERMES_SESSION_KB_NAMES`(+补 `user_id`)、确保 `kb_search` 进 toolset、追加前导。**库范围/身份只从服务端注入、不信任工具参数**。
- 插件 `kb_search` 实现；**未授权即惰性返回空**。KB 管理端点 `/api/kb/*`(上传 multipart/列/删/统计/清库，仅管理员)。

### 阶段 3b：语义检索（✅）
**问题**：FTS5 只认字面，"溶解氧"vs"含氧量"搜不到。
- 新增 `gateway/kb_embedding.py`：embedding(SiliconFlow `bge-m3`,OpenAI SDK)+ rerank(`bge-reranker-v2-m3`,httpx)，**config 可插拔**(`kb.embedding`/`kb.rerank`，改 base_url 即换线上/本地)，key 走 env `SILICONFLOW_API_KEY`。
- 向量库 **sqlite-vec(vec0,cosine + namespace/kb_name 元数据 KNN 过滤)**；`chunk_vectors` BLOB 表始终写、作 numpy 兜底 + 迁移源；`migrate_vectors_to_vec0` 回填历史。
- `kb_store.search` 改**混合**：FTS5 + 向量并行召回 → **RRF 融合** → rerank → TopK。**逐级降级**(无 key→纯 FTS5；rerank 挂→融合序)。新增 `/api/kb/{kb}/reindex`。

### 删除 / 显示一致性修复（✅）
- 删库由"只删前端卡片"改为**连服务器文档/FTS5/向量一并清**(`DELETE /api/kb/{kb}`)，带二次确认。
- 去掉前端 5 个演示假库的种子合并(种子库原本删不掉)；新建知识库**选了文件真正上传**(原只记文件名)；去掉添加标签/Notion/Web 数据源/假成功页参数等装饰。
- 管理端 KB 列表 = **catalog 卡片 ∪ `/api/kb/stats` 实有文档库**，根治"有文档没卡片"的隐形库。
- 预置 4 个真实参考库(排放标准规范/工艺运行SOP/设备维护/化验水质指标，依 GB 18918-2002 与国标方法编号)。

**取舍**：①FTS5-first 先零依赖打通再加语义。②向量库最初用 numpy 暴力(避部署风险)、后按要求切回计划的 **sqlite-vec**；numpy 留兜底；**未用 Qdrant**(接口已抽象、规模大再换)。③融合用 **RRF**(免归一化，比 PRF/分数加权稳)。④**数据出网**:文档块+查询发 SiliconFlow，已确认接受，缓解=日后本地自托管 bge-m3。⑤插件 standalone 须 `hermes plugins enable kb-search`+重启才加载。

**数据流**：管理员传文档→解析/切块→FTS5+向量库 ‖ 专家绑库/聊天选库→`/v1/runs(knowledge_bases)`→注入授权→`kb_search`→FTS5∥向量召回→RRF→rerank→TopK→LLM 作答。

### 知识库配置流程 v2（2026-06-29，✅）
- 后台知识库卡片重做；建库由“上传即成功”改为“数据源 → 分段 → 高质量索引 → 混合检索 → 创建”。
- 模型管理前端按“对话 / Embedding / Rerank”分类；新增与编辑采用和专家一致的整页工作区。知识库卡片统一使用数据库/知识节点图标，不再显示名称首字。
- 每库持久化分段长度/重叠、Embedding、Rerank、Top K、Score 阈值；后端入库、重建与检索真实读取这些设置。
- 模型管理统一支持 `chat / embedding / rerank`；内置 `bge-m3`（1024 维）与 `bge-reranker-v2-m3`，可继续登记多个同类模型供知识库选择；非对话模型不会进入聊天模型列表或 Agent run。
- 多知识库使用不同 Embedding 时按库分别生成查询向量，避免跨向量空间比较；检索方式仍固定为 FTS5 + 向量 → RRF → Rerank。
- 线上后端最终备份：`api_server.py.bak.20260629_160840`、`kb_store.py.bak.20260629_160840`；`kb_embedding.py` 初次部署备份为 `kb_embedding.py.bak.20260629_155617`。详见 `docs/releases/2026-06-29-知识库配置流程-v2.zh-CN.md`。

---

## 五、新增工具（MCP / 自写插件）

**入口**：专家工具链区「＋ 新增工具」按钮 → 二选一。

- **接入 MCP（url）**：填 名称 + http(s) URL + 可选 Authorization → `POST /api/mcp-servers`（仅管理员）→ 用 `read_raw_config`+`save_config` 安全写 `config.yaml` 的 `mcp_servers` → `discover_mcp_tools()` 幂等热重载 → 出现在专家工具链供勾选（带删除）。
- **自己写插件**：弹窗指引（把插件放服务器 `~/.hermes/plugins/<名>/`）+「重载插件目录」按钮（`POST /api/plugins/reload`）。
- **安全边界 = 代码 vs 非代码**：url 型 MCP / 文本 SOP 技能可走网页；**command 型 MCP（本地起进程）与自写插件（Python 代码）= 代码，不经网页**（运维放入，网页只重载/列出/给专家选）——避免网页 RCE。仅管理员可写。
- **Skill 动态数据库 MCP（2026-07-01，✅）**：这是固定二进制的受控例外，不开放任意 command。管理员可在 Skill 内配置 MySQL `host/port/database/username/password`；后端生成 0600 临时配置并启动独立 `skill-db-<skill>` stdio MCP。新增数据库只改 Skill，连接随版本保存/回退；管理 API 不回传密码明文。详见 `docs/releases/2026-07-01-Skill动态数据库MCP-v2.zh-CN.md`。
- 端点：`GET/POST/DELETE /api/mcp-servers`、`POST /api/plugins/reload`。实测增列删 + 鉴权 + url-only 全通过。

---

## 六、后台治理 + 模型管理 + 交互收口（✅）

**问题**：后台顶部统计散落在各模块、发布记录是前端本地假数据；工具入口仍混在专家编辑器；新增/编辑表单以遮罩弹窗覆盖页面；用户端模型列表写死且保留“配置自定义模型”占位，选择结果没有进入 run；技能虽然真实透传，但用户看不到当前带了哪些技能。

### 后台概览与发布记录合并（✅）
- 新增独立「概览」模块，把全局标题、技能/专家/知识库/文档统计、工具接入和内容资产状态集中到首屏；其它模块只保留紧凑当前标题。
- 独立「发布记录」导航合并进概览「最近发布」。新增 `GET/POST /api/publish-logs`，数据存 `{HERMES_HOME}/web_publish_logs.json`；保存技能、专家、知识库、基础设置等操作会写服务器记录，不再依赖前端假数组。
- **取舍**：发布记录目前是轻量操作摘要，不是审计日志；上限 100 条、无分页/删除。

### 工具管理拆分（✅）
- 从专家“工具链”配置中拆出一级「工具管理」，含「系统工具 / MCP 管理 / 插件管理」三个子模块；专家编辑器只选择已有工具集，不负责接入。
- 新增 `GET /api/plugins` 列服务器发现的插件；插件重载改 `discover_plugins(force=True)`；MCP 仍走 `GET/POST/DELETE /api/mcp-servers`。
- **数据流**：运维放插件或管理员接 MCP → 工具管理发现/重载 → `/v1/toolsets` → 专家编辑器勾选 → `/v1/runs(toolsets)` 收窄。

### 新增/编辑由遮罩弹窗改为模块内铺开（✅）
- 技能、专家、专家团新增/编辑表单改在各自列表工作区内铺开，关闭后回列表；知识库文件/设置等真正跨上下文操作仍保留弹窗。
- 修复专家工具、知识库、技能选择区域在内联编辑器中的高度/滚动问题。

### 模型管理（✅，真实配置 v2 已部署）
- 后台新增一级「模型管理」：搜索、新增、编辑、启停、删除自定义模型；用户端模型下拉只读 `GET /api/models`，删除「配置自定义模型」。
- 后台现在可真实配置 Base URL、API Key、协议模式与上下文长度；保存后自动生成专属 `custom:web-*` Provider，行为参数写 `config.yaml`，密钥写 Hermes 原生 `auth.json` 凭据池，前端与 Agent/知识库运行时立即共用。
- **安全边界**：`web_models.json` 仍只保存模型 ID、真实模型名、Provider 引用和展示元数据；API Key 不进入模型目录、接口响应、浏览器存储或日志。普通用户的 `GET /api/models` 不返回 Base URL/凭据状态，只有管理员可见脱敏连接状态。
- 模型删除会同时移除目录项、专属 Provider 和凭据池键；编辑时 API Key 留空表示保留原凭据。
- `/v1/runs` 新增可选 `model`：`Auto` 沿用默认；具体模型严格按启用目录 ID 解析。未知模型 → 400，停用模型 → 403，Provider 不可用 → 400。
- 运行时复用 Hermes `resolve_runtime_provider(requested, target_model)`，覆盖 API key/OAuth/API mode/custom provider/credential pool，不另造 Provider 解析。
- 旧版 7 个无 Provider 的演示模型保留在后台但自动停用；用户端接口失败只回退 `Auto`，不再展示假模型。
- **数据流**：管理员在后台填写真实连接 → `/api/models` 将目录写入 `web_models.json`、行为配置写入 `config.yaml`、密钥写入 `auth.json` → 前台只列 enabled → `/v1/runs(model=id)` 或知识库检索 → Provider resolver → 调用真实端点。
- 详见 `docs/releases/2026-06-29-模型管理模块-v1.zh-CN.md` 与 `docs/releases/2026-06-30-模型真实配置-v2.zh-CN.md`（前/后端各一份）。

### 技能选择可见性（✅）
- 输入框选技能后显示 chip，可点击取消；创建任务时保存 `skillObjects` 快照，任务对话的用户消息上方持续显示本会话技能。
- 执行链路不变：`skills = 专家自带 ∪ 用户手选` 去重后真实透传 `/v1/runs`。

### 自动化表单收口（✅）
- 新增自动化任务弹窗移除无效 `Auto / Skills` 占位按钮；生效日期区间使用 `YYYY-MM-DD 至 YYYY-MM-DD` 示例。
- 后端任务存储增加 `active_from / active_until`，创建/读取均真实持久化；空值表示长期有效。

### 账号语言 + 帮助与反馈（✅）
- 用户端支持简体中文 / English 即时切换；内置导航、表单、场景与自动化模板均双语，用户生成内容和后台业务资产保持原文。
- `GET/PUT /api/user-preferences` 按工号保存语言到 `{HERMES_HOME}/web_user_preferences.json`，换设备登录仍保持；localStorage 仅作接口不可达时兜底。
- 「帮助与反馈」提供帮助文档、站内反馈、联系我们；帮助内容基于前端 README 的真实能力重写，联系邮箱为 `tsingluo@163.com`。
- `POST /api/feedback` 写 `{HERMES_HOME}/web_feedback.json`（最多 1000 条），正文不进日志；`GET /api/feedback` 仅管理员可读。隐私政策 / 服务协议因暂无正式文本而不展示。
- 管理后台新增一级“意见反馈”模块，支持数量统计、分类筛选、关键词搜索及反馈详情；当前为只读，不提供回复与状态流转。
- 详见 `docs/releases/2026-06-29-账号语言与帮助反馈-v1.zh-CN.md`（前/后端各一份）。

---

## 七、部署与运维

- **gateway 是 systemd 托管** `hermes-gateway`（非旧的 nohup）；重启 = `systemctl restart hermes-gateway`。
- **数据库 MCP 演示部署**：`db-mcp-server v1.10.0` 从官方源码构建（官方 npm 包实际 404，`v1.9.0` 标签存在上游编译错误）；二进制归 root、子进程降权为 `hermes_dbmcp`，配置/数据库目录只允许 root 与该组访问。升级前必须重新编译和跑查询/拒写回归，不直接追 `main/latest`。
- **部署方式**：本地改 → `ssh hermes` 上传到 `/root/api_server.new.py` → venv `py_compile` 校验 → 备份线上 → 覆盖 → 重启 → 验证（带启动失败自动回滚）。每次留 `api_server.py.bak.<时间戳>`。建议补 `ruff check`（上游强制 PLW1514 文件编码规则）。
- systemd 已加 `TimeoutStopSec=210`（默认 90s < drain 180s 会打断 drain）+ daemon-reload。
- **关键备份点**（可回滚）：`api_server.py.bak.20260623_142840`（专家团）、`…20260623_165833`（技能端点）、`…20260624_144004`（技能改分类）、`…20260626_160800`（发布记录）、`…20260629_100830`（模型管理规范化前）、`…20260629_110139`（自动化 30 分钟下限前）、`…20260629_143453`（账号偏好/反馈端点前）；另有 `config.yaml.bak.*`、`hermes-gateway.service.bak.*`。
- ⚠️ **SSH 隧道**：本地 `ssh -L 8642:127.0.0.1:8642 hermes` 联调通道；裸隧道无保活、部署重启/空闲会断、需手动重连。建议加 `-o ServerAliveInterval=30 -o ServerAliveCountMax=3`，或用 `autossh` 自动重连，或在 `~/.ssh/config` 的 `hermes` 块写 `ServerAliveInterval 30`。
- ⚠️ 上线前在服务端重新生成 `API_SERVER_KEY` 并同步前端，避免调试期凭证遗留。

---

## 八、仍待做

- **数据库 MCP 后续生产加固**：中心「数据库管理」模块（v3，按 ID 引用、per-profile 强隔离、密码入池、删除引用守卫）+ 表结构查看功能（v1）已完成并部署。仍需：真实业务库只读角色、Schema/脱敏视图白名单、最大行数/慢查询/并发/审计/取消、Secret 加密或引用，以及**模型余额恢复后的真实 agent-run 查库 E2E**（结构隔离已就位）。v3 退化的旧嵌入式直连死码（`_normalize_skill_database_connections` 等旧 helper、`skill-db-*` 同步路径）已在 2026-07-10 本地清理，待随下一次后端发布上线。
- **附件运维完善**：按真实容量确定单文件上限、磁盘余量和保留期；补跨刷新断点续传记录、主动取消/删除、会话级容量配额及大批量压力测试。核心上传/解析/检索链路已通。
- **公网入口放行**：前端已由 nginx 发布到 `/var/www/html`，`/` 与 `/admin` 及 API 反代均已在服务器内验证；云安全组当前仍会关闭公网 80 连接，需在云平台放行 TCP/80（后续正式域名建议再配置 HTTPS/443）。
- **知识库 / RAG 进阶**（核心已完成，见上「四」）：本地自托管 embedding/rerank（解数据出网）、Qdrant 向量后端（语料规模大时）、个人库（`user_<工号>`）上传 UI——口子均已留，按需再做；rerank 排序可再调优。
- **专家团 Level B 进阶**：完全服务端可复现派发（需改核心 `delegate_tool.py`）；子代理审批策略（`delegation.subagent_auto_approve`）。
- **run-now 冷启动 ~4s**：可选优化（复用常驻/预热 agent）。
- **并发上限** `_MAX_CONCURRENT_RUNS=10`：100+ 用户上线前评估调大。
- **模型 Provider 目录**：后台 Provider 暂为文本输入；可后续新增”服务器已配置 Provider”只读端点和下拉，减少拼写错误。
- **具体模型接入**：当前只有 `Auto` 启用；需先由运维在服务器配置 Provider 凭据，再由管理员登记并启用真实模型。
- **发布记录增强**：当前仅 100 条轻量摘要；如需审计能力，需加操作者、资源 ID、精确时间、分页和不可篡改策略。

---

## 九、交接（重开对话用）

- **（2026-07-16）对话停止生成按钮已部署**：运行中回复的追问区发送按钮切换为停止方块；点击后立即停止本地逐字播放、断开当前 SSE，并调用既有 run stop 接口。已处理停止与状态轮询、已缓冲增量事件的竞态，保留已显示回答及输入框草稿。生产资源 `index-Bu2xkKf7.js` / `index-DKyxIYhB.css`，服务与接口健康、浏览器无控制台错误；未重启 gateway，未 reload nginx，未产生非 Git backup。

- **（2026-07-06）前台参考主题比例校准本地完成**：根据用户 `test.html` 将默认三栏比例校准为左 256px / 主区自适应 / 右 320px、顶栏 56px；侧栏宽度偏好改用 `hermes_workspace_sidebar_width_v2`，旧 `hermes_sidebar_width` 不再影响默认比例。首页提示区、输入框宽度、对话字号、输入区内边距/高度、侧栏节奏和右侧工作面板间距已二次收紧；专家/技能/自动化等非首页/对话页面不再预留右侧空列；本轮继续按 Tailwind 默认规则补齐 line-height、间距、圆角和固定三栏尺寸。前端构建通过，尚未发布生产。

- **（2026-07-06）前台冗余代码清理本地完成**：删除旧 localStorage 任务迁移清理、旧 run-now 无 `run_id` 轮询兜底和旧 MCP 配置 screen 专属样式；当前自动化立即执行要求 `run_id` 并订阅 `/v1/runs/{run_id}/events`，未返回时明确报错。前端构建通过，尚未发布生产。

- **（2026-07-06）前台统一参考主题已部署**：按用户 `test.html` 统一 Inter 14/11px、侧栏 256px、右栏 320px、顶栏 56px、灰白/蓝色板及弱阴影；删除 `styles.css` 后半部 5 代历史覆盖共 1,598 行，现由基础 `styles.css` + 唯一 `workspace-theme.css` 构成。生产资源 `index-CYy6cOEj.js` / `index-CU3Zv7fs.css`，备份后缀 `20260706_101834`。

- **（2026-07-06）模型实名与 KB 枚举已部署**：Auto Run 状态、`/v1/models` 和概览模型占比统一显示真实默认模型 `deepseek-v4-pro`；历史 Hermes Agent 指标聚合时自动归一。`kb_search` 返回授权库完整 documents/document_count，数量类问题不再按 Top K 分段推算。`bge-m3` 已重新启用，“污水处理厂”164 个分段已重建。真实 Run `run_3743d5aea246463295bb631afdfd1a1d` 正确回答 8 个水厂。后端备份后缀 `20260706_091943`。

- **（2026-07-06）旧版前端清理**：删除后台 8 套 `false` 管理模板、旧反馈布局、前台不可达 plugins/MCP screen 和后台旧侧栏空按钮；顶栏搜索已接各页真实过滤，任务暂停已接真实 stopRun。生产资源 `index-BQKrNgds.js`，前端备份后缀 `20260706_090802`。2026-07-05 初版按钮报告存在把隐藏旧 DOM 当当前 UI 的误报，已用 `docs/testing/2026-07-06-当前代码审计与复核-v1.zh-CN.md` 更正。

- **（2026-07-05）全站按钮第一轮测试**：知识库统计卡已压为 66px，管理员名前两个空按钮已删除并发布（资源 `index-QuGT4YZU.js`）。生产实测核心 GET 接口 12/12 为 200、控制台无 error/warn。发现前台暂停/添加插件/MCP Hub/MCP 保存 4 个 P1 空按钮；后台侧栏 Help/Settings/状态、模型/数据库静态分页、全局搜索、浏览器标题同步等 P2/P3 问题。详见前端 `docs/testing/2026-07-05-全站按钮功能测试报告-v1.zh-CN.md`。发布脚本必须在复制后执行目录 0755/文件 0644 并校验 JS/CSS MIME，避免 nginx 因目录 0700 回退 index.html。

- **（2026-07-05）概览真实统计已部署**：六张卡统一读取 `GET /api/dashboard/summary`；线上实测 Agent 18、技能 70、登记数据库 1、知识库文档 13、去重具体工具 32、待处理反馈 1。反馈支持 `PATCH /api/feedback/{feedback_id}` 状态流转。前端资源 `index-BZ1P8i6I.js`；本次备份后缀 `20260705_192911`。

- **（2026-07-09）意见反馈处理确认本地完成**：后台意见反馈列表新增“处理”按钮，点击后弹出确认框（右上角 X、取消、确认）；确认复用 `PATCH /api/feedback/{feedback_id}` 写入 `{"status":"resolved"}`，后端记录 `handled_at/handled_by`，前端从当前列表移除该反馈并刷新概览待处理统计。前端构建通过；本机 Python 为 WindowsApps 占位程序，后端 pytest 需在服务器 venv 执行。

- **线上后端**：`hermes-gateway` systemd 运行中（主机 `ecm-6735`，venv `/usr/local/lib/hermes-agent/venv/bin/python`）；MariaDB 数据目录 `/var/lib/mysql/`，模拟库 `tl_plant_ops/tl_lab_quality/tl_equipment`。数据库 MCP 二进制 `/opt/db-mcp-server/server`（v1.10.0）。**（2026-07-01 v3）** 中心注册表 `/root/.hermes/web_database_profiles.json`（无密码），每 profile 配置 `/root/.hermes/runtime/db-profiles/<id>.json`（0600），密码入 `auth.json` 凭据池（`custom:web-db-*`）。`daily-operations-report` 已迁为绑定 3 个中心 profile（`plant_ops/lab_quality/equipment`）；旧 `skill-db-*` MCP 与 `runtime/skill-databases/*` 已删。旧全局演示库 `mysql-demo`（`/etc/hermes-mcp/mysql-demo.json`）仍在，但绑定解析优先中心 profile。附件根目录 `/data/users/<uid>/.tl_agent_uploads`。
- **后端改动流程**：本地改 `Hermes-2/hermes-agent-main/gateway/platforms/api_server.py` →（本机无 Python，用服务器 venv 校验）`cat 文件 | ssh hermes 'cat > /root/api_server.new.py && venv/python -m py_compile …'` → 备份 + 覆盖 + `systemctl restart hermes-gateway` + 验证（带回滚）。`ssh hermes` = `root@<服务器IP>`（免密；实际 IP/主机见内部运维记录，不入库）。⚠️ sshd 有 MaxStartups 限流，合并成尽量少的连接。
- **前端生产**：nginx 已发布 `/var/www/html`；前台入口 `/`，后台入口 `/admin`，反代 `/v1`+`/api` 并在服务端注入 Authorization。当前云安全组未放行公网 80；本机临时可通过 SSH `-L 8080:127.0.0.1:80` 验证正式站点，原 8642 联调隧道也已恢复。
- **文档结构/收尾纪律**：唯一对接总览 = 本文件（后端 `docs/releases/WORK.md`，前后端合一）；每当用户说“总结”或一个任务完成，必须：① 前端 `prototype-front-2` 与后端 `hermes-agent-main` 各写一份 `docs/releases/YYYY-MM-DD-<模块>-vN.zh-CN.md`，结构含背景、逐项变更、API、文件、数据流、部署、取舍、兼容性、验证、限制；② 更新本文件的已做/待做/交接/端点；③ 有跨会话且代码看不出的事实时按需更新记忆。不再用 per-repo WORK_SUMMARY。
- **详细状态见记忆**：`rag-kb-module`（知识库/RAG 3a+3b+sqlite-vec+修复）、`skills-module`（技能模块）、`experts-module`（专家五层+专家团+MCP）、`server-deployment-state`（云端/多用户/cron/部署史）、`coding-conventions`、`integration-decisions`、`runs-api-contract`。
- **建议下一步**：在云安全组放行 TCP/80（或直接配置域名与 HTTPS/443），随后从公网完成登录与用户管理浏览器 E2E；数据库侧继续完成只读角色、查询治理和真实专家 E2E。

---

## 附：主要端点一览（二次开发新增/改造）

| 端点 | 说明 |
|---|---|
| `POST /v1/runs` | 增 `instructions`(人设/方法论)、`toolsets`(收窄)、`skills`(加载内容)、`team_members`(专家团)、`knowledge_bases`(知识库,注入授权+kb_search)、`model`(后台启用模型 ID) 入参 |
| `GET /v1/toolsets`、`GET /v1/skills` | （Hermes 原有）供选择器拉真实工具集/技能 |
| `POST /api/jobs/{id}/run-now` | 流式（返回 run_id，事件经 `/v1/runs/{id}/events`），会话级 yolo 放行 |
| `GET/PUT /api/catalog` | 全局管理目录（全员读 / 管理员写）：`experts / teams / knowledgeBases / skillCategories` |
| `GET/PUT /api/my-skills` | 按工号 opt-in「已安装」技能集合 |
| `GET /api/business-artifacts/{artifact_id}/download` | 当前登录用户下载业务系统工具生成的用户隔离 Excel 产物 |
| `GET/PUT /api/user-preferences` | 按工号读取/保存用户端语言（`zh-CN / en-US`） |
| `POST /api/feedback`、`GET /api/feedback` | 用户提交反馈 / 管理员读取反馈；服务器持久化，正文不进日志 |
| `GET/POST/PUT/DELETE /api/skills` | 网页建文本 SOP 技能（管理员；PUT 含改分类移目录） |
| `GET/POST/PUT/DELETE /api/db-profiles` | **（2026-07-01 v3）中心数据库注册表**（仅管理员）：无密码目录，密码入 `auth.json` 凭据池；每 profile 物化 `db-profile-<id>` 单连接 stdio MCP；删除有引用守卫（被技能绑定 409）；留空更新保留密码 |
| Skill 的 `database_bindings` | 技能只存 profile ID 引用（**v3 退掉嵌入式 `database_connections`**）；`/v1/runs` 解析绑定 → 注入 `db-profile-<id>` 工具集（优先中心 profile） |
| `GET/POST/DELETE /api/mcp-servers` | MCP 接入（仅 url 型，管理员写） |
| `GET /api/mcp-servers` 的 stdio 摘要 | 运维配置的 command 型 MCP 可只读展示 `transport/tools/toolCount`；不返回 command/args/凭据 |
| `POST /api/attachment-uploads`、`PUT …/chunks/{index}`、`POST …/complete` | 附件初始化、分片上传、合并与异步解析 |
| `GET /api/attachments/{session_id}` | 会话附件 manifest 分页清单 |
| `GET /api/plugins`、`POST /api/plugins/reload` | 列服务器已发现插件 / 强制重扫 `~/.hermes/plugins` |
| `GET/POST/PUT/DELETE /api/models` | 模型目录全员读、管理员写；后台同步真实 Provider/凭据，普通响应不含连接状态，任何响应不含密钥 |
| `GET/POST /api/publish-logs` | 概览最近发布记录（全员读、管理员追加），服务器持久化 |
| `GET /api/dashboard/agent-trend` | 按 `24h/7d/30d` 时间桶聚合真实 Agent run |
| `GET /api/dashboard/summary` | 概览六张统计卡的服务端统一口径；配置量、文档量、具体工具量和待处理反馈不再由浏览器拼数 |
| `GET /api/dashboard/model-usage-share` | 近 30 天真实 run 模型调用占比 |
| `GET /api/dashboard/kb-hit-rates` | 近 30 天各知识库 run 级检索命中率 |
| `PATCH /api/feedback/{feedback_id}` | 管理员更新反馈状态（新反馈/处理中/已完成），概览待处理数按状态汇总；写入 `resolved` 时记录 `handled_at`、`handled_by` |
| `POST /api/kb/{kb}/documents`、`GET /api/kb/documents`、`DELETE …/{doc_id}` | KB 文档上传(multipart)/列/删（管理员） |
| `POST /api/kb/{kb}/reindex`、`DELETE /api/kb/{kb}`、`GET /api/kb/stats` | 重建向量 / 清库（管理员）/ 各库真实文档数 |
| `GET/POST/PATCH /api/jobs/*` | 定时任务（按工号隔离；重复调度最短 30 分钟） |
| `GET/POST /api/web-conversations` | 服务端对话历史（按工号隔离） |
| `GET /api/admin/users/{employee_id}/conversations`、`GET …/{session_id}` | 管理员按需读取用户会话摘要和脱敏问答详情；只读，不返回内部 history、推理、工具参数或附件 |
# 2026-07-02 自动化稳定性、对话导出与专家排序

- 自动化任务默认串行调度，解决多个长任务同分钟启动导致模型连接集中 `Broken pipe`；真实立即执行基线 10/10 成功。
- 对话“导出结果”已接通服务端 Markdown 导出，并按工号校验归属。
- 专家“热门/最新”已改为服务端排序；召唤专家会累计热度，服务端目录现含 14 个专家。
- 详见 `docs/releases/2026-07-02-自动化导出与专家排序修复-v1.zh-CN.md`。

---



# 2026-07-22 用户级业务工作流 Skill

- 已将业务查询 Run 中的多个成功步骤聚合为无密工作流候选，用户显式确认后保存为当前账号隔离的个人 Skill。
- `WorkflowRecipe` 已具备跨系统步骤、输入 Schema、参数映射和确定性只读重放能力；保存、列表、删除、运行和业务系统引用保护接口均已接通。
- 个人业务 Skill 已并入现有技能目录和用户安装集合；其他用户不可见、不可运行，客户端也不能覆盖工作流、系统或操作标识。
- 前台结果工具栏和自然语言均可打开保存窗口；技能卡片保持现有样式，选择后通过动态参数弹窗填写必要参数，再使用原发送入口运行。
- 后端生产专项测试共 `31 passed`，前端最终构建转换 617 个模块；前后端源码、运行时插件和最终哈希资源已部署。
- `hermes-gateway` 本轮只重启一次；nginx 未修改或 reload；未写入真实用户工作流或其他非 Git 数据，未产生非 Git backup。
- 最终 gateway/nginx active，首页与 `/health` 为 200、未登录 `/api/auth/me` 为 401；新 JS/CSS/图表块/字体均为 200，浏览器控制台和页面错误为空，gateway 重启后无 error 级日志。
- 详见前后端 `docs/releases/2026-07-22-用户级业务工作流Skill-v1.zh-CN.md`。

---

# 2026-07-22 审批弹窗交互修复

- 审批事件改用事件自身 `run_id`；审批接口 409 错误码可被前端识别，过期审批自动收口并按未执行处理。
- “拒绝”、遮罩和右上角 X 均可立即关闭弹窗并尽力提交拒绝，不再因后端审批会话已失效而把用户困在弹窗中。
- 审批详情覆盖全局 `pre` 的 500px 最小高度，改为按内容自适应并仅在超过 180px 时滚动。
- 唯一一次前端构建通过（617 模块，`index-CVZYreaF.js` / `index-B8X3HFuj.css`）；最终构建产物桌面和 390px 浏览器布局检查通过。
- 本次仅修改并发布前端 Git 内容；不重启 gateway，不修改或 reload nginx，不产生非 Git backup。
- 最终生产浏览器登录页正常、控制台为空；gateway/nginx active，首页与 `/health` 为 200、未登录 `/api/auth/me` 为 401，新哈希资源均为 200。
- 详见前端 `docs/releases/2026-07-22-审批弹窗交互修复-v1.zh-CN.md`。

---

# 2026-07-22 四水厂月度水位数据

- A/B/C/D 四个模拟水厂现各提供 `2026-06-23` 至 `2026-07-22` 共 30 条逐日水位数据，继续保留不同接口路径、字段名和 JSON 嵌套。
- D 水厂第一个操作由泵站清单替换为 `/tank-levels`；月内包含一次 2.68m、低于 2.8m 控制下限的异常样例，便于跨厂总结。
- 实验页默认日期范围从近 7 天调整为近 30 天，每厂仍保持 3 个只读接口并复用唯一 `BusinessLab` / `LabApp` 实现。
- 生产 `py_compile` 与专项测试通过（`7 passed`）；现有四个系统分别执行“查询近30天水位数据”均选中正确操作并返回 30 条。
- D 用户目录已通过受控发现刷新；`business_systems.json` 备份位于 `/usr/local/lib/agent-deploy/backups/four-plant-monthly-levels-20260722-154924`，未修改凭据池。
- 后端已重启一次，前端最终资源为 `index-CiSnAtc6.js` / `index-SUGYPifl.css`；nginx 未修改或 reload。
- 最终 gateway/nginx active，PID `3157222`、`NRestarts=0` 且重启后无 error；首页、健康接口、四厂页面和新资源均正常。生产浏览器实际查询 D 水厂月度水位返回 30 条。
- 详见前后端 `docs/releases/2026-07-22-四水厂月度水位数据-v1.zh-CN.md`。

---

# 2026-07-23 个人 Skill 分类管理

- 个人业务工作流分类提升为按工号隔离的运行期对象，使用稳定 `category_id`；旧 Skill 自动归入“业务工作流”，分类改名不重写 WorkflowRecipe。
- “我的技能”分类标签末尾使用独立“+”入口，分类弹窗支持新增、改名、删除和数量提示；非空分类及最后一个分类禁止删除。
- 保存 Skill 时可选择分类，既有个人 Skill 可在详情参数弹窗中调整所属分类。
- 技能市场继续使用后台全局分类；后台默认“全部领域”时点击“分类”会自动进入“通用能力”，不再表现为无响应。
- 新增个人分类 CRUD 与 Workflow 分类迁移接口，接口只使用当前登录用户身份。
- 生产 venv `py_compile` 和专项测试通过（`34 passed`）；前端唯一一次构建通过（617 模块），资源为 `index-Bg4RcPYN.js` / `index-DfX_CIRb.css` / `answerChartRuntime-CvBwvmlO.js`。
- 后端源码、测试、运行时插件和前端资源已部署，gateway 只重启一次，nginx 未修改或 reload；未预写真实用户分类数据，未产生非 Git backup。
- 生产浏览器确认新哈希资源生效、1280px 页面无横向溢出且控制台为空；受无登录会话和浏览器视口能力限制，未完成登录后分类弹窗的真实移动端交互验收。
- 详见前后端 `docs/releases/2026-07-23-用户级业务工作流Skill稳定生成-v2.zh-CN.md`。

---

# 2026-07-24 后台业务系统列表滚动修复

- 后台业务系统管理页建立独立列表滚动区域，系统数量超过首屏时可继续向下浏览，表头保持可见。
- 页面使用纵向 flex 和 `min-height: 0` 分配剩余高度；720px 以下恢复整页滚动，避免窄屏表单挤占列表空间。
- Vue SFC 解析、`git diff --check` 和本任务唯一一次前端构建均通过（619 模块）；生产资源为 `index-BmXUa4iS.js` / `index-6dZdis90.css` / `answerChartRuntime-CvBwvmlO.js`。
- 仅前端源码与构建产物已部署；gateway 未重启，nginx 未修改或 reload，未产生非 Git backup。
- 最终 gateway/nginx active，首页与 `/health` 为 200、未登录 `/api/auth/me` 为 401，新 JS/CSS 为 200 且 MIME 正确；生产入口已加载新哈希且浏览器控制台为空。
- 验收浏览器没有管理员登录会话，未输入管理员凭据，因而未完成登录后真实列表滚动交互验收。
- 详见前端 `docs/releases/2026-07-24-后台业务系统列表滚动修复-v1.zh-CN.md`。

---

# 2026-07-24 后台业务系统页头精简

- 删除业务系统管理页内重复的标题、连接数量和顶部刷新栏，连接表单直接上移到标签栏下方。
- 刷新按钮移动到连接表单与系统列表之间的右侧，刷新行为不变；列表独立滚动和 sticky 表头继续保留。
- 本任务唯一一次前端构建通过（619 模块），生产资源为 `index-Dz84U9zg.js` / `index-WA0gbejo.css` / `answerChartRuntime-CvBwvmlO.js`。
- 仅前端源码和构建产物已部署；gateway 未重启，nginx 未修改或 reload，未产生非 Git backup。
- 最终 gateway/nginx active，首页与 `/health` 为 200、未登录 `/api/auth/me` 为 401，新 JS/CSS 为 200 且 MIME 正确；生产入口已加载新哈希且浏览器控制台为空。
- 当前浏览器无管理员登录会话，未输入管理员凭据，未完成登录后页面的视觉交互验收。
- 详见前端 `docs/releases/2026-07-24-后台业务系统页头精简-v2.zh-CN.md`。

---

# 2026-07-24 业务系统 Playwright 自动发现

- 业务系统注册升级为异步自动发现：连接保存后由持久化任务执行 OpenAPI 探测、前端脚本分析、Playwright 页面探索、网络捕获、只读验证和高可信操作发布。
- 支持现有五种认证和经过验证的 GET/POST 查询；操作目录新增 body 参数、请求编码、页面证据、可信度和接口依赖，前台自然语言继续复用 `business_system auto_query`。
- 页面探索限制同源、页面数和动作数，自动跳过新增、编辑、删除、保存、审批、发布、上传、导入和启停；发现记录不持久化密码、Cookie、Token、API Key 或响应样例。
- 后台注册页展示任务阶段、进度、结果和失败原因，支持停止与重新发现；刷新后从服务端任务记录恢复状态。
- 新增复杂设备管理实验系统，覆盖表单登录、部门字典、POST 设备查询、分页、详情和禁止写操作；未使用 Graphify。
- 后端最终专项测试 `47 passed`，真实 Playwright 集成测试 `3 passed`；前端唯一一次构建通过（619 模块），资源为 `index-CAGCp3L-.js` / `index-nKXGEzy6.css` / `answerChartRuntime-CvBwvmlO.js`。
- 生产复用系统 Chrome，服务 venv 与测试 venv 安装 `playwright 1.61.0`；不修改 nginx、systemd 或运行配置，未产生非 Git backup。
- 详见前后端 `docs/releases/2026-07-24-业务系统Playwright自动发现-v1.zh-CN.md`。

---

# 2026-07-24 后台业务系统列表空间扩展

- 刷新按钮从表单与系统列表之间移到业务系统内容区右上角，不再单独占用一行高度。
- 删除刷新按钮左侧贯穿内容区的连接表单上边框，保留表单底部与系统列表的分隔线。
- 系统列表从状态提示下方直接开始，并取消页面底部 32px 内边距，以 flex 占满表单以下的剩余工作区；独立滚动和 sticky 表头保持不变。
- 720px 以下刷新按钮恢复普通文档流，避免遮挡单列连接表单；刷新逻辑、系统数据、发现任务和后端接口未修改。
- Vue SFC 解析、`git diff --check` 和本次线条微调唯一一次前端构建通过（619 模块）；资源为 `index-BrGV_m7r.js` / `index-D1ogBCOi.css` / `answerChartRuntime-CvBwvmlO.js`。
- 仅发布前端源码、文档和可重建构建产物；gateway 不重启，nginx 不修改或 reload，不产生非 Git backup。
- 详见前端 `docs/releases/2026-07-24-后台业务系统列表空间扩展-v1.zh-CN.md`。

---

# 2026-07-24 业务系统发现器模块化与 SPA 登录

- Playwright 发现器拆为编排、公共解析、登录、网络证据、SPA 导航和操作推断六个模块，不再把新增能力继续堆进单文件；旧测试入口保持兼容。
- 登录增加真实请求状态、响应、表单消失、应用壳和错误提示组合判定；学习无 `name` 输入框的真实请求字段、编码和嵌套 Token，pending 请求不再因前端路由跳转被误判成功。
- SPA 导航支持 `menuitem/treeitem`、Element Plus 和 Ant Design 菜单；只信任成功登录请求实际访问的精确 API Origin，不扫描或猜测额外地址，全部写操作关键词继续拒绝。
- 生产 `py_compile`、插件/任务测试 `18 passed`、真实 Chrome 集成 `4 passed`；新增场景覆盖页面/API 跨 Origin、CORS、错误 Content-Type JSON、菜单探索、查询重放和写请求零触发。
- 长沙水务页面可访问，但 hermes 到其 API `112.28.134.194:8989` 的 TCP 连接 5 秒超时；登录请求 10 秒无响应，两次重新发现均未发布或覆盖操作，最终会明确报告 `login_request_pending`。
- 系统目录和任务记录备份位于 `/usr/local/lib/agent-deploy/backups/business-discovery-spa-20260724-155123`；未修改凭据、nginx、systemd 或运行配置，未使用 Graphify。
- 首次重启后的真实验收暴露跨 Origin 和 pending 误判，完成修复后需要第二次重启；nginx 不 reload。
- 详见 `docs/releases/2026-07-24-业务系统发现器模块化与SPA登录-v1.zh-CN.md`。
# 2026-07-27 复杂业务系统自动发现完整性优化

- 自动发现新增脱敏候选台账、固定拒绝原因、权限菜单路由和模块覆盖报告，修复 Element UI 子菜单类名遗漏并在动作结束后清除请求标签。
- 动态脚本扫描支持大 chunk、source map、动态加载资源和带应用前缀 API；脚本结果只作为待验证线索。
- 响应模型区分列表、记录、指标、序列、树和选项；查询型 POST 使用动作、路径、编码、参数和响应结构联合判定，危险动作保持零触发。
- 后台业务系统列表新增发现报告展开区，展示候选/验证/拒绝统计、模块覆盖和拒绝原因摘要。
- 四轮隔离专项验收均已通过；生产编译通过，相关测试累计 `29 passed`，纠偏后的真实 Chrome 专项测试另为 `3 passed`。
- 本次任务唯一一次前端构建通过（619 个模块），资源为 `index-CSPKn43C.js`、`index-CjJcFn2Y.css` 和 `answerChartRuntime-CvBwvmlO.js`。
- 真实“净水厂生产管理系统”最终发现完成：41 个唯一页面/路由、56 个菜单动作、60 个安全动作、180 个捕获请求；25 个候选全部通过验证，操作由 7 个扩展到 25 个，写请求陷阱集成验收仍为 0。
- 前后端源码、运行时插件和前端资源均已部署；nginx 未修改或 reload，gateway 因真实验收纠偏执行了必要重启。
- 非 Git 数据恢复点为 `/usr/local/lib/agent-deploy/backups/business-discovery-v2-20260727-121643`、`/usr/local/lib/agent-deploy/backups/business-discovery-v2-retry-20260727-122452` 和 `/usr/local/lib/agent-deploy/backups/business-discovery-v2-final-20260727-123657`。
- 最终 gateway/nginx 均为 active，首页和 `/health` 为 200，未登录 `/api/auth/me` 为 401；新 JS/CSS 为 200 且 MIME 正确，gateway PID `647128`，重启后无 error 级日志，浏览器刷新入口后加载新哈希且控制台为空。
- 详见前后端 `docs/releases/2026-07-27-复杂业务系统自动发现完整性优化-v1.zh-CN.md` 与 `docs/releases/2026-07-27-业务系统发现报告-v1.zh-CN.md`。

---

# 2026-07-27 前台侧栏会话选中态加深

- 浅色工作区中，当前会话背景调整为 `#8b8886`，hover 仍使用原有浅灰，避免非选中项产生过强视觉反馈。
- 选中行图标和更多操作按钮同步使用深色前景，保持新背景下的可读性；会话切换逻辑、任务数据和其他侧栏入口不变。
- 本次仅修改前端 Git 源码和前后端发布文档，不涉及运行配置或非 Git 数据。
- 本任务唯一一次前端构建通过（619 个模块），生产资源为 `index-BVZ74SDi.js`、`index-39ah2uER.css` 和 `answerChartRuntime-CvBwvmlO.js`；哈希资源先发布，`index.html` 最后覆盖。
- gateway 未重启，nginx 未修改或 reload，未产生非 Git backup；最终服务均为 active，首页与 `/health` 为 200，未登录 `/api/auth/me` 为 401，新资源 MIME 正确。
- 生产浏览器确认新 CSS 已加载，选中背景规则计算为 `rgb(139, 136, 134)`，控制台为空；当前无登录会话，未输入凭据进行真实任务列表点击验收。
- 详见前端 `docs/releases/2026-07-27-前台侧栏会话选中态加深-v1.zh-CN.md`。

---

# 2026-07-28 前台侧栏会话选中态调整

- 按实际视觉反馈，将浅色工作区当前会话背景由 `#8b8886` 调整为 `#C0C0C0`，降低选中态的视觉重量。
- hover、深色文字和图标、会话切换逻辑及其他侧栏入口保持不变。
- 本次仅修改前端 Git 源码和前后端发布文档，不涉及运行配置或非 Git 数据。
- 本任务唯一一次前端构建通过（619 个模块），生产资源为 `index-CT3UOuXd.js`、`index-DbQD0dA1.css` 和 `answerChartRuntime-CvBwvmlO.js`；哈希资源先发布，`index.html` 最后覆盖。
- gateway 未重启，nginx 未修改或 reload，未产生非 Git backup；最终服务均为 active，首页与 `/health` 为 200，未登录 `/api/auth/me` 为 401，新资源 MIME 正确。
- 生产浏览器确认新 CSS 已加载，选中背景规则解析为 `silver`，即 `rgb(192, 192, 192)`，页面控制台为空。
- 详见前端 `docs/releases/2026-07-28-前台侧栏会话选中态调整-v2.zh-CN.md`。

---

# 2026-07-28 前台侧栏互斥选中态

- 新建任务、专家、技能和自动化的选中背景统一为 `#C0C0C0`，hover 保持原浅灰。
- 历史任务 active 增加当前页面必须为任务详情的条件；进入任一一级导航页面后，原历史任务不再继续高亮。
- 只收口视觉选中逻辑，不清空 `activeTaskId` 或会话内容，任务数据和接口不变。
- 本次仅修改前端 Git 源码和前后端发布文档，不涉及运行配置或非 Git 数据。
- 本任务唯一一次前端构建通过（619 个模块），生产资源为 `index-lnbWCdKy.js`、`index-DRpi9tdd.css` 和 `answerChartRuntime-CvBwvmlO.js`；哈希资源先发布，`index.html` 最后覆盖。
- gateway 未重启，nginx 未修改或 reload，未产生非 Git backup；最终服务均为 active，首页与 `/health` 为 200，未登录 `/api/auth/me` 为 401，新资源 MIME 正确。
- 生产浏览器确认一级导航与历史任务 active 均使用 `silver` / `#C0C0C0`，控制台为空；当前无用户登录会话，未进行真实侧栏点击验收。
- 详见前端 `docs/releases/2026-07-28-前台侧栏互斥选中态-v3.zh-CN.md`。

---

# 2026-07-28 附件直读与服务器文件审批

- 当前会话附件新增 `attachment_read`，只按清单内附件 ID 读取根目录内抽取文本并支持分页；搜索和正文均强制脱敏，不再向模型暴露服务器路径。
- API Agent 固定保留 `artifacts`、`attachments`、`file_read` 三个受控工具集；附件不再回退到代码执行，个人工作区内 `read_file` 直接读取，工作区外普通文件弹出结构化审批，敏感文件继续硬拒绝。
- 前端审批弹窗先完成 DOM 更新再 ACK；普通 `running` 轮询不再提前清空弹窗，只有显式 `pending_approval: null` 或终态才清理。
- 本地 `py_compile` 通过；生产 `py_compile` 与专项测试 `48 passed, 2 warnings`；本任务唯一一次前端构建通过（621 模块）。
- 后端源码/测试、前端源码和资源已部署，资源为 `index-Cu9odTEH.js` / `index-C-lynkBe.css` / `answerChartRuntime-CvBwvmlO.js`；gateway 只重启一次，nginx 未修改或 reload。
- 最终 gateway/nginx active，首页与 `/health` 为 200，未登录 `/api/auth/me` 为 401，新 JS/CSS/字体为 200 且 MIME 符合当前 nginx 配置，gateway 新进程无 error 级日志，生产浏览器控制台为空。
- 本轮未修改非 Git 配置或数据，未产生非 Git backup；代码和文档保持未提交，未执行 commit/push。
- 详见后端 `docs/releases/2026-07-28-文件生成与审批等待优化-v1.zh-CN.md` 与前端 `docs/releases/2026-07-28-审批断线恢复与快速确认-v1.zh-CN.md`。

---

# 2026-07-29 公共预置 Skill 详情

- 技能市场和已安装技能的全部卡片均可打开详情，未安装技能可先查看再安装；聊天输入框 Skill 选择器保持选择用途。
- 逐份阅读生产 60 个公共/预置 `SKILL.md` 后编写独立中文摘要，详情覆盖能力、适用场景、前置条件和限制；非 Workflow Skill 不显示参数或数据范围，个人业务 Workflow 保持原详情与参数表单。
- 本任务唯一一次前端构建通过（627 模块），资源为 `index-CwmTASmJ.js` / `index-CNA2Izhz.css` / `answerChartRuntime-CvBwvmlO.js`；前端源码和资源已部署，gateway 未重启，nginx 未修改或 reload。
- 最终 gateway/nginx active，首页与 `/health` 为 200，未登录 `/api/auth/me` 为 401，新 JS/CSS 为 200 且 MIME 正确；生产浏览器桌面与 390px 布局无横向溢出，控制台为空。
- 当前浏览器无生产登录态，未输入账号或触发真实 Skill 安装、卸载和使用；未产生非 Git backup，代码与文档保持未提交，未执行 commit/push。
- 详见前端 `docs/releases/2026-07-29-公共预置Skill详情-v1.zh-CN.md`。

---

# 2026-07-29 Skill 加载失败显式提示

- 技能目录和安装状态读取不再把网络、非 2xx 或非法响应伪装成空数组；真实 `data: []` 仍按正常空数据展示。
- 刷新失败保留上次成功数据并显示统一错误提示和“重试”，首次失败不显示正常空态；安装状态未知时禁用相关操作，聊天选择器同步显示失败提示。
- 安装/卸载保存失败直接恢复操作前的安装与聊天选中状态并展示原因，不再依赖二次 GET 回滚；后台共享目录读取失败也保留现有列表。
- 请求失败/空数据/非法结构契约检查和 Vue SFC/template 解析通过；本任务唯一一次前端构建通过（627 模块），资源为 `index-xqJWyRE4.js` / `index-pzXiTzri.css` / `answerChartRuntime-CvBwvmlO.js`。
- 前端源码和资源已部署，gateway 未重启，nginx 未修改或 reload；最终两服务 active，首页/health/auth 为 200/200/401，新 JS/CSS 为 200 且 MIME 正确，生产桌面与 390px 页面无横向溢出且控制台为空。
- 未修改非 Git 配置、凭据或用户数据，未产生非 Git backup；代码与文档保持未提交，未执行 commit/push。
- 详见前端 `docs/releases/2026-07-29-Skill加载失败显式提示-v1.zh-CN.md`。

---

# 2026-07-29 专家排行榜真实数据

- 右侧专家排行榜删除静态十人名单，改为真实热门接口前十名，并与当前启用专家目录取交集，已删除、不存在或后台停用专家不再展示。
- 左侧切换“最新”不改变右侧热门榜；召唤记录成功后后台刷新热门排序，接口失败保留上一榜并重新过滤，首次失败按当前启用目录兜底。
- 排行说明删除不存在的“好评率”依据，调整为仅按使用频率；生产热门接口当前覆盖 14 名专家。
- Vue SFC/template、文案语法和差异检查通过；本任务唯一一次前端构建通过（627 模块），资源为 `index-DLU7vu1A.js` / `index-pzXiTzri.css` / `answerChartRuntime-CvBwvmlO.js`。
- 前端源码和资源已部署，gateway 未重启，nginx 未修改或 reload；最终两服务 active，首页/health/auth 为 200/200/401，新 JS/CSS 为 200 且 MIME 正确，生产 1280px 页面无横向溢出且控制台为空。
- 当前浏览器无生产登录态，未输入账号直接点击登录后排行榜；临时移动视口覆盖未生效，本次未修改 CSS。未产生非 Git backup，未执行 commit/push。
- 详见前端 `docs/releases/2026-07-29-专家排行榜真实数据-v1.zh-CN.md`。

---
