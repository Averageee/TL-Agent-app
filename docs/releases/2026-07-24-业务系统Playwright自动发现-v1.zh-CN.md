# 业务系统 Playwright 自动发现 v1

## 背景

原业务系统注册会同步探测 OpenAPI 或通过 Hermes 浏览器工具执行一次浅层页面操作，只发布 GET 接口。真实后台系统中的动态菜单、POST 查询、分页、字典依赖和详情接口无法形成稳定的业务操作，注册请求也会长时间阻塞。

## 后端变更

- 业务系统注册改为“保存连接并启动异步发现任务”，提供任务列表、详情、停止和重新发现接口；任务状态持久化到 `{HERMES_HOME}/business_discovery_jobs.json`，服务重启会把未完成任务明确标记为中断。
- 插件直接使用 Python Playwright 和系统 Chrome 建立隔离 Browser Context，支持现有 `none / basic / bearer / api_key / form` 认证，不增加短信、验证码或其他登录方式。
- 自动发现按 OpenAPI 探测、同源前端脚本路径分析、Playwright 页面探索和网络捕获组合执行；页面探索限制域名、页面数、动作数和响应大小。
- 自动填写日期、分页、字典下拉框等查询控件；只点击查询、搜索、列表、详情和下一页等安全动作，跳过新增、编辑、删除、保存、审批、发布、上传、导入、启停和退出。
- 操作模型原生支持经过验证的 GET 和 POST 查询，记录 body/query/path 参数、请求编码、响应数据路径、字段、页面证据、可信度和前置接口依赖。
- 候选接口逐个通过 httpx 使用小范围参数执行只读验证；只有验证通过的操作才原子发布到共享目录，失败候选不会覆盖现有可用操作。
- 增加复杂设备管理实验系统：表单登录、部门字典、POST 设备查询、分页、设备详情和禁止写操作，用于确定性验收自动发现覆盖率。
- Playwright 依赖由插件 `requirements.txt` 声明为 `playwright>=1.50,<2`；生产复用现有 `/usr/local/bin/google-chrome`，不下载第二套浏览器。

## API

- `POST /api/business-systems`：保存共享连接并返回发现任务，HTTP 202。
- `POST /api/business-systems/{system_id}/discover`：启动重新发现，HTTP 202。
- `GET /api/business-discovery-jobs`：列出发现任务，可按 `system_id` 过滤。
- `GET /api/business-discovery-jobs/{job_id}`：读取任务进度、指标和脱敏结果。
- `POST /api/business-discovery-jobs/{job_id}/cancel`：停止排队或运行中的任务。

## 安全边界

- 发现任务、日志和系统目录不保存密码、Cookie、Token 或 API Key；响应样例只用于内存推断，持久化内容仅保留字段结构和脱敏证据。
- 浏览器只访问注册系统同源地址，跨域登录和接口不会自动接入。
- 未知 POST 不发布；PUT、PATCH、DELETE 以及含写入语义的页面动作不会进入操作目录。
- 未引入或使用 Graphify。

## 验证与部署

- 生产 venv `py_compile` 通过。
- 后端专项测试最终共 `47 passed`：业务实验场 8、API 与权限契约 21、业务系统插件 16、发现任务 2。
- 真实系统 Chrome 的 Playwright 集成测试 `3 passed`，覆盖 SPA 表单登录、传统表单 Cookie、GET/POST 查询、分页、依赖识别、异步任务发布、自然语言选择和删除请求零触发。
- 生产服务 venv 与仓库测试 venv 均安装 `playwright 1.61.0`，复用系统 Chrome。
- 本次不修改 nginx、systemd、`.env`、`config.yaml` 或凭据内容；运行时插件可由 Git 跟踪的 deploy 源重建，未产生非 Git backup。
- 代码和文档保持未提交，未执行 commit/push。
