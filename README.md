# FlowStudio · 多 Agent 软件工程工作台

从一段产品需求开始，在同一个项目里完成**需求讨论、任务规划和开发执行**。你可以沿着需求 ID 找到对应的任务、运行记录和验收结果，也可以在签收规格、冻结计划和构建软件前检查并调整方案。

[快速开始](#快速开始) · [第一个项目](#第一个项目) · [离线验证](#离线验证) · [模型与执行配置](#模型与执行配置) · [开发文档](#开发文档)

![FlowStudio 项目首页](docs/integration/r3-screenshots/02-home.png)

| 阶段 | 你可以做什么 | 下一步需要什么 |
| --- | --- | --- |
| 需求讨论 | 查看工作草稿、区分暂定假设与待确认问题、追溯讨论来源、按模块修订 | 完成独立评审和用户签收，通过工程交接检查 |
| 任务规划 | 在任务列表和画布上审核依赖、验收条件和需求覆盖，处理阻断项 | 冻结与当前签收规格对应的计划 |
| 开发执行 | 跟踪任务和工具调用，处理审批、验证与修复，下载并验收交付包 | 执行需要最新有效的 `REAL` 冻结计划。生成 Web 包还需配置构建目标和用例 |

## 快速开始

准备 **Python 3.11+** 和 **Node.js 22.12+**。以下命令适用于 Windows PowerShell，在仓库根目录执行。首次体验模拟讨论无需 API 密钥。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
$env:DISCUSSION_AGENT_MODE = 'simulation'
$env:DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT = '0'
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

打开 [本地工作台](http://127.0.0.1:8000/)。FastAPI 同时提供前端页面和 API，内部交接在同一进程完成。默认使用本地模拟 Agent 进行讨论。API 文档可在同一服务的 [Swagger UI](http://127.0.0.1:8000/docs) 查看。

## 第一个项目

在首页点击「新建项目」，输入项目名称和下面的示例需求。

> 名称：离线待办。用户：办公人员。目标：保存待办并显示更新后列表。目标平台：Web；交付形式：可部署 Web 应用；运行环境：离线。验收条件：点击新增并保存「买牛奶」后，列表显示这条待办。

1. **讨论并签收。** 点击「查看完整结构」，核对右侧工作草稿的产品定位、暂定假设和待确认问题。点击「开始完善」，等待专业讨论和独立评审完成。检查候选规格和验收条件，再签收。
2. **交接并规划。** 从签收成果卡点击「进入规划」。如有阻断项，先在规格面板的「开发就绪与工程交接」中处理。选择已交接的规格版本，补充规划要求并发起规划。
3. **审核并冻结。** 点击「打开候选并审核」，在任务列表或画布中检查任务依赖、需求覆盖和验收条件。处理阻断项、确认假设后冻结计划。新规格签收后，旧计划会标为过期。
4. **执行并验收。** 在「工程规划交付包」中选择「打开开发执行」。在「观测」中查看同一次运行的事件和证据。配置 Python Web 交付后，审核源码与测试证据，批准构建，再到「软件交付」下载和验收。

> **为什么无法开始执行？** 界面中的「固定样例」只适用于匹配的规格，生成的 `TEST` 计划仅供预览。要从界面继续执行，请[配置真实模型](#模型与执行配置)并冻结最新的 `REAL` 计划。只想在本机检查三部分的衔接，可以直接运行下面的离线测试。

## 真实模型示例与交接验证

安装快速开始中的依赖，在仓库根目录的 `.env` 配置 `DEEPSEEK_API_KEY`。在 PowerShell 中任选一条执行。[原始需求](scripts/s1_examples.json)中，掷骰子仅提供一句话，其余样例包含具体的验收条件。S1 对照使用温度换算、离线便签与会议室预约，每次从空库开始。

```powershell
.\.venv\Scripts\python.exe scripts/run_s1_examples.py --run dice
.\.venv\Scripts\python.exe scripts/run_s1_examples.py --run temp
.\.venv\Scripts\python.exe scripts/run_s1_examples.py --run counter
.\.venv\Scripts\python.exe scripts/run_s1_examples.py --run note
.\.venv\Scripts\python.exe scripts/run_s1_examples.py --run booking
```

新建的真实讨论默认使用精简成稿契约。如需单独回退该契约，在启动进程前设置 `$env:DISCUSSION_S1_CONTRACT = '0'`。已有会话沿用原契约，其他校验和澄清规则保持不变。

每次运行会新建独立数据库并产生真实模型费用。脚本自动完善工作稿，执行独立评审、语义抽查和工程检查。语义抽查会额外调用模型，未完成时停止自动签收。评审与工程检查通过且抽查完成后，脚本自动签收示例并提交交接。随后重新打开数据库，核对第二部分读取的正文、版本和 SHA-256，成功后写入同目录的 `planning-input.json`。不会发起任务规划或开发执行。

真实模型可能请求澄清或修订。遇到阻断、缺少余额或预算耗尽时，脚本保留现场并退出。使用脚本开头打印的数据库路径打开该次运行，进入讨论继续处理或查看已交接版本。先完成前端构建。

```powershell
$env:DISCUSSION_DB = Read-Host '粘贴本次独立数据库的绝对路径'
$env:DISCUSSION_AGENT_MODE = 'real'
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --env-file .env --host 127.0.0.1 --port 8015
```

打开 [示例工作台](http://127.0.0.1:8015)。在另一个终端可只读核对最新版本，无需调用模型。

```powershell
$project = Read-Host '粘贴项目 UUID'
.\.venv\Scripts\python.exe scripts/run_s1_examples.py --port 8015 --verify $project
```

## 离线验证

需要在验证 Agent 执行时跳过讨论，可在项目的「规划」页打开「发起规划」，点击「导入测试样例（跳过讨论）」。该操作会写入签收规格、设计包和工程交接回执，样例名为「离线待办清单」。选择真实模型后可发起规划；无在线密钥时，可在启动服务前设置 `$env:FLOWSTUDIO_PLANNING_OFFLINE_FIXTURE = 'e2e-handoff'`，以固定样例生成可冻结的 REAL 计划。选择固定模式时也可直接使用 `e2e-handoff` 编排样例。

希望完全离线并一次验证规划与执行时，使用样例启动脚本：

```powershell
.\scripts\start-sample.ps1
```

该脚本启用 `e2e-handoff` 规划样例和本地测试执行器，不会调用在线模型。打开 [本地工作台](http://127.0.0.1:8000/) 后，可直接在样例项目中发起规划、冻结并执行。

在完成快速开始的依赖安装后，运行仓库自带的交付回归。测试使用独立数据库和脚本模型，无需启动服务或提供在线密钥。

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest -q tests/test_native_delivery.py::test_web_project_repairs_failed_test_then_builds_and_accepts
```

预期输出包含 `1 passed`。此测试预设评审通过和验收条件，使用测试提供方模拟正式规划，检查同项目的规格交接、计划冻结、执行修复、构建审批、下载校验和交付签收。详见[交付测试](tests/test_native_delivery.py)和[测试项目配置](tests/test_execution_control.py)。

### 跳过讨论验证规划与执行

需要直接验证规划与执行衔接时，可在项目的「规划」页打开「发起规划」，点击「导入测试样例（跳过讨论）」。该操作会写入签收规格、设计包和工程交接回执，样例名为「离线待办清单」。无在线密钥时，可在启动服务前设置 `$env:FLOWSTUDIO_PLANNING_OFFLINE_FIXTURE = 'e2e-handoff'`，以固定样例生成可冻结的 `REAL` 计划。

希望完全离线并一次验证规划与执行时，使用样例启动脚本。该脚本启用 `e2e-handoff` 规划样例和本地测试执行器，不会调用在线模型：

```powershell
.\scripts\start-sample.ps1
```

打开 [本地工作台](http://127.0.0.1:8000/) 后，可直接在样例项目中发起规划、冻结并执行。

### 已验证的范围

2026-12-12 在版本 `f5b302a` 上另用上述待办需求做了同项目 API 验证。讨论采用内置模拟模式，规划和执行采用离线测试模型。

| 检查点 | 实测结果 |
| --- | --- |
| 签收与交接 | 候选规格 v2 通过独立评审，工程交接无阻断。规划读取的规格与签收导出一致 |
| 规划与执行 | 需求 `FR-01` 关联任务 `T1`，冻结计划的规格摘要匹配。构建获批后运行状态为 `SUCCEEDED` |
| 软件交付 | 交付状态为 `ACCEPTED`。下载包通过 SHA-256 和 ZIP 完整性检查，独立启动后可新增和查询待办，重启后记录仍在 |

该样例只覆盖新增与列表查询。全程浏览器操作、复杂多模块交付和真实 DeepSeek 全流程仍待验证。[R5 历史验收报告](docs/reports/R5-end-to-end-acceptance.md)另列了三个正式案例及当时的限制。

## 模型与执行配置

### 使用真实模型

请在新开的 PowerShell 窗口中配置，避免快速开始设置的模拟模式覆盖 `.env`。已有 `.env` 时直接编辑，保留原有配置。

首次配置时，将 `.env.example` 复制为本机的 `.env`，填入 `DEEPSEEK_API_KEY`。讨论通过 `DISCUSSION_AGENT_MODE=real` 启用 DeepSeek，模型由 `DISCUSSION_MODEL` 指定。可在 `DISCUSSION_AGENT_MODE=simulation` 下保留模拟讨论，同时在规划页选择「真实模型」。规划与讨论共用密钥，规划可通过 `FLOWSTUDIO_PM_MODEL` 单独指定模型。

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
# 编辑 .env 后再启动。修改配置后重启服务。
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --env-file .env --host 127.0.0.1 --port 8000
```

真实模式会将任务所需的项目输入、规格或讨论上下文发送给 DeepSeek。`.env` 仅保存在本机。[讨论角色与模型配置](backend/roles/README.md) · [R5 验收记录](docs/reports/R5-end-to-end-acceptance.md)

### 本机执行验证

在启动服务的 PowerShell 中设置 `$env:FLOWSTUDIO_ENABLE_EXECUTION_FIXTURE = '1'`，再按上面的命令启动。选取当前签收规格的最新 REAL 冻结计划，在「执行」页点击「开始验证运行」。这条链路由本地测试模型驱动，验证真实文件读写、证据和活动流。验证运行本身不调用在线模型。

停服务后备份 SQLite 时，同时保存数据库相邻的 `<数据库文件名>.execution/` 目录，以便还原验证产物。 [执行接口与验收记录](docs/integration/S4_1_REPORT.md)

### DeepSeek 工程执行

在本机 `.env` 中设置 `FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK=1`，填入 `DEEPSEEK_API_KEY`，按上面的 `--env-file .env` 命令启动。「执行」页选择 DeepSeek 模式、最新 REAL 冻结计划及 Python 或 JSON 静态检查，确认发送当前任务所需的冻结内容后启动。结果保留在本地 Run 专用目录。常规 Python 产物进行静态校验。登记交付配置会单独运行冻结功能用例。 [S4.2 验收与限制](docs/integration/S4_2_REPORT.md)

启用 DeepSeek 运行后可选择「允许按需委派」。主 Agent 仅在有独立子任务时选择委派，运行详情显示父子关系、预留和用量。 [S4.3 委派行为与验收](docs/integration/S4_3_REPORT.md)

在「执行」页可上传显式工作流 JSON，绑定到已冻结计划。工作台按定义呈现门禁、分支和阶段，并提供运行暂停、指导、审批和重试。 [工作流定义](docs/integration/S4_4_REPORT.md) · [运行控制](docs/integration/S4_5_REPORT.md)

普通工程执行从任务规划的冻结交付包进入「开发执行」，可直接使用冻结编排。采用 `python-web/v1` 交付类型时，在同一环境设置 `FLOWSTUDIO_ENABLE_PYTHON_DELIVERY=1`，使用已有的显式交付配置绑定签收的 Web 目标和冻结验收用例。正式构建需审批本次源码和测试证据，产物在「软件交付」中下载或验收。交付页会检查已登记文件的完整性，并在文件缺失或损坏时提示重新核对。 [Python Web 交付](docs/integration/S4_7_REPORT.md) · [R5 验收记录](docs/reports/R5-end-to-end-acceptance.md)

将已下载的 Web 包解压到独立目录，按包内 README 使用 CPython 3.11 或以上运行 `python app.pyz --check verification-cases.json` 和 `python app.pyz --serve --port 8765`。启动后打开 `http://127.0.0.1:8765/`。程序将运行状态保存到启动目录的 `state.json`。

## 项目设计包

候选稿的「设计包」视图提供按需读取的模块索引、业务流程、设计决策、风险与评审。打开模块可查看需求、验收和来源，也可基于当前稿发起专题讨论或提交局部变更提案。工作草稿的模块视图同样支持这些操作。

用户签收时，服务端在同一事务内冻结 Project Design Package，保留版本、结构化模块、需求范围、评审和来源。新签收版本支持下载包含 JSON、Markdown、模块文件与完整性清单的 ZIP。原有导出继续提供 `DesignSpecContent 1.0`，适用于现有导入与历史签收版本。工程检查通过后，可生成扩展工程交接包。

集成应用按项目登记 `SpecRevision`。规划侧可读取完整 v1.0 正文，也可使用 `planning-input?summary=true` 获取全局摘要和模块索引，再按模块读取细节。[规格 Schema](tech/artifacts/schema/design-spec.schema.json) · [设计包与接口](architecture/PROJECT_DESIGN_PACKAGE.md) · [实施与验收报告](docs/reports/collaborative-design-workspace-upgrade.md)

规格继续使用 `DesignSpecContent` v1.0。需要跨工具交换时，可在规格面板下载「导出签收 JSON」。同项目规划直接读取已交接的规格版本。 [规格导出](spec_handoff/README.md) · [规划与执行准备契约](docs/integration/CONTRACTS.md)

## 数据与升级

项目、讨论、签收规格和计划保存在同一个 SQLite 数据库，默认路径为 `backend/.data/discussions.sqlite3`，可通过 `DISCUSSION_DB` 指定。计划业务版本冻结后不可变。画布坐标、注释和视口独立保存。升级旧库前可在本机备份，目标文件应为尚未存在的路径。

```powershell
.\.venv\Scripts\python.exe -m backend.platform.backup backend/.data/discussions.sqlite3 flowstudio-before-upgrade.sqlite3
```

启动时应用迁移。回退旧版本时应配合升级前的数据库备份。 [迁移与回退](docs/integration/S3_REPORT.md#windows-启动与数据库升级)

## 测试

在仓库根目录运行以下命令。无密钥时可运行离线回归。

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest -q -rs tests backend/tests spec_handoff/tests
npm.cmd --prefix frontend run build
Push-Location frontend
node --experimental-strip-types --test tests/*.test.mjs
Pop-Location
```

[R5 闭环验收](docs/reports/R5-end-to-end-acceptance.md) · [S3 历史测试与截图](docs/integration/S3_REPORT.md)

## 观测工作台（作业三 E/F）

观测分两层。项目内的观测工作区在「观测」入口，读取当前项目的真实事件与 Run 读模型；独立的 E/F 服务放在 `observatory/`，用于运行账本、实时推送与复盘。

```powershell
.\scripts\run-observatory.ps1
```

默认地址 <http://127.0.0.1:8010>，数据目录 `observatory\.data`。设置 `WORKFLOW_OBSERVATORY_URL=http://127.0.0.1:8010/` 并重启 FlowStudio 后，执行活动关联会给出带 `workflow_run_id` 的「查看全局运行」链接。

桌面待办与 EXE 构建属于历史 D 交付记录。当前可复现的原生软件交付入口见上文的 Python Web 交付。 [历史执行与交付设计](observatory/docs/main-control/04-execution-and-delivery.md)

观测工作区经 `GET /api/v1/projects/{project_id}/runs`、`.../runs/{run_id}`、`.../events`、`.../report` 读取运行快照、增量事件与复盘，读取前强制校验 `run_refs` 归属；观测服务掉线时列表降级为「已登记但无观测数据」，不整页失败。登记入口是 `POST /api/v1/projects/{project_id}/runs`（需 `Idempotency-Key`）。

原生工程 Run 由 FlowStudio 创建和观测，无需启动历史 E/F 服务。历史 Run 的查询继续使用只读连接。 [原生观测](docs/integration/S4_6_REPORT.md) · [历史接入](docs/integration/WF_OBSERVE.md)

## 开发文档

FlowStudio 基于 muti-agent-discussion 的工作台，复用 SE-lib 的 PM Agent 和确定性编排。编排器校验依赖、循环和需求覆盖，并计算拓扑顺序与并行批次。

- [R0–R5 工程阶段报告](docs/reports) · [R5 历史验收](docs/reports/R5-end-to-end-acceptance.md)
- [观测功能专项开发交接](docs/integration/OBSERVABILITY_IMPLEMENTATION_SPEC.md) · [观测工作区设计与截图](docs/integration/OBSERVABILITY_UI_DESIGN.md) · [观测开发环境与截图复现](frontend/src/observation/README.md)
- [S3-R3 左侧导航与专业工作区](docs/integration/S3_UI_ARCHITECTURE_REFINEMENT.md)
- [S3-R2 项目工作区与截图](docs/integration/PROJECT_WORKSPACE_REDESIGN.md)
- [融合架构](docs/integration/ARCHITECTURE.md) · [源文件迁移矩阵](docs/integration/MIGRATION_MATRIX.md) · [历史路线图](docs/integration/ROADMAP.md)
- [讨论编排](discussion_orchestration/README.md) · [初稿恢复](backend/initial_drafts/README.md) · [讨论 API](backend/discussions/README.md) · [前端开发](frontend/README.md)
- [S4 实施状态](docs/integration/S4_IMPLEMENTATION_STATUS.md) · [S4.1 原生工程执行验证](docs/integration/S4_1_REPORT.md) · [S4.2 真实模型验收](docs/integration/S4_2_REPORT.md)
- [S4 执行准备契约](docs/integration/EXECUTION_PREPARATION.md) · [JSON Schema](tech/artifacts/schema/execution-preparation.schema.json) · [固定样例](tech/artifacts/examples/execution-preparation.test.json)
- [作业三 E/F 观测工作台接入](docs/integration/WF_OBSERVE.md)
- [签收、计划、执行回执与观测接口的公共契约](observatory/docs/main-control/03-contracts.md)
