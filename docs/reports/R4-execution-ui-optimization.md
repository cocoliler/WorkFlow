# WorkFlow R4 原生 Agent 前端与工程交互

## 审计基线

本次以 R3 的 `2271b8d` 为基线，在本地 `integration/r4` 实施。核对了 R0 至 R3 报告、`WorkspaceOutlet` 和项目级导航、执行与交付页面、观测的 `RunView` 和 `runModel`、规划工作区的公共布局与主题、API 客户端、SSE 和服务端执行、观测及交付投影。

R3 的三张基线截图显示了不同问题。开发执行先纵向列出任务、Agent 会话及产物，再展开逐条原始活动。运行观测侧栏平铺九个入口，任务、指标、证据分散于多个并列层级。交付页面的正式产物、哈希与验证信息同层展示。代码审计还确认三页各自初始化 Run，原生观测切换子视图时会重建 SSE，执行页每 1.5 秒轮询快照。 [R3 执行截图](R4-execution-ui/before-execution-1440x900.png) · [R3 观测截图](R4-execution-ui/before-observation-1440x900.png) · [R3 交付截图](R4-execution-ui/before-delivery-1440x900.png)

此次变更集中于第三部分的呈现、投影和实时同步。项目级导航、第一部分需求讨论、第二部分规划画布、现有审批、取消和恢复 API，以及已有交付技术栈沿用原实现。运行到交付的权威状态来自 SQLite 记录及既有 API。

## 参考研究

| 项目与参考位置 | 派生的设计 |
| --- | --- |
| OpenAI Codex 官方 Agent Loop 文章及 TUI 的 `history_cell` | 工具调用和结果保留关联，活动流按运行顺序组织。WorkFlow 用确定性事件摘要承接主要阅读流，并让原始回执按需展开。 [Codex Agent Loop](https://openai.com/index/unrolling-the-codex-agent-loop/) · [TUI 历史单元](https://github.com/openai/codex/tree/main/codex-rs/tui/src/history_cell) |
| Claude Code 官方公开云端工作流的 Work with sessions 与 Review changes | 持续保留当前会话身份，在可收起的辅助面板访问变更与证据。审批动作与对应输入、版本和证据就近呈现。 [Claude Code 云端工作流](https://code.claude.com/docs/en/claude-code-on-the-web) |
| OpenCode 终端文档及公开会话设计讨论 | 使用会话作为主要阅读空间，按需要打开工具输出与辅助信息。WorkFlow 按任务关联活动，并使用标准 `details` 展开细节。 [OpenCode TUI](https://opencode.ai/docs/cli/tui/) · [会话时线与源码位置](https://github.com/anomalyco/opencode/issues/57229) |
| Langfuse Tracing 快速开始、数据模型及调用类型演示 | 总览、真实时间区间、嵌套调用关系和具体证据逐步深入。只有已记录的 task、Agent 或 activity ID 用于建立关联。 [Langfuse 快速开始](https://langfuse.com/docs/observability/get-started) · [Trace 数据模型](https://langfuse.com/docs/observability/data-model) · [调用类型演示](https://langfuse.com/docs/observability/features/observation-types) · [Langfuse 源码仓库](https://github.com/langfuse/langfuse) |

## 页面布局与视觉

| 页面 | 基线布局 | R4 布局 |
| --- | --- | --- |
| 开发执行 | 独立的执行子导航，任务、会话、产物和活动从上至下 | 项目导航后直接进入执行页，顶部选择 Run 或新建运行，中央是 Agent 活动，右侧为可收起的工程任务。窄窗口按阅读顺序改为单列。 [R4 执行截图](R4-execution-ui/after-execution-1440x900.png) |
| 运行观测 | 总览、实时工作流、协作、事件和历史等入口并列 | 运行总览、任务时间线、调用追踪、运行证据置于首层。资源诊断、只读拓扑、历史回放、复盘、Run 历史和项目事件仍可进入。 [R4 观测截图](R4-execution-ui/after-observation-1440x900.png) · [时间线](R4-execution-ui/scenario-timeline.png) · [调用追踪](R4-execution-ui/scenario-trace.png) |
| 软件交付 | 交付状态与技术元数据先显示，再列文件和需求 | 先显示项目与实际包类型、验收状态和可下载产物。执行、验证、构建与产物、交付验收分别呈现。运行说明、详细路径、哈希和验证回执折叠保留。 [R4 交付截图](R4-execution-ui/after-delivery-1440x900.png) |

沿用项目外壳的深浅色主题、字体、按钮和焦点样式。通过标题、留白和细分割线组织页面。使用有限的成功、执行中、等待和失败颜色，并同时保留文字状态。JSON 和长路径使用可滚动或换行的详情视图。沿用原生选择器和折叠键盘交互，任务锚点打开相应任务并将焦点移到标题。

## 实时数据和证据

- 按项目保存同一个所选 Run，刷新和三个页面间切换时保留身份。各页面读取自身所需的权威数据。历史 E/F 运行仍走既有观测适配器，执行与交付说明所选记录与其原生列表的关系。
- 开发执行按 Run 和项目校验 SSE 信封和连续序号，拒收重复与错域记录。流失效后从最后接收的连续序号补读，界面用小批量合并事件。快照根据序号与控制修订防止旧响应覆盖新状态。活跃运行用低频快照作为故障补偿，已读完整终态的连接会关闭。
- 活动摘要从宿主事件映射。相邻且 `activity_id` 相同的开始和结果可以合成一行，展开后保留两条原始记录。默认收起检查点、内部同步和其他技术事件，仍可切换和查看原始 JSON。初始最多渲染 70 行，主动查看较早活动时再增加，浏览历史时保留位置，靠近底部才跟随新记录。
- 任务面板通过冻结 IR 的工作包、需求、任务、输入端口和验收契约关联执行记录。尝试和输出来自真实回执。具备明确工作包关系时按工作包分组，门禁作为实际节点陈列，历史任务缺少工作包映射时沿用其阶段。所有汇总由可见节点状态聚合。
- 观测原生流合并短时间内的信号，从观测 API 读取增量和快照。切换观测子视图继续使用已建立的运行订阅。只在对应视图需要时请求报告或证据。时间线的起止与并发位置使用任务真实时间戳，未记录结束的任务使用起点和文字。模型、工具和会话无法绑定到父会话时保留在已知任务层。
- 交付首页根据构建清单、验证回执、登记产物和验收记录展示各阶段。下载链接只从清单现有的产物 ID 生成，网站实际下载已做 HTTP 断言。正式清单未生成时展示后端状态，隐藏下载动作。

## 实际修改

| 文件 | 变更 |
| --- | --- |
| `frontend/src/execution/ExecutionWorkspace.tsx`、`RunActivity.tsx`、`RunControls.tsx` | 执行页与 Run 选择、事件缓存和重连、活动呈现及现有控制折叠。 |
| `frontend/src/execution/TaskInspector.tsx`、`ExecutionErrorCode.tsx`、`workflowOptions.ts` | 分离任务与会话辅助面板，复用状态和错误显示，接入任务投影。 |
| `frontend/src/execution/runEvents.ts`、`runSelection.ts` | 稳定快照接收、确定性活动配对和项目级 Run 选择。 |
| `frontend/src/observation/ObservationWorkspace.tsx`、`RunView.tsx`、`runModel.ts` | 观测信息层级和既有视图复用，调用追踪、真实时间线、指标与增量同步。 |
| `frontend/src/execution/DeliveryWorkspace.tsx` | 正式产物优先、来源及验证证据、已有下载和验收。 |
| `frontend/src/execution/execution.css`、`frontend/src/observation/observation.css` | 布局、响应式、视觉层级和溢出处理。 |
| `backend/execution/journal.py`、`frontend/tests/executionEvents.test.mjs` | 从已有绑定追加只读节点详情，增加事件成对及过期快照回归。 |

## 浏览器验收

在 Windows 上启动真实 FastAPI 应用和 Vite 生产构建，使用 Chrome 158 的独立测试配置。前后对照使用同一已验收的离线项目数据库副本和实际产物。其他场景使用复制的冻结项目、脚本模型和明确标记的浏览器压力夹具。运行、断线、构建、签收和下载均通过真实程序接口。截图为浏览器的实际渲染。

| 场景 | 浏览器结果与截图 |
| --- | --- |
| 窗口尺寸 | 执行、观测和交付在 1280×720、1440×900、1920×1080 及 850×630 检查横向溢出。 [1280×720](R4-execution-ui/after-execution-1280x720.png) · [1440×900](R4-execution-ui/after-execution-1440x900.png) · [1920×1080](R4-execution-ui/after-execution-1920x1080.png) · [850×630](R4-execution-ui/after-execution-850x630.png) |
| 未建立运行 | 新项目执行页显示空状态和新建入口。 [空状态](R4-execution-ui/scenario-empty.png) |
| 活跃运行和并行任务 | 同一冻结工作流的两个节点实际同时处于运行状态，暂停按钮可用。 [运行与并行](R4-execution-ui/scenario-live-parallel.png) |
| 等待审批、执行完成 | 到达构建审批后展示操作。通过浏览器批准，执行进入成功终态。 [等待审批](R4-execution-ui/scenario-approval.png) |
| 定向修复 | 在包含真实失败验证和修复的记录上查看修复活动，原始证据可展开。 [修复活动](R4-execution-ui/scenario-repair.png) |
| 交付成功 | 在浏览器验收已实际构建的清单。下载返回有效的非空交付包。 [交付界面](R4-execution-ui/after-delivery-1440x900.png) |
| 执行失败或尚无交付 | 脚本模型触发失败，执行页保留失败回执。交付显示尚无交付产物，并确认无下载入口。 [失败](R4-execution-ui/scenario-failed.png) · [未交付](R4-execution-ui/scenario-not-delivered.png) |
| 历史运行 | 历史 Run 在执行、观测、交付与页面刷新后保持相同 ID。 |
| 键盘操作 | 在 1280×720 下用键盘打开和收起任务面板、展开任务以及原始事件。 |
| SSE 断线与大量历史 | 浏览器断开网络时，隔离夹具通过事件账本增加 160 条带标记的活动。重连后检查最终序号、可见序号严格递增、默认窗口至多 70 行、主动加载更早活动和返回最新。阅读历史时再写入 160 条，浏览器验证滚动位置保持。 [重连和历史](R4-execution-ui/scenario-recovery-history.png) |
| 第一和第二部分 | 浏览器进入同一项目的需求讨论及任务规划，验证页面完成加载。需求签收、规划冻结和工作流评审由后端回归覆盖。 |

## 自动化测试

| 检查 | 实际结果 |
| --- | --- |
| 全量后端四分片，覆盖 `tests`、`backend/tests`、`observatory/prototype/tests`、`spec_handoff/tests` | 942 项通过，9 项跳过，331 个子测试通过。跳过项为 3 项需显式启用的在线评估、4 项模拟基准、2 项需要已运行 SE-lib 的检查。 |
| 前端 Node 测试 | 48 项通过。包括连续序号、跨 Run 拒收、过期快照和活动回执配对。 |
| TypeScript 与生产构建 | `tsc --noEmit` 和 Vite 生产构建通过。Vite 保留依赖指令及大体积分块警告。 |

首轮全量发现四项历史会话快照回归。旧绑定缺少节点定义，任务详情投影最初将节点数组视为必需字段。已改为在确有冻结节点定义时追加详情。受影响的完整分片复跑通过。

## 阶段验收与 R5 建议

| 阶段 | 状态 |
| --- | --- |
| R4.1 统一视觉 | 已完成。项目主题、控件、导航及响应式布局统一。 |
| R4.2 页面职责 | 已完成。共享 Run 选择，交付和观测保留独立的权威数据请求。 |
| R4.3 执行布局 | 已完成。中央活动与可收起任务面板。 |
| R4.4 活动映射 | 已完成。原生事件摘要、任务链接、按需回执和技术事件。 |
| R4.5 实时交互 | 已完成。浏览器验证断线补读、列表分页、终态及切换。 |
| R4.6 任务面板 | 部分完成。冻结工作包和阶段可显示，缺少工作包归属的历史门禁单独列出。 |
| R4.7 运行观测 | 已完成。总览、时间线、调用追踪和证据可用，旧记录按原适配器解释。 |
| R4.8 软件交付 | 已完成。隔离夹具完成实际验收并验证下载。 |
| R4.9 前端数据模型 | 部分完成。共享 Run、状态、时间和观测模型，原生 SSE 与旧观测 HTTP 适配仍分别维护。 |
| R4.10 代码质量 | 已完成。分离任务辅助面板和共享 Run 选择，保留现有观测组件。 |
| R4.11 浏览器验收 | 已完成离线浏览器场景。真实 DeepSeek 流和在线 E/F 观测服务缺少运行条件。 |

R5 可用已配置的 DeepSeek 和在线 SE-lib 重跑调用追踪、错误定位和历史回放。再以较长运行和多个项目验证浏览器内存、在途请求与键盘路径。对没有显式工作包归属的门禁可先核对契约能否稳定表达归属，然后补充可追溯测试。
