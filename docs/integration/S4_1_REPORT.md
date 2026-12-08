# S4.1 原生工程执行验证

日期 2026-12-04。基线 `4944930`，实现分支 `feat/s4-native-agent`。对应设计第 19 节的 S4.1 和 A01、A02、A05 基础验收。

## 实现与入口

1. 在服务端启用 `FLOWSTUDIO_ENABLE_EXECUTION_FIXTURE=1`，使用现有本地启动命令。
2. 在当前项目完成规格签收、工程交接、REAL 规划和计划冻结。打开「执行」，确认冻结计划和摘要后点击「开始验证运行」。
3. 工作台展示 Run 状态、任务、模型及工具活动和验证产物。切换项目或刷新后可从运行历史查看。只有独立验证和证据登记均提交成功的任务才显示「验证通过」。

| 组件 | 本阶段实现 |
| --- | --- |
| [编译器](../../backend/execution/compiler.py) | 从同进程 `PlanningReview.preparation` 消费已签收规格和冻结计划。将旧任务、依赖和输入产物映射到 `execution-ir/v1`，检查环、引用、资源和版本。阶段标签仅用于分组。 |
| [执行绑定和调度](../../backend/execution/service.py) | 绑定冻结来源、IR 和执行配置，归档项目及过期、被替代、TEST 计划拒绝启动。启动从数据库重新核验。单 worker 按依赖串行执行，启动请求按项目内 UUID 幂等，队列最多 25 个待处理或运行中的 Run。 |
| [原生工具与校验](../../backend/execution/runtime.py) | 确定性模型替身读取冻结任务、为每个产物端口写入一个验证证据文件。输出路径由宿主派生，写入采用独占创建。验证器读回文件，核对源版本、任务、验收条目及前置产物摘要。每节点模型替身调用两次，工具次数取输出端口数量加一，并在工具和验证边界检查 15 秒执行预算。 |
| [账本](../../backend/execution/journal.py) / [接口](../../backend/execution/api.py) | SQLite 同事务保存关键状态与 `run-event/v1`。产物登记、成功校验、节点终态同事务提交。SSE 从 `Last-Event-ID` 或 `after_seq` 补读已提交事件。进程重启时遗留运行标记中断，保留证据并避免自动重放未知副作用。 |
| [执行工作区](../../frontend/src/execution/ExecutionWorkspace.tsx) | 使用现有项目导航与布局。提供冻结计划选择、启动、运行历史、逐条活动、失败诊断和产物摘要。 |

新增接口使用 `/api/v1/projects/{project_id}` 前缀。 `POST /execution-bindings` 接收 `plan_revision_id` 和可选 `executor`，仅注册 `engineering.native`。 `POST /execution-runs` 接收 `binding_id` 和 UUID `Idempotency-Key`。 `GET /execution-runs` 返回启用状态及最近运行，`GET /execution-runs/{run_id}` 返回 `snapshot_seq`、任务和产物。 `GET /execution-runs/{run_id}/events` 返回顺序 SSE，`follow=false` 读取连接建立时的有限历史。

## 验收实测

| 项目 | 实测结论 |
| --- | --- |
| A01 来源和绑定 | 通过正式签收、交接及冻结入口创建两个节点的真实 Run。复核规格和计划摘要、绑定幂等、TEST、过期、被替代、旧外部执行器和跨项目拒绝。规划提供方在测试中使用协议替身，无在线调用。 |
| A02 旧计划兼容 | 旧冻结计划编译、顺序依赖及前置产物通过。循环、无控制依赖的数据引用及未注册执行器拒绝。当前仓库的上游输入是 PlanRevision，新 WorkflowDefinition 编译留待 S4.4。 |
| A05 原生文件运行 | 实际文件读写与独立验收通过。覆盖越界工具调用、硬链接、前置产物篡改、输出篡改、重复改写和时限。模拟验证失败后节点与 Run 标记失败，依赖节点阻塞。 |
| 活动与恢复 | API 在产物写入前返回 `tool.started`，复核幂等重发、顺序补读、旧游标和跨项目拒绝。重启后已完成历史保留，遗留排队运行标记中断且无新文件。 |
| Windows 浏览器 | 以隔离数据库启动实际后端。在执行页点「开始验证运行」，最终复测 Run `09207b2c-c10e-497c-be2f-19ffc8383d22` 有两个通过节点、37 条连续活动和两份产物。SSE 中两个节点的产物均先登记，再出现独立验证成功。工作台刷新恢复已实测。 |
| 回归 | `python -B -m pytest -q tests/test_native_execution.py tests/test_execution_runtime.py` 9 项通过。`python -B -m pytest -q -rs tests backend/tests spec_handoff/tests` 全量 561 项通过、9 项跳过，另有 208 个子测试通过。跳过项为可选在线验证、模拟基准和独立 SE-lib 联调。 前端生产构建成功，`node --experimental-strip-types --test tests/*.test.mjs` 26 项通过。 |

浏览器实测的前置任务证据为 672 字节，SHA-256 为 `4743d9abd845f84e43b828b8026343b7e36a991f5bdf0c45f9dfd1a4c8a11cb9`。下游证据为 796 字节，SHA-256 为 `c46c1e163d22025ec046615c36522cccc0941ba36855fce04971d7a21c3a89e0`。按落盘文件分别重算，与 SQLite 记录一致。

## 配置、备份与下一阶段

S4.1 独立实现，沿用项目现有依赖与 SQLiteStore。运行不需要外部 Coding Agent，也没有安装依赖、执行项目脚本或发送真实模型请求的能力。验证通过表示文件工具、执行链路及证据一致性通过。项目业务代码、构建交付、在线模型自主任务留待后续验收。当前 Windows 环境未发现 Docker 或 Podman。

新增 SQLite 表在服务启动时创建，可通过关闭验证开关停止新运行并保留历史。文件保存在数据库相邻目录 `<数据库文件名>.execution/<run_id>/`。备份或迁移完整证据时，应先停服务并同时保存 SQLite 备份及该目录，恢复时保留两者的相邻位置。回退应用到旧分支时遵循现有的数据库备份与回退流程。

S4.2 在同一 Run 和文件工具边界接入真实 DeepSeek、有限修复与取消。先验证真实模型完成受控文件任务，再核对允许执行项目命令所需的进程、文件、网络和凭据隔离。阶段状态见 [实施状态](S4_IMPLEMENTATION_STATUS.md)。
