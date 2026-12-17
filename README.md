# FlowStudio · 多 Agent 软件工程工作台

FlowStudio 将需求讨论、设计规格签收和工作流规划放在同一个项目中。它以 muti-agent-discussion 的工作台为基础，复用 SE-lib 的 PM Agent 和确定性编排。当前版本可从需求讨论和计划冻结推进到工程执行、实时观测与软件交付。

![WorkFlow 项目首页](docs/integration/r3-screenshots/02-home.png)

## 当前能力

| 工作区 | 当前功能 |
| --- | --- |
| 讨论 | 生成初稿，组织专业角色讨论、质疑与回应，支持定向修订、独立评审和用户签收。规格保留需求 ID、验收条件和来源 |
| 规划 | 根据已交接的签收规格生成候选任务。规划活动、任务列表和工作流画布共享同一份计划。可审核、增删任务、调整依赖、保存布局、导出 PNG 和冻结版本 |
| 观测 | 从项目左栏进入，查看运行总览、任务时间线、调用追踪与运行证据。历史运行继续通过已有适配器读取。 |
| 执行与交付 | 当前已签收规格的最新 REAL 冻结计划可用于本机验证或 DeepSeek 原生工程运行。原生交付支持已登记的 Python Web 配置。 |

编排器校验依赖、循环和需求覆盖，并计算拓扑顺序与并行批次。批次表示依赖允许的并行机会。新规格签收会将旧计划标为过期，可查看可能受影响的任务，并基于新规格重新规划。

## 项目设计包

候选稿的「设计包」视图提供按需读取的模块索引、业务流程、设计决策、风险与评审。打开模块可查看需求、验收和来源，也可基于当前稿发起专题讨论或提交局部变更提案。工作草稿的模块视图同样支持这些操作。

用户签收时，服务端在同一事务内冻结 Project Design Package，保留版本、结构化模块、需求范围、评审和来源。新签收版本支持下载包含 JSON、Markdown、模块文件与完整性清单的 ZIP。原有导出继续提供 `DesignSpecContent 1.0`，适用于现有导入与历史签收版本。工程检查通过后，可生成扩展工程交接包。

集成应用按项目登记 `SpecRevision`。规划侧可读取完整 v1.0 正文，也可使用 `planning-input?summary=true` 获取全局摘要和模块索引，再按模块读取细节。[规格 Schema](tech/artifacts/schema/design-spec.schema.json) · [设计包与接口](architecture/PROJECT_DESIGN_PACKAGE.md) · [实施与验收报告](docs/reports/collaborative-design-workspace-upgrade.md)

## 运行本地原型

需要 Python 3.11+ 和 Node.js 22.12+。在仓库根目录的 PowerShell 中执行。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

打开 [本地工作台](http://127.0.0.1:8000/)。FastAPI 同时提供前端页面和 API，内部交接在同一进程完成。默认使用本地模拟 Agent 进行讨论。API 文档可在同一服务的 [Swagger UI](http://127.0.0.1:8000/docs) 查看。

### 使用真实模型

首次配置时，将 `.env.example` 复制为本机的 `.env`，填入 `DEEPSEEK_API_KEY`。讨论通过 `DISCUSSION_AGENT_MODE=real` 启用 DeepSeek，模型由 `DISCUSSION_MODEL` 指定。可在 `DISCUSSION_AGENT_MODE=simulation` 下保留模拟讨论，同时在规划页选择「真实模型」。规划与讨论共用密钥，规划可通过 `FLOWSTUDIO_PM_MODEL` 单独指定模型。

```powershell
Copy-Item .env.example .env
# 编辑 .env 后再启动。修改配置后重启服务。
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --env-file .env --host 127.0.0.1 --port 8000
```

真实模式会将任务所需的项目输入、规格或讨论上下文发送给 DeepSeek。`.env` 仅保存在本机。R5 验收使用离线模型夹具和实际交付包，真实 DeepSeek 工程闭环仍待验收。 [讨论角色与模型配置](backend/roles/README.md) · [R5 验收记录](docs/reports/R5-end-to-end-acceptance.md)

## FlowStudio 交接

1. 在首页点击「新建项目」，输入项目名称和初始需求。进入项目后，可用「新建协作」在同一项目下增加讨论。查看主持人生成的工作草稿，点击「开始完善」进入专业讨论，完成独立评审并签收规格。
2. 签收后可从成果卡直接进入规划。系统核对工程交接门禁；如有阻断项，可在规格面板的「开发就绪与工程交接」处理后重试。
3. 从签收成果卡点「进入规划」，也可通过顶部「规划」进入。选择已交接的规格版本，补充规划要求并发起规划。有密钥时可选择「真实模型」。内置「固定样例」用于匹配规格的回归测试，任务来自预置数据。
4. 点击「打开候选并审核」，在任务列表或画布上编辑任务，查看编排诊断。解决阻断项、确认假设后，显式冻结计划。
5. 在冻结版本的「工程规划交付包」中选择「打开开发执行」。当前 REAL 计划可用于本地执行绑定。TEST、过期及被替代计划仅可预览。

需要在验证 Agent 执行时跳过讨论，可在项目的「规划」页打开「发起规划」，点击「导入测试样例（跳过讨论）」。该操作会写入签收规格、设计包和工程交接回执，样例名为「离线待办清单」。选择真实模型后可发起规划；无在线密钥时，可在启动服务前设置 `$env:FLOWSTUDIO_PLANNING_OFFLINE_FIXTURE = 'e2e-handoff'`，以固定样例生成可冻结的 REAL 计划。选择固定模式时也可直接使用 `e2e-handoff` 编排样例。

希望完全离线并一次验证规划与执行时，使用样例启动脚本：

```powershell
.\scripts\start-sample.ps1
```

该脚本启用 `e2e-handoff` 规划样例和本地测试执行器，不会调用在线模型。打开 [本地工作台](http://127.0.0.1:8000/) 后，可直接在样例项目中发起规划、冻结并执行。

规格继续使用 `DesignSpecContent` v1.0。需要跨工具交换时，可在规格面板下载「导出签收 JSON」。同项目规划直接读取已交接的规格版本。 [规格导出](spec_handoff/README.md) · [规划与执行准备契约](docs/integration/CONTRACTS.md)

### 本机执行验证

在启动服务的 PowerShell 中设置 `$env:FLOWSTUDIO_ENABLE_EXECUTION_FIXTURE = '1'`，再按上面的命令启动。选取当前签收规格的最新 REAL 冻结计划，在「执行」页点击「开始验证运行」。这条链路由本地测试模型驱动，验证真实文件读写、证据和活动流。验证运行本身不调用在线模型。

停服务后备份 SQLite 时，同时保存数据库相邻的 `<数据库文件名>.execution/` 目录，以便还原验证产物。 [执行接口与验收记录](docs/integration/S4_1_REPORT.md)

### DeepSeek 工程执行

在本机 `.env` 中设置 `FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK=1`，填入 `DEEPSEEK_API_KEY`，按上面的 `--env-file .env` 命令启动。「执行」页选择 DeepSeek 模式、最新 REAL 冻结计划及 Python 或 JSON 静态检查，确认发送当前任务所需的冻结内容后启动。结果保留在本地 Run 专用目录。常规 Python 产物进行静态校验。登记交付配置会单独运行冻结功能用例。 [S4.2 验收与限制](docs/integration/S4_2_REPORT.md)

启用 DeepSeek 运行后可选择「允许按需委派」。主 Agent 仅在有独立子任务时选择委派，运行详情显示父子关系、预留和用量。 [S4.3 委派行为与验收](docs/integration/S4_3_REPORT.md)

在「执行」页可上传显式工作流 JSON，绑定到已冻结计划。工作台按定义呈现门禁、分支和阶段，并提供运行暂停、指导、审批和重试。 [工作流定义](docs/integration/S4_4_REPORT.md) · [运行控制](docs/integration/S4_5_REPORT.md)

普通工程执行从任务规划的冻结交付包进入「开发执行」，可直接使用冻结编排。采用 `python-web/v1` 交付类型时，在同一环境设置 `FLOWSTUDIO_ENABLE_PYTHON_DELIVERY=1`，使用已有的显式交付配置绑定签收的 Web 目标和冻结验收用例。正式构建需审批本次源码和测试证据，产物在「软件交付」中下载或验收。交付页会检查已登记文件的完整性，并在文件缺失或损坏时提示重新核对。 [Python Web 交付](docs/integration/S4_7_REPORT.md) · [R5 验收记录](docs/reports/R5-end-to-end-acceptance.md)

将已下载的 Web 包解压到独立目录，按包内 README 使用 CPython 3.11 或以上运行 `python app.pyz --check verification-cases.json` 和 `python app.pyz --serve --port 8765`。启动后打开 `http://127.0.0.1:8765/`。程序将运行状态保存到启动目录的 `state.json`。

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

当前主线的闭环验收和限制见 R5 报告。S3.3 的测试数量和截图保留在当时的阶段记录中。 [R5 闭环验收](docs/reports/R5-end-to-end-acceptance.md) · [S3 历史测试与截图](docs/integration/S3_REPORT.md)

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

- [R0–R5 工程阶段报告](docs/reports) · [当前闭环验收](docs/reports/R5-end-to-end-acceptance.md)
- [观测功能专项开发交接](docs/integration/OBSERVABILITY_IMPLEMENTATION_SPEC.md) · [观测工作区设计与截图](docs/integration/OBSERVABILITY_UI_DESIGN.md) · [观测开发环境与截图复现](frontend/src/observation/README.md)
- [S3-R3 左侧导航与专业工作区](docs/integration/S3_UI_ARCHITECTURE_REFINEMENT.md)
- [S3-R2 项目工作区与截图](docs/integration/PROJECT_WORKSPACE_REDESIGN.md)
- [融合架构](docs/integration/ARCHITECTURE.md) · [源文件迁移矩阵](docs/integration/MIGRATION_MATRIX.md) · [历史路线图](docs/integration/ROADMAP.md)
- [讨论编排](discussion_orchestration/README.md) · [初稿恢复](backend/initial_drafts/README.md) · [讨论 API](backend/discussions/README.md) · [前端开发](frontend/README.md)
- [S4 实施状态](docs/integration/S4_IMPLEMENTATION_STATUS.md) · [S4.1 原生工程执行验证](docs/integration/S4_1_REPORT.md) · [S4.2 真实模型验收](docs/integration/S4_2_REPORT.md)
- [S4 执行准备契约](docs/integration/EXECUTION_PREPARATION.md) · [JSON Schema](tech/artifacts/schema/execution-preparation.schema.json) · [固定样例](tech/artifacts/examples/execution-preparation.test.json)
- [作业三 E/F 观测工作台接入](docs/integration/WF_OBSERVE.md)
- [签收、计划、执行回执与观测接口的公共契约](observatory/docs/main-control/03-contracts.md)
