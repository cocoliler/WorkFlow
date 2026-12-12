# 模块迁移矩阵

A = muti-agent-discussion，B = SE-lib，C = wf-observability。路径均相对于各源仓固定提交。迁移方式表示后续决策。测试编号见 [REGRESSION_PLAN](REGRESSION_PLAN.md)。

| 来源与原始路径 | 当前职责 | 目标与方式 | 依赖和潜在冲突 | 回归 |
|---|---|---|---|---|
| A frontend/src/Workbench.tsx | 会话根容器，交互、刷新、主题、阅读与规格面板协调 | DiscussionWorkspace，适配注入路由与项目 | discussions.ts、localStorage；浏览器项目 ID 和主题所有权 | F01 F02 |
| A frontend/src/DiscussionSidebar.tsx | 会话、团队、检索、折叠、移动抽屉 | 讨论工作区，直接复用 UI，适配项目过滤 | sidebarModel、历史组件；全局查找及同名项目 | F01 F02 |
| A frontend/src/AgentComposer.tsx | @ 角色提示、键盘操作、定向交互提交 | 直接复用 | 角色、输入选择、焦点；导航热键冲突 | D01 F01 |
| A frontend/src/DiscussionCards.tsx | 发言、决策、摘要、过程和产物卡片 | 直接复用 | discussionTimeline；工程事件须适配展示，不映射为讨论发言 | F01 E02 |
| A frontend/src/DiscussionSpec.tsx | 规格、历史、评审、版本定位、签收与导出 | 适配交付入口，保留面板逻辑 | 规格和评审版本；候选不能进入规划 | D02 H01 F02 |
| A frontend/src/visualHierarchy.css、workbench.css、style.css | 主视觉、布局与基础样式 | 保留主视觉，AppShell 映射主题 | CSS cascade；B 的 body 和全局控件 | F01 F03 |
| A backend/discussions/application.py、routes.py、repository.py、schema.sql、codec.py | 协调讨论命令、HTTP、快照、CAS、幂等、迁移 | 复用服务及 repository，适配统一数据库和项目授权 | 标准库 SQLite 与 SQLAlchemy，启动恢复和事务所有者 | D01 D02 S01 S02 |
| A backend/discussions/agent_execution.py、directed.py、change_execution.py、spec_patch.py、gap_service.py | 角色执行及租约，定向交互、增量修订与质量缺口 | 直接复用域逻辑 | roles、engine、repository；输入版本和冻结候选 | D01 D02 S02 |
| A backend/discussions/engineering_port.py、engineering_handoff.py、observation_store.py、execution_feedback.py | 进程内工程端口、bundle、观察关联与反馈 | 适配 B 和 C 端口，复用门禁、回执和校验 | HTTP 兼容提交、运行观察序号、证据和授权 | H01 E02 E03 |
| A backend/roles/{contracts,prompt_builder,runner,provider,simulation,telemetry}.py | 专业角色输出、提示词、执行与模型用量 | 直接复用语义，适配配置/传输端口 | async httpx、角色预算；与 PM/工具调用形态不同 | D01 L01 |
| A backend/initial_drafts/{generation,collaboration,clarification,delivery,validation}.py | 初稿与澄清、草稿协作、冻结投递前检查 | 直接复用 | 草稿/候选 schema，角色调用与上下文 | D01 D02 |
| A discussion_orchestration/{engine,state_machine,review_validation,scoring}.py | 讨论状态机、轮次、独立评审、收敛和评分 | 直接复用 | 角色输出、会话模型；B 和 C 不写讨论状态 | D01 D02 |
| A spec_handoff/{schema,signoff,export,handoff}.py | 校验、签收、稳定序列化、版本投递回执 | 直接复用核心，适配进程内投递；HTTP 仅兼容 | B checksum、expected_revision、同体重传 | H01 H02 |
| B frontend/src/canvas.tsx | XYFlow 任务和备注、交互、视口 | 直接复用组件，适配路由和选择状态 | XYFlow、layout、plan；防样式外溢与历史写入 | F03 P02 |
| B frontend/src/canvas-tools.ts | 布局与 PNG 导出 | 直接复用 | XYFlow 节点及浏览器画布；布局不参与计划摘要 | F03 |
| B frontend/src/plan.ts、api/generated/contracts.ts、api/client.ts | 本地草稿校验、编辑、前后端类型和请求 | 复用草稿函数，适配统一 API 生成与错误 | 客户端推导与服务端结果可能漂移 | H02 P01 |
| B frontend/src/workspace-panels.tsx | 导入预览、批次面板、任务定位 | 直接复用组件 | 导入与签收权限，任务/图选择同步 | F03 P02 |
| B frontend/src/main.tsx、storage.ts、backend-panel.tsx | 独立前端壳、双工作区和浏览器项目/快照 | 适配选取功能，独立壳与第二项目源退役 | 导入旧本地草稿；服务器项目优先 | F02 F03 S01 |
| B backend/flowstudio_pm/{planner,parser,prompt,budget,ports}.py、providers/ | 提案、结构校验、预算和通过 Fixture/DeepSeek 生成 | 复用 PM Agent，适配共享配置与模型端口 | Pydantic contracts、修复次数、模型用量 | P01 L01 |
| B backend/flowstudio_orchestration/{engine,graph,rules,issues}.py | 确定性图派生与诊断 | 直接复用 | task/spec 契约；C 执行按冻结图 | P01 E01 |
| B backend/app/application/{planning,queue,plan_service}.py | 规划生命周期、有界队列、校验保存和版本化 | 适配挂载，直接复用规划与保存规则 | 事务、队列恢复、关闭生命周期、hash | P01 P02 S02 |
| B backend/app/persistence/{db,lock,recovery,repos,schema,tables}.py、backend/app/api/、tech/flowstudio_contracts/ | 项目、规格、计划、布局、恢复、API 和跨模块 DTO | 适配统一迁移与项目；重用 B DTO 和数据库服务 | A raw SQL 与 B Alembic；锁、同名 API、版本与错误信封 | H01 H02 S01 S02 |
| C prototype/wf_observe/engineering_agent/{runtime,session,contracts,provider,transport_worker}.py | 原生工具调用循环、上下文、预算、取消、结果协议 | 复用循环，适配 Attempt 接线和事件投影 | Native tool calls 与 A/B completion；CLI 目前独立 | L01 E01 R01 |
| C prototype/wf_observe/engineering_agent/{project,tools,checks,cases}.py | 受控文件权限、工具、独立 Docker 检查、样例 | 复用执行边界；样例保留测试 | 可信 target、路径范围、固定镜像、环境前置 | E01 R01 |
| C prototype/wf_observe/execution/{service,scheduler,sources}.py | Run 生命周期、就绪与预算、跨仓读取和冻结校验 | 复用调度；适配同进程读取和 native handler | 保留 Mock/REAL 标记、审批、绑定与恢复约束 | E01 E02 S02 |
| C prototype/wf_observe/execution/{journal,artifacts,workspace,coding_adapter}.py | SQLite 账本、回执、产物登记、worktree 与既有 Codex 适配 | 适配统一库，复用工作区及发布规则；既有适配保留兼容 | 事件批次一致性、写者锁、文件发布和进程取消 | E01 E02 R01 |
| C prototype/wf_observe/{event_log,reducer,runtime}.py | 事件验证、归约、回放和报告，以及模拟存储/模拟调度 | 直接复用归约与报告；JSONL/SimulationManager 留作测试与演示 | 事件版本、有序 seq、终态与未知类型 | E02 |
| C prototype/wf_observe/server.py、prototype/web/ | 原型 REST/SSE、下载、本地 demo UI | 适配 FastAPI 路由与统一前端；独立运行壳退役 | SSE 游标、错误、下载鉴权、服务器本地模式 | F02 E02 |
| C contracts/、docs/main-control/ | Schema、示例、集成验收与分工 | 复用固定样例和验收场景，适配统一契约 | 旧跨仓 URL、事件扩展、真实交付待验证 | H02 E02 R01 |

## S3.1 SE-lib 精确映射

SE-lib 的固定 SHA、逐文件迁移路径和回归边界见 [SE-lib 逐文件矩阵](SE_LIB_MIGRATION_MATRIX.md)。本阶段已迁入规格模型及其两个依赖，其他规划代码按表中计划接入。


## S3.3 实际落点

| 源路径 | 目标与处理 | 回归 |
| --- | --- | --- |
| SE-lib `backend/flowstudio_pm/*`、`backend/app/application/planning.py`、`queue.py` | 延用 S3.2 `backend/planning/pm` 与 `service.py`，扩展补充规划约束。遵循原 Provider、预算、结构与队列边界 | PM 核心、无效输出、超时、取消、重启 |
| SE-lib `backend/flowstudio_orchestration/{engine,graph,rules,issues}.py` | 直接沿用主工程中已迁入的确定性核心。人工修改的覆盖门禁由应用服务补充 | 迁入 53 个上游断言，覆盖排序、批次和校验 |
| SE-lib `backend/app/application/plan_service.py`、`app/persistence`、`app/api/{orchestrations,plans}.py` | 适配版本、原子落库、并发校验思路至 `backend/planning/{review,review_api,repository}.py` 和 `schema_v2.sql`。目标库沿用 S2 表所有权 | 旧库升级、草稿 CAS、不可变计划、影响分析 |
| SE-lib `frontend/src/{canvas.tsx,canvas-tools.ts,layout.ts,plan.ts}` | 适配至 `frontend/src/planning`，复用 XYFlow、布局层级、节点交互及导出。沿用主应用 InspectorPanel 与主题 | 浏览器与构建验证 |
| SE-lib `frontend/src/{forms.tsx,storage.ts,workspace-panels.tsx,api/}` | 复用交互概念和契约字段。项目、API、时序和存储沿用主工程，画布视图以服务端记录为准 | 同项目来源、刷新和跨项目隔离 |
| wf-observability `prototype/wf_observe/execution/sources.py`、`engineering_agent/contracts.py`、`contracts/`、`docs/main-control/` | 本阶段完成源解析与授权边界映射。执行适配接线留给 S4 | 输出通过 JSON Schema 检查，TEST 为 PREVIEW_ONLY |


## S3-R2 恢复专业布局

| 来源 | 实际复用与适配 |
| --- | --- |
| muti-agent-discussion `WorkBench`、`DiscussionSidebar`、`LocalDiscussionHistory`、`DiscussionSpec` | 沿用主工程同源实现与样式。把项目级导航移到外层，将讨论历史及会话恢复限定到 Project |
| SE-lib `main.tsx` 的 WorkspaceColumns、规划主体与任务表格 | 直接复用栏位结构、类名、折叠和表格结构，并挂载 S3 协作式后端数据 |
| SE-lib `forms.tsx`、`workspace-panels.tsx` | 迁入 Field、Lines、Issues、SpecEditor、TaskEditor、TaskOption、TaskNavigator、BatchPanel。签收规格只读，高级字段采用结构化输入 |
| SE-lib `canvas.tsx`、`canvas-tools.ts`、`layout.ts` | 沿用 S3 已适配的画布和布局算法，恢复 SE-lib CSS 与布局比例。保存交由 S3 布局 CAS |
| SE-lib `backend-panel.tsx`、`api/client.ts`、生成的 DTO 与 `storage.ts` | 复用专业侧栏的位置、操作分组与字段语义。后端请求通过统一 API 客户端，规格、候选、冻结版本和布局来自 WorkFlow |
| wf-observability `prototype/web`、`execution`、`contracts` | 独立观测路由已留出，后续接入真实运行状态、时间线和回放 |

[完整审计与证据](PROJECT_WORKSPACE_REDESIGN.md)
