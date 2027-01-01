# FlowStudio 使用指南

[返回项目首页](../README.md) · [离线样例](#离线样例) · [真实模型配置](#真实模型配置) · [软件交付](#软件交付) · [常见问题](#常见问题)

先按[快速开始](../README.md#快速开始)安装依赖并构建前端。以下命令从仓库根目录执行。切换模式前先停止旧服务，在新 PowerShell 窗口中启动，避免环境变量覆盖 `.env`。

## 离线样例

需要体验计划冻结和执行时，使用仓库的[启动脚本](../scripts/start-sample.ps1)。脚本会读取 `.env`，首次使用可从模板创建。模板默认配置真实讨论，所以下面的命令显式切换为模拟讨论。

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
$env:DISCUSSION_AGENT_MODE = 'simulation'
.\scripts\start-sample.ps1
```

1. 打开 [工作台](http://127.0.0.1:8000/)，新建一个空项目。在「规划」中打开「发起规划」，点击「导入测试样例（跳过讨论）」。
2. 选择导入的「离线待办清单」和「真实模型」。脚本将 `FLOWSTUDIO_PLANNING_OFFLINE_FIXTURE` 设为 `e2e-handoff`，这个选项会读取[本地响应](../backend/planning/provider.py)。
3. 发起规划，点击「打开候选并审核」。检查任务依赖和需求覆盖，处理阻断项并冻结计划。
4. 在「工程规划交付包」中选择「打开开发执行」，使用「开始验证运行」。脚本通过 `FLOWSTUDIO_ENABLE_EXECUTION_FIXTURE=1` 启用本地执行器。进入「观测」查看本次运行的事件。

这个流程会写入样例规格、设计包和工程交接回执。体验自己的需求时请使用独立项目，并取消离线规划覆盖。

## 真实模型配置

首次配置时创建本机文件，已有配置会保留。

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

按需编辑下列变量，保留模板中的模型名称或改为服务支持的值。请勿提交 `.env`。在线运行会将相关需求、规格或任务上下文发送给模型服务，并可能产生费用。

| 变量 | 用途 |
| --- | --- |
| `DEEPSEEK_API_KEY` | 填入本机使用的模型密钥 |
| `DISCUSSION_AGENT_MODE=real` | 使用真实模型讨论，改为 `simulation` 可单独模拟讨论 |
| `DISCUSSION_MODEL` / `FLOWSTUDIO_PM_MODEL` | 分别指定讨论和规划模型 |
| `FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK=1` | 允许在执行工作区选用 DeepSeek |
| `FLOWSTUDIO_ENABLE_PYTHON_DELIVERY=1` | 启用 Python Web 软件交付，仍需登记交付目标和用例 |

确保 `.env` 中没有设置 `FLOWSTUDIO_PLANNING_OFFLINE_FIXTURE`，然后启动服务。

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --env-file .env --host 127.0.0.1 --port 8000
```

签收后点击「进入规划」，选择对应规格和「真实模型」。冻结计划后选择 DeepSeek 执行，核对将要发送的任务内容。勾选「允许按需委派」后，主 Agent 可按需要分派独立子任务。运行详情提供父子关系和用量信息。

### 单独验证讨论与交接

[样例脚本](../scripts/run_s1_examples.py)支持 `dice`、`temp`、`counter`、`note` 和 `booking`。可先查看[初始需求](../scripts/s1_examples.json)，再选择一个运行。

```powershell
.\.venv\Scripts\python.exe scripts/run_s1_examples.py --run dice
```

每次使用独立数据库和真实模型。评审、抽查与工程检查符合条件时，脚本会自动签收样例并核对规划端读取的正文、版本和摘要，成功后写出 `planning-input.json`。脚本到交接为止。若遇到待澄清问题，可用打印出的数据库路径恢复现场。

```powershell
$env:DISCUSSION_DB = Read-Host '输入独立数据库的绝对路径'
$env:DISCUSSION_AGENT_MODE = 'real'
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --env-file .env --host 127.0.0.1 --port 8015
```

在 [独立工作台](http://127.0.0.1:8015/) 处理问题。在另一个终端使用 `.\.venv\Scripts\python.exe scripts/run_s1_examples.py --port 8015 --verify <项目UUID>` 只读核对交接结果。

## 软件交付

使用 `python-web/v1` 时，将签收的 Web 目标、冻结的验收用例与交付配置关联。通过验证后审核本次源码和测试证据，批准构建，再到「软件交付」下载 ZIP 并核对完整性。

分阶段规划在蓝图之后先冻结统一工程契约：每个工作包的导出符号（`exports`）必须全球唯一，并通过 `export_contracts` 声明参数名/顺序、返回字段和错误码；同一符号只能由一个工作包导出，其他工作包只能复用。任务上下文会带上所属工作包 ID 与冻结契约，执行节点提交时静态拦截重复建表、重复导出其他模块符号或导出函数参数名偏离契约；组装完成后宿主自动生成跨模块接口契约测试，验证导出符号归属、唯一性和函数签名，并把结果纳入组装归档与冷启动复验。增量重规划也会携带冻结工程契约，避免更新范围外任务时破坏既有模块接口。

交付检查、候选修复与构建阶段同样执行冻结契约生成的跨模块接口测试，契约不通过会直接阻止交付包生成。失败后的返工会尽量根据编译输出、测试回溯与契约失败包信息只重跑受影响节点及下游；无法可靠定位时自动回退全量返工。前端页面在结构校验之外还会检查内联 CSS 花括号与 JavaScript 语法（宿主机有 Node.js 时调用 `node --check`），并拒绝 `eval`/`new Function`/`document.write` 等不安全内联脚本。工作包规模上限提升到 16 个、每包 24 个任务，可通过环境变量 `FLOWSTUDIO_PLANNING_PARALLELISM` 在 1..4 间调整分阶段并行生成度。

如果签收需求包含界面、页面或 Web 前端要求，规划阶段会识别通用界面能力（主题视觉、首页/主视觉、轮播、搜索筛选、可视化选择网格、多步流程、票据/记录、管理后台、数据看板、移动端适配），要求安排独立的 `frontend.html` 任务，通过 `inputs` 绑定业务逻辑产物，并在验收条件中逐条覆盖这些能力；业务逻辑任务同时要写明 `POST /api/action` 的 action、请求字段与返回结构。前端任务除入口 `frontend.html` 外，还可交付可选的 `frontend/**/*.css`、`frontend/**/*.js`、`frontend/**/*.svg` 伴随源文件，在入口页用本地相对路径引用；宿主与交付构建器会把伴随文件内联打包为单个自包含 HTML（脚本需为经典脚本，不能用 `type=module`、`defer`、`async`）。宿主还提供可直接引用的虚拟资产：`frontend/design-tokens.css`（按项目主题渲染的令牌，内置 10 套通过 WCAG AA 对比度校验的主题预设：浅色 `slate/terracotta/forest/ocean/plum/paper/blossom` 与深色 `cinema/midnight/noir`；主题按 `ui_design.theme`、签收/契约主题词（影院→cinema、森林→forest、暖色餐饮→terracotta 等）或项目种子确定性分散，页面可用 `<html data-fs-theme="cinema" data-fs-accent="#rrggbb">` 或 `<meta name="fs-theme">`/`<meta name="fs-accent">` 做项目级覆盖，强调色前景 `--fs-accent-ink` 自动按对比度重算，未知主题与对比度不足的强调色会被打包门禁拦截）、`frontend/design-components.css`（可访问组件模板样式：卡片/表单/表格/空状态/KPI/图表/轮播/座位网格/对话框/轻提示）、`frontend/design-components.js`（`window.FS` 安全助手与可枚举模板：`FS.table`、`FS.chart`（bar/line/donut，内置图例与数据表替代）、`FS.kpi`、`FS.empty`、`FS.carousel`、`FS.bindDialogs/openDialog/closeDialog`、`FS.rovingGrid`、`FS.toast`、`FS.setBusy`，全部只使用 `createElement/textContent`）以及 `frontend/api-client.js`（按冻结工程契约生成 `window.FS_API.call(action, payload)`，统一发起 `POST /api/action` 并校验必填字段）。伴随文件会被静态校验路径、大小、CSS/JS/SVG 语法与外部引用，多文件合计打包后不超过 192KB。

执行成功不再由静态检查单独决定，而是按五个层次验收，并逐层落库到运行快照的 `acceptance` 字段：L1 文件存在与语法正确；L2 模块可真实导入且运行期导出符号/参数与冻结契约匹配；L3 单元测试通过（有软件交付面却缺少测试时该层失败）；L4 系统启动与 API 集成测试通过（宿主机识别 Python HTTP 服务入口并真实启动，通过 HTTP 探测首页、`/health` 与契约声明的 API 端点；`python-web/v1` 交付检查还会以真实 HTTP 模式重跑全部冻结用例）；L5 浏览器真实用户流程通过。浏览器在宿主机不可用时 L5 记为 `SKIPPED` 并写明原因，不伪装通过；L1–L4 任一失败则本次执行以 `ACCEPTANCE_FAILED` 结束，不再标记为成功。

验证失败后进入自动修复闭环：宿主把失败检查归并为结构化修复任务（记录失败层级、失败代码、责任节点与所属模块，存入 `repair_tasks` 并发布 `repair.diagnosed` / `repair.task.created` / `repair.started` 事件），只撤回并重写受影响节点及其下游，重新组装、重新启动服务并执行真实测试；每一轮返工后的验证都是覆盖 L1–L5 的全量回归（`regression.started` / `regression.completed`），连续同签名失败会熔断，轮次用尽后修复任务与验收报告保留供定位。交付页同时展示五层验收结果与自动修复任务。

执行与交付验收会在宿主机存在 Node.js 与 Chrome/Edge 时自动运行无头浏览器验收：检查控制台/页面错误、外部网络请求、375/768/1440 视口横向溢出、触控尺寸、文本对比度、可访问性结构与键盘焦点，并针对轮播/搜索筛选/选择网格/图表等能力执行交互探针；浏览器不可用时明确跳过而不伪装通过。前端 E2E 任务可交付 `tests/frontend_e2e.e2e.json` 这类纯数据场景（schema `frontend-e2e/v1`，步骤仅允许 `click/fill/select/press/reload/wait/expect_*`，可按 action 配置 mock 响应），组装与交付检查阶段会在真实浏览器中逐条运行。

执行阶段会按识别出的能力注入对应设计手册（如深色主题、可访问轮播、座位图/选择网格、管理表格、内联 SVG 图表、移动端断点），并允许富页面以 `write_candidate` 首块 + `append_candidate` 追加的方式分块写入，单页上限为 64KB（普通产物仍为 16KB），避免模型单次输出长度和工具调用次数限制截断页面。页面必须使用内联样式与脚本、`<form id="app">`、视口声明、可访问标签，通过 `POST /api/action` 调用真实业务字段；[静态验收](../backend/execution/frontend_source.py) 会拦住 Markdown 包裹、缺失标题、外部资源、缺少上述能力实现信号或使用原始 JSON 控制台的页面。需求明确不使用自定义页面时才回退到通用操作工作台。结构检查不能代替浏览器中的交互验收。

解压到独立目录，使用 CPython 3.11+ 在该目录执行以下命令。

```powershell
python app.pyz --check verification-cases.json
python app.pyz --serve --port 8765
```

打开 [交付应用](http://127.0.0.1:8765/)，核对页面交互与验收条件。运行状态写入启动目录的 `state.json`。工作台和交付应用使用各自的端口和数据文件。

## 常见问题

| 现象 | 排查方法 |
| --- | --- |
| 签收后无法进入规划 | 打开「开发就绪与工程交接」，确认阻断项已处理，且所选版本已交接。 |
| 计划已生成，执行入口仍不可用 | 核对模式、冻结状态和规格版本。常规 `TEST` 计划只用于预览。 |
| 在线规划总是返回待办样例 | 检查终端和 `.env` 的离线覆盖变量，停止样例服务后用普通启动命令重启。 |
| 构建成功后只看到 JSON 表单 | 检查交付源码是否包含 `frontend.html`，确认审批的构建使用了该版本。 |
| 首页打不开或页面未更新 | 在仓库根目录重新运行 `npm.cmd --prefix frontend run build`，重启服务后访问工作台端口。 |

## 数据备份

默认数据库为 `backend/.data/discussions.sqlite3`，可用 `DISCUSSION_DB` 指定其他文件。升级前停止服务，备份数据库以及相邻的 `<数据库文件名>.execution/` 目录。以下示例使用默认路径，备份目标应为新文件。

```powershell
.\.venv\Scripts\python.exe -m backend.platform.backup backend/.data/discussions.sqlite3 flowstudio-before-upgrade.sqlite3
```

上面的命令仅备份数据库。运行目录需单独复制，恢复时与数据库配套放回。启动会应用数据库迁移，回退版本时使用升级前的备份。

## 开发验证

以下命令依次运行后端测试、前端类型检查和构建、前端测试。

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest -q -rs tests backend/tests spec_handoff/tests
npm.cmd --prefix frontend run build
Push-Location frontend
node --experimental-strip-types --test tests/*.test.mjs
Pop-Location
```

仅检查交付流程时，可使用[离线交付回归](../tests/test_native_delivery.py)。该用例使用脚本模型，覆盖验证失败后的修复、构建审批和交付签收。

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_native_delivery.py::test_web_project_repairs_failed_test_then_builds_and_accepts
```
