# 作业三 E/F 观测工作台接入说明

本文记录课堂作业 3 的 E（事件账本与执行）与 F（观测工作台）如何进入本仓库，以及它与 FlowStudio、S4 执行准备的关系。

接入形态：**同仓并列部署 + 同源只读契约**。E/F 以独立进程运行并持有自己的数据库；FlowStudio 新增 `backend/observation/`，按项目归属校验后只读转发运行快照、事件、复盘和证据派生视图，前端观测工作区直接消费这些接口。两边不共享进程与事务。

## 来源与落点

| 项 | 值 |
|---|---|
| 源目录 | `D:\下载\作业3\wf-observability`（分支 `ef/integration`） |
| 目标目录 | `observatory/` |
| 增量规模 | 相对源仓库 `main` 的 21 个文件增量 |
| 现有规模 | 约 17,500 行（Python + JS + JSON + 文档） |
| 依赖 | 无第三方依赖，仅 Python 标准库（`pyproject.toml` 中 `dependencies = []`） |
| Python 基线 | 3.12（脚本会优先挑 3.12） |

复制时排除了 `.git`、`__pycache__`、`.venv`、`.pytest_cache`、`dist`、`build`、`.data`，包路径 `prototype.*` 与测试入口保持原样，未做重排。

## 目录结构

```text
observatory/
├── prototype/
│   ├── wf_observe/
│   │   ├── server.py          # 零依赖 HTTP 服务：REST + SSE + 静态页面
│   │   ├── runtime.py         # Run 生命周期、交互命令、复盘计算
│   │   ├── reducer.py         # 事件 → 快照投影，序号连续性校验
│   │   ├── event_store.py     # 事件账本持久化
│   │   ├── workspaces.py      # 工作区/项目关联
│   │   ├── postmortem.py      # 事后复盘报告
│   │   ├── evidence.py        # 只读证据视图：瓶颈、失败树、产物谱系、归档包
│   │   └── execution/         # E：执行层
│   │       ├── service.py     # 执行服务
│   │       ├── scheduler.py   # 并行调度
│   │       ├── journal.py     # 执行日志
│   │       ├── sources.py     # 目标与来源解析
│   │       ├── workspace.py   # 工作区物化
│   │       ├── artifacts.py   # 产物收集与校验
│   │       └── coding_adapter.py  # 编程 Agent 适配（含 Windows 路径处理）
│   ├── web/                   # 观测界面：运行列表、流程画布、时间线、复盘
│   └── tests/                 # 118 项
├── contracts/                 # run-event / run-snapshot / postmortem 等 JSON Schema
├── cases/                     # 端到端验收输入
├── docs/                      # 方案与主控设计（原样保留）
├── scripts/                   # 源仓库自带启动脚本
└── evidence/                  # 验收证据
```

## 运行

```powershell
# 仓库根目录
.\scripts\run-observatory.ps1

# 自定义端口与执行配置
.\scripts\run-observatory.ps1 -Port 8011 -ExecutionConfig D:\AI_Lab\wf-execution.ef.json
```

默认参数：`127.0.0.1:8010`，数据目录 `observatory\.data`，执行配置可选。脚本优先选择 Python 3.12，找不到时回退到 PATH 中的 `python`。相对数据目录和执行配置会在切换到 `observatory/` 工作目录前解析成绝对路径。

也可以直接进目录跑：

```powershell
cd observatory
python -B -m prototype.wf_observe.server --host 127.0.0.1 --port 8010 --data-dir .data
```

## 与 FlowStudio 的连接点

FlowStudio 中的跳转地址由 `.env` 配置：

```ini
WORKFLOW_OBSERVATORY_URL=http://127.0.0.1:8010/
```

链路是：

1. 调用 FlowStudio 的 `POST /api/v1/discussions/{session_id}/observability/links` 手工登记关联；冻结计划后自动创建 Run 和关联尚未实现。
2. `backend/discussions/observability.py` 从 `observation_run_links` 表读取 `workflow_run_id`。运行 ID 按执行服务契约作为不透明字符串保存（例如 `run_<hex>`），不会强制转换成 UUID。
3. 若上面这个环境变量是合法的 http/https 地址，就给每条关联拼出 `view_url = <endpoint>?workflow_run_id=<id>`。
4. 前端展开执行活动时显示「查看全局运行」，点击跳到观测工作台对应 Run。

**未配置该变量时不会生成链接，也不影响讨论与规划功能。** FlowStudio 从不向该地址主动推送内容，数据流向是单向的「跳转」，不是「上报」。

### 参数名兼容改动

FlowStudio 使用的参数名是 `workflow_run_id`，而观测工作台原生只认 `?run=`。为避免链接点进去落不到具体 Run，`observatory/prototype/web/app.js` 增加了别名读取：

```js
preferredRunId:
  new URLSearchParams(window.location.search).get("run") ||
  new URLSearchParams(window.location.search).get("workflow_run_id"),
```

`?run=` 优先，保持对原有证据链接（`?run=…&task=T03&tab=timeline`）的兼容。

## 项目级 Run 读契约（同源入口）

`backend/observation/` 把 E/F 的读接口收进 FlowStudio 的 `/api/v1` 命名空间，前端观测工作区只认这一份契约。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/runs?after=0&limit=50` | 项目已登记的 Run 列表；合并观测侧摘要并返回 `next_cursor` / `has_more` |
| POST | `/api/v1/projects/{project_id}/runs` | 登记冻结计划与 Run 的引用；需 `Idempotency-Key` |
| GET | `/api/v1/projects/{project_id}/runs/{run_id}?at_seq=` | Run 快照；`at_seq` 为历史回放序号 |
| GET | `/api/v1/projects/{project_id}/runs/{run_id}/events?after_seq=&limit=` | 按序号升序的增量事件，返回 `next_cursor` 与 `has_more` |
| GET | `/api/v1/projects/{project_id}/runs/{run_id}/report` | 复盘报告（事实、指标、阻断、决策、发现、产物谱系） |
| GET | `/api/v1/projects/{project_id}/runs/{run_id}/evidence?at_seq=` | E 的只读证据派生视图（瓶颈、失败树、产物谱系、账本重放核验） |

设计要点：

1. **归属先于数据**：每次读取先查 `run_refs` 是否属于该项目，再访问观测服务；跨项目的 Run 一律 404，不靠前端过滤。Run 列表还会连接 `plan_revision_refs` 与 `project_spec_revisions`，给出该 Run 绑定的冻结计划与签收规格版本。
2. **运行号是不透明字符串**：观测服务生成 `run_20261204T100251_c2778e` 形式的运行号。`RunRegistration.id` 因此接受 UUID 或 `^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$` 的运行号，`run_refs.id` 本来就是 TEXT，无需迁移。
3. **降级可见**：观测服务不可达时，`GET /runs` 仍返回 200，标记 `observatory: "unavailable"`，已登记的 Run 照常列出但 `observed: false`；单条快照/事件/复盘/证据则返回 503（`OBSERVATORY_UNAVAILABLE`）。这样观测服务掉线不会让整个工作区变成空白页。
4. **快照主体不在本仓复制**：`run`、`tasks`、`attempts`、`tools`、`approvals`、`artifacts`、`counters` 直接沿用 [run-snapshot.schema.json](../../observatory/contracts/run-snapshot.schema.json)，事件沿用 [run-event.schema.json](../../observatory/contracts/run-event.schema.json)，复盘沿用 [postmortem-report.schema.json](../../observatory/contracts/postmortem-report.schema.json)。FlowStudio 只在外层加 `link`（项目、运行、计划、规格）与 `at_seq` 字段，避免出现第二份会漂移的真相。报告中的 Token 未采集时为 `null`，已采集到 0 时为 0；暂无按模型和可信单价计算的成本实现，成本保持 `null`。
5. **只读**：这里没有任何写观测库的路径；执行、审批、重试仍由观测服务自己的动作接口负责。

### 前端观测工作区

`frontend/src/observation/` 的九个视图现在读同一份契约：运行总览、实时工作流（只读 React Flow，按依赖最长路径分层）、Agent 协作、事件时间线（按任务/来源/级别/事件类型/时间范围/文本筛选）、运行分析、历史回放（`at_seq` 前后跳转并可续读）、事后复盘、Run 历史（游标分页）、项目事件。运行分析和事后复盘还读取 E 的证据派生视图，展示瓶颈、失败树及账本重放核验。切换项目会卸载旧工作区并取消在途请求。

### 计划绑定与运行来源

项目 Run 列表返回 `binding_status`、`source` 与 `mode`。观测对照上游计划版本和 SHA-256 摘要，兼容同一摘要的裸值及 `sha256:` 前缀。明确不匹配的登记返回 409。上游暂时不可达或缺少摘要时，引用可以处于待校验状态。快照、事件、复盘与证据读取均要求绑定通过核对。已存在的错误引用会标为不匹配，界面保留历史记录供排查。

实时视图轮询未终结的 Run，历史回放按请求的精确事件序号读取快照。默认演示 Run 拥有自己的计划 ID 与摘要，可在独立观测服务中查看；向项目登记时必须使用与 Run 匹配的冻结计划。项目同源 API 的仿真联调可运行 `python -m pytest -q tests/test_observation_api.py`，其中 HTTP 用例使用与临时项目冻结计划一致的测试账本。

### 历史端到端验收（2026-12-04）

以下记录来自绑定校验落地前，供查看原 E/F 联调过程。

```powershell
# 1. 起观测服务，造一条带重试的仿真运行
.\scripts\run-observatory.ps1
$run = (Invoke-WebRequest http://127.0.0.1:8010/api/v1/runs -Method Post -ContentType application/json `
  -Body '{"profile_id":"lightweight-service-v1","scenario":"retry"}' -UseBasicParsing).Content | ConvertFrom-Json
$run.run.id   # run_20261204T100251_c2778e

# 2. 把该运行登记到项目（需已冻结计划）
#    POST /api/v1/projects/<project>/runs {"run_id":"<run id>","plan_revision_id":"<冻结计划 ID>"}

# 3. 读回
#    GET /api/v1/projects/<project>/runs                      -> observatory:"ok"，状态 RUNNING
#    GET /api/v1/projects/<project>/runs/<run id>             -> 4 个任务、3 个 Attempt、seq 22
#    GET /api/v1/projects/<project>/runs/<run id>/events      -> 5 条，has_more=true
#    GET /api/v1/projects/<project>/runs/<run id>/report       -> 1 个阻断、2 条发现
```

同一次实测里，未登记的 `run_missing_xyz` 返回 404；观测服务停掉后，列表接口仍返回 200 且 `observatory` 为 `unavailable`。

## 边界：接进来了什么，没接进来什么

**已可用**

- 观测工作台独立可跑：运行列表、流程画布、节点检查器、事件时间线、SSE 增量、历史回放、暂停/恢复/取消/重试/审批、复盘导出。
- E 的执行层代码完整随迁（`execution/` 全量，28 KB 的 `service.py` 在内），不只是一份契约。
- 证据包导出 `GET /api/v1/runs/{run_id}/export`：一次给出事件、快照、复盘（与 `/report` 一致）、瓶颈、失败树、产物谱系；`?format=zip` 打包 `events.jsonl`、`run-snapshot.json`、`report.json`、`report.md`、`evidence.json` 和带 SHA-256 的 `manifest.json`，对应 `06-acceptance.md` 的证据归档清单。
- 与 FlowStudio 的跳转链路打通，参数名已对齐。
- **同源读契约已上线**：`backend/observation/` 提供项目范围的 Run 列表、登记、快照、增量事件、复盘与证据六类接口；列表带游标分页，所有单 Run 读取先校验 `run_refs` 归属，观测服务掉线时按条目降级而不是整页失败。
- **观测工作区已接真实数据**：九个视图（含新增的「项目事件」）可读取已登记的 Run；运行分析与复盘使用 E 的真实账本派生证据。Run 创建和登记仍由执行侧手工衔接。

### 证据包口径

`/export` 只读已保存事件和创建 Run 时冻结的输入，不触发执行、不写状态，因此历史位置（`at_seq`）也能导出同一口径。

| 片段 | 来源 | 用途 |
| --- | --- | --- |
| `evidence.summary` | 事件投影 | 事件/任务/尝试/产物/审批计数，含 `artifact_validation_failures` 与 `replay_matches_snapshot` |
| `evidence.bottlenecks` | 事件时间戳 + `duration_ms` + `usage` | 最长等待、最长执行、最多重试、最高 Token、最长审批等待，附逐任务明细 |
| `evidence.failure_tree` | 失败 Attempt、`task.failed/blocked/canceled`、依赖图 | 根因事件、上游依赖、错误类别、最终处置（recovered/blocked/failed/canceled） |
| `evidence.artifact_lineage` | `artifact.*` 事件 + 冻结计划的 `inputs` | 摘要、校验结果、生产者 Attempt、下游消费者 |

`replay_matches_snapshot` 是成功标准「任意已展示状态都能由事件账本重建」的在线校验：用同一批事件重放得到的快照与已提交快照逐字段比较。

**没有做**

- **没有合并进 FlowStudio 的 FastAPI 进程。** 两者仍是两个端口、两个数据目录，跨服务不共享事务。FlowStudio 侧的读接口是转发，不是镜像。
- **FlowStudio 仍不创建 Run。** `backend/planning` 的「生成执行准备信息」在 REAL 计划上仍返回 `AWAITING_EXECUTION_MODULE`。真正跑起来还差一段「冻结计划 → 观测侧 Run 请求 → 回填运行号」的适配代码，目前需要手工登记运行号。
- **登记仍是手工的**：讨论侧 `POST /links` 与平台侧 `POST /projects/{id}/runs` 都需要显式调用，没有自动衔接。
- **前端未做浏览器截图回归**：本机没有可用的 Chrome/Edge，仅完成 `tsc --noEmit`、`vite build` 与接口级端到端验证。

## 验证记录（2026-12-04）

| 项 | 命令 | 结果 |
|---|---|---|
| E/F 单元测试 | `python -B -m unittest discover -s prototype/tests -t .` | **118 项通过**，55 秒 |
| 证据包导出 | `test_evidence.py`（8 项）+ `test_http.py::test_export_*` | 摘要/瓶颈/失败树/谱系口径、零 Token、`at_seq` 裁剪、ZIP 清单摘要逐字节一致、404/400 |
| F0 / F1 / F2-F3 冒烟 | `evidence/local/2026-12-03_ef-baseline/f*_smoke.py` | **48 项断言通过** |
| 前端语法 | `node --check prototype/web/app.js` / `workspace.js` | 通过 |
| 启动脚本 | 从 `D:\codex` 用相对 `-DataDir` 启动 `scripts/run-observatory.ps1` | 正常监听；数据目录解析到调用目录下的绝对路径 |
| 服务 HTTP 冒烟 | `GET /`、`GET /api/v1/runs` | 均返回 200 |
| `GET /api/v1/workspaces/{id}` | 未配置上游时 | 503，符合契约约定 |
| Windows 路径安全 | 保留设备名回归，Python 3.12 / 3.15 | 两个版本均通过；不再依赖已移除的 `PureWindowsPath.is_reserved()` |
| 关联契约回归 | `tests/test_design_observability.py`、`tests/test_execution_feedback.py`、`tests/test_engineering_handoff.py`、`backend/tests/test_acceptance.py` | 最终严格校验调整后 **34 项通过、2 项跳过**；包含换行/空白 ID 拒绝 |
| FlowStudio 全量回归 | `python -m pytest -q -rs tests backend/tests spec_handoff/tests`（Python 3.12，授权 Windows 环境） | **562 项通过、9 项条件跳过、208 个子用例通过**，3 分 46 秒 |
| 观测读契约测试 | `pytest tests/test_observation_api.py` | **10 项通过**：跨项目归属、分页、幂等冲突、快照序号校验、证据透传/错配拒绝、真实 E HTTP 联调与客户端 URL 安全 |
| E → FlowStudio HTTP 联调 | `tests/test_observation_api.py::test_flowstudio_reads_real_observatory_snapshot_events_report_and_evidence` | 真实 E 本地 HTTP 服务：快照、事件分页、复盘和证据重放核验均通过 |
| 前后端联调 | 观测服务 `:8010` + FlowStudio `:18978` + 真实仿真运行 | 登记 201；列表 `observatory:"ok"`；快照 4 任务 / 3 Attempt / seq 22；事件 `has_more`；复盘 1 阻断 2 发现；未知运行 404 |
| FlowStudio 前端构建 | `npm run build` | 通过；Vite 提醒主 JS chunk 超过 500 KB |

## 已知缺口

1. **执行配置为可选**：不传 `--execution-config` 时只能跑模拟执行，不触达真实仓库。
2. **两端状态各自演进**：FlowStudio 的 `AWAITING_EXECUTION_MODULE` 与观测侧的真实 Run 之间没有状态回写。
3. **端口需自行避让**：源仓库默认 8000，与 FlowStudio 冲突，脚本已改为 8010。

## 相关文档

- 源方案：[observatory/README.md](../../observatory/README.md)
- 观测数据模型：[observatory/docs/OBSERVATION_MODEL.md](../../observatory/docs/OBSERVATION_MODEL.md)
- FlowStudio 侧关联实现：`backend/discussions/observability.py`
- 执行准备契约：[EXECUTION_PREPARATION.md](EXECUTION_PREPARATION.md)
