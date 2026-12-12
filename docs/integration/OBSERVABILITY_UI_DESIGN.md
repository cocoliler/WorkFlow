# WorkFlow 全生命周期观测工作区设计

## 本阶段交付

在 S3-R3 双层侧栏下，`/projects/:projectId/observation` 现在有运行总览、实时工作流、Agent 协作、事件时间线、运行分析、历史回放、事后复盘及 Run 历史八个视图。侧栏复用项目切换、折叠和宽度控制。Run 绑定登记后，总览、执行拓扑、Agent、事件、复盘和账本证据读取真实 E 数据；未采集的指标仍显示为空状态。项目时间线读取项目、讨论、规格、规划、运行和交付登记事件，并提供来源筛选、分批查看和事件检查器。

项目事件读路径仍是当前 FastAPI 与同一 SQLite；Run 读路径通过项目归属校验后转发到独立的观测服务。界面保留项目范围和事件 ID，点击项目事件可核对完整 JSON、发生时间及关联 ID。`planning.started` 和 `planning.finished` 对应 PM 规划任务，`planning.execution_prepared` 对应执行准备。Run 创建和计划自动绑定仍需执行侧衔接。

## Antumi 源码研究

基线 `flyhero/antumi main@d4b099182fb0cf586fea91ce1db9c59de50d348e`。检查路径相对于 `packages/desktop/src/renderer/src`。Antumi 使用 Apache-2.0。本阶段仅借鉴视觉和交互组织方式，未复用 Antumi 源码、CLI 适配或桌面环境。 [固定源码](https://github.com/flyhero/antumi/tree/d4b099182fb0cf586fea91ce1db9c59de50d348e/packages/desktop/src/renderer/src)

| 源码 | 数据与交互 | WorkFlow 借鉴方式 |
| --- | --- | --- |
| `components/OverviewView.tsx` | 使用工作台状态和聚合筛选，选择一条记录会定向打开关联会话、任务或团队成员 | 总览优先展示可去处理的待审批、阻塞和失败任务，点击后在当前 Run 中定位 |
| `components/DashboardPanel.tsx`、`DashboardKpis.tsx`、`DashboardRing.tsx`、`dashboard-model.ts` | 时段统计用 RPC 读取，当前任务分布取实时状态；图段筛选通过 onPick 回传。计算中明确定义比率分母和上一时段缺失处理 | 区分实时任务分布与时间范围统计。S4 图段选择只改变同一运行视图的筛选 |
| `components/TaskBoard.tsx`、`TaskDependencies.tsx`、`TaskActivity.tsx`、`task-dependencies.ts`、`work-activity.ts` | 基于真实任务依赖绘制，随布局变化重算连线；任务、会话和团队运行合成活动摘要，优先突出待用户回应 | 节点保持依赖语义，状态色配文字，悬停及键盘聚焦可追踪上游。依赖仍来自冻结图 |
| `components/SquadWorkPanel.tsx`、`AgentCalls.tsx`、`ChatActivityStep.tsx`、`delegation-timeline.ts` | 按实际成员会话和调用记录展示活动；用调用或引用 ID 把分派及回执插回时间线，长活动逐层展开 | 以已记录执行器、调用和 Attempt 分组。只有一个 Engineering Agent 时只展示一个实例 |
| `components/TaskInspector.tsx`、`ConversationInspector.tsx`、`Inspector.tsx` | 由任务或会话持有选中上下文，按 Git、协议与证据读取 Diff 等详情；面板可关闭及调宽 | 共用容器，任务、Attempt、工具、事件各自提供详情。审批固定到可行动对象，轻量摘要留在中央 |
| `components/UsageRings.tsx`、`UsageTables.tsx`、`ActivityHeatmap.tsx`、`visualization-runtime.css` | 用量报告按模型、账户和时段下钻，热力图以日期聚合真实活动；样式使用语义变量和紧凑布局 | 当前无执行指标时显示未采集。S4 按 Run 及任务下钻，热力图与长期趋势可延后 |

## wf-observability 能力和接入方式

源仓库 `wzz2006/wf-observability main@d2123ad1b9a08ccfdebfc6fc58e69b7ed9df77a3`。 [固定源码](https://github.com/wzz2006/wf-observability/tree/d2123ad1b9a08ccfdebfc6fc58e69b7ed9df77a3)

| 原模块 | 可以直接复用的业务能力 | S4 适配 |
| --- | --- | --- |
| `prototype/web/index.html`、`app.js`、`styles.css` | Run 选择、DAG、任务详情、事件、回放滑条、复盘与人工动作有实装结构；部分入口关联原演示数据 | 保留行为和状态分类，迁入 WorkFlow 项目观测区域；前端走同源接口 |
| `event_log.py` 与 `reducer.py` | 校验版本、序号与 actor；按 Run 逐事件归约。重复事件按 ID 去重，状态变更保留 Attempt、工具、审批和产物引用 | 归约器仍为执行读模型的唯一权威。项目事件时间戳和分页游标仅服务项目历史 |
| `runtime.py`、`server.py` | 支持快照、指定序号回放、分页、SSE、复盘报告及产物读取。原 `RunStore` 和 `SimulationManager` 为独立原型提供模拟路径 | 复用真实执行端口、恢复和报告语义。仅使用真实生成且授权的记录，并标识来源 |
| `execution/journal.py`、`service.py`、`sources.py`、`scheduler.py` | SQLite 执行账本、事务追加、幂等命令、版本与绑定来源、依赖调度、审批、取消、重试和中断恢复 | 将来源解析适配到同一 Project 的冻结规格、计划和可信执行绑定，沿用服务端允许的动作与账本语义 |
| `engineering_agent/runtime.py`、`session.py`、`execution/coding_adapter.py`、`artifacts.py` | 真实尝试关联工具、检查、事件、结果与受控产物。回执校验 Run、Task、Attempt 身份；用量字段可以缺失 | 用型别化引用读取工具与验证证据，文件变更和日志通过授权产物端口。显示仅来自执行实例的真实资料 |

执行事件以 `run.created` 为第一个应用事件。归约可处理 `run.*`、`task.*`、`attempt.*`、`tool.*`、`approval.*` 和 `artifact.*`，未知类型可计数。原目录同时包含模拟和真实运行样本，当前产品页面不加载这些记录。

## 组件复用矩阵

| 工作区能力 | 来源和拟复用组件 | 当前状态 |
| --- | --- | --- |
| 项目导航与动态上下文 | WorkFlow `GlobalNavigation`、`ContextSidebar`、`WorkspaceOutlet`、`PaneResize` | 已接入，支持项目切换、折叠和调宽 |
| 总览和资源分布 | Antumi 总览、Ring、Usage 的交互模式；wf-observability 快照、报告和 evidence bundle 作为读源 | 可读取实际 Task、Attempt、瓶颈、Token 覆盖和重放核验；缺失数据显示未采集 |
| 依赖画布 | SE-lib `main.tsx` 画布组合和 `canvas.tsx`、`canvas-tools.ts`，WorkFlow 已保留的 React Flow 节点定位与自动布局 | 已确定复用方案，等待 S4 执行绑定与状态数据 |
| 事件流与详情 | 项目事件 API、项目级 Run 事件 API、`InspectorPanel` | 项目与 Run 事件分开读取；Run 事件支持分页、筛选和检查 |
| 回放与复盘 | wf-observability 归约、快照、报告、证据派生视图 | 可按 `at_seq` 读取快照并显示失败树、瓶颈、产物谱系和账本重放结果；回放仍为只读 |
| 审批动作 | wf-observability 服务端命令接口 | Run 页只展示审批记录，审批决策仍需执行模块入口 |

## S4 可视化与数据契约

```mermaid
flowchart LR
  P["项目事件 API"] --> V["项目活动时间线"]
  F["冻结规格、计划和执行绑定"] --> R["Run 与执行账本"]
  R --> S["服务端 reducer 和快照"]
  R --> T["Run 事件流"]
  S --> W["只读工作流与检查器"]
  S --> B["按序号回放"]
  R --> C["复盘报告与证据"]
```

- **标识与迁移**。S2 信封使用 `event_id/project_id/source/event_type/timestamp/correlation_id/payload/schema_version`，`next_cursor` 是项目流分页游标。执行信封另有 `run_id/seq/type/occurred_at/recorded_at/actor/severity` 及可选 Task、Attempt、trace/span。S4 由冻结 Run 注册确定项目映射，关联保留原执行事件 ID 与 `(run_id,seq)`，两类流分开读取。执行校验应拒绝跨项目读取，继续复用归约器。
- **总览与画布**。从快照展示 Run 状态、版本、正在运行的任务、等待审批、阻塞与失败。通过任务比例明确显示「成功任务数 ÷ 冻结计划任务数」，失败、跳过与取消分别计数。原 reducer 将可重试的失败保留为可处置状态，应按快照区分终态和待重试。运行时长依据实际开始和结束时间。画布结构来自冻结计划和绑定，实时节点着色来自快照。等待依赖、待审批、运行中、失败和完成有独立文字及稳定语义。边仍表示依赖，理论批次不会被画成实际并发记录。观测模式关闭业务编辑，平移、缩放、定位、小地图及自动布局仅改变视图。
- **活动与检查器**。Run 时间线按 Task、Attempt、工具调用和关联标识组织。任务、Agent、类型、严重级别和时间范围均过滤当前 Run。默认展示关键事件，详情逐级展开。检查器从同一选择读取需求、任务、尝试、调用、Diff、受控日志、检查结果、审批和产物；工具参数和输出使用经脱敏的记录或受授权引用。审批由服务端返回允许的动作，带当前版本和幂等命令调用。
- **资源分析**。Run 墙钟耗时和各 Attempt 耗时相加分别展示。模型调用、工具结果、等待时长和 Token 使用已记录计数；部分 Attempt 缺失用量时标示范围和采集缺口。缺失值显示未采集。费用估算需要模型、时间窗口、真实用量和可追溯单价，当前不生成金额。
- **回放和复盘**。Run 选择后，将事件序号送往服务端快照读口，支持逐事件前后定位。回放与实时视图各自持有游标及选择，回放禁用写入动作。退出后读取最新执行快照。复盘事实来自报告和证据链接，分析建议有独立标识和来源。无证据的推断保留为待核验。

## 验证与截图

用户提供的九张原型图用于确定工作区的信息顺序。左侧上下文以紧凑列表切换视图，项目时间线按时间、来源标记和活动名称排成一行，来源筛选和搜索面向当前批次，详细证据由右侧检查器展开。总览的人工关注项、依赖画布中的任务状态、Agent 活动列表、耗时条和 Token 构成图，以及逐事件回放控件，都以 S4 的 Run 数据为启用条件。原型中的示例数值用于说明布局。

Windows Chromium 以独立测试库运行正常产品界面。样例规格来自固定预设，经真实项目、规划、保存和冻结 API 写入 SQLite。浏览器核对了检查器 JSON 与项目事件 API 逐字段一致、按来源筛选、可调检查器宽度、关闭检查器、项目切换隔离，并确认回放保持等待状态。

- [运行总览空状态](observability-screenshots/01-overview.png)
- [真实规划事件和检查器](observability-screenshots/02-project-events-dark.png)
- [浅色主题的项目事件](observability-screenshots/03-project-events-light.png)
- [实时工作流画布区域](observability-screenshots/04-workflow.png)
- [Agent 协作列表区域](observability-screenshots/05-agents.png)
- [运行分析区域](observability-screenshots/06-analysis.png)
- [历史回放画布区域](observability-screenshots/07-replay.png)

当前验证使用 `npm.cmd --prefix frontend run build`、FlowStudio 项目级 Run API 契约测试和 E/F 原型完整单测。浏览器入口沿用 `scripts/check_project_workspace_browser.mjs` 和 R2 的临时数据库生成方法。Run 列表、快照、增量事件、复盘和证据派生视图已通过同源读契约接入；自动创建/登记 Run、SSE 实时订阅、审批动作与受控产物下载仍需后续执行模块衔接。本次观测接入不改变执行权限和业务状态机。
