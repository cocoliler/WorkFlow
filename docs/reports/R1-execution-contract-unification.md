# WorkFlow R1 工程规划与原生执行契约统一

## 审计基线

本地 `integration/r1` 从 R0 合并提交 `459ab37` 建立。R0 的两个父提交是 `ba6800e`（规划交付包）与 `342a4d7`（S4 原生执行）。开始时工作区干净。

R0 的规划侧已经通过 `EngineeringPlanPackages` 发布摘要、验证层和登记状态，通过 `compile_frozen_plan` 投影冻结任务，通过 `runtime_workflow` 解析签收的应用运行期声明。执行侧当时直接读取 `PlanningReview.preparation`，用 `compile_ir` 生成扁平 DAG，或用 `compile_workflow` 把 S4 的显式阶段和关卡叠加到该 DAG。运行账本持有冻结绑定 JSON，并在启动、调度和状态转换时校验冻结版本。规划页面的包摘要和执行页面的来源在 R0 彼此独立。

## 字段映射矩阵

| 工程规划交付包字段 | 分类 | 执行映射与校验 |
| --- | --- | --- |
| `package_hash`、`content.schema_version` | 执行身份 | 校验规范化内容摘要和版本 `1.0`。固化为 IR `source.package_hash` 和 `source.package_schema_version`。新运行重新读取并比较包摘要。 |
| `project_id`、`source_spec.revision_id`、`source_spec.content_hash`、`frozen_plan.revision_id`、`frozen_plan.content_hash`、`frozen_plan.origin_mode` | 直接复用与门禁 | 按项目联查签收规格、冻结版本和计划引用，核对真实内容摘要与当前 REAL 版本。在 IR 的 `source` 保留项目、版本和 SHA-256。 |
| `source_spec.signoff`、`bundle_id`、`engineering_context_hash`、`design_package_hash` | 签收证据与追溯 | 复用签收、工程门禁和交接凭证读取逻辑。绑定保存草稿、评审、签收时间及摘要字段。其余来源细节由包摘要追溯。 |
| `source_spec.content`、`requirement_sources` | 冻结事实与工程约束 | 以需求 ID 校验来源集合及规格输入。Agent 按任务引用接收需求正文，接收项目摘要与签收技术、开发和交付约束。 |
| `frozen_plan.revision`、`run_id`、`frozen_at`、`parent_plan_id`、`incremental_review` | 展示与审核追溯 | 冻结版本用于工作区选取。规划侧核对增量差异审核。这些字段可通过包摘要查阅。 |
| `tasks[].task_id`、`name`、`description`、`source_requirement_ids`、`acceptance_criteria` | 稳定执行单元 | 保留任务身份、目标、需求 ID 和验收原文。兼容图可有不同执行节点 ID，仍保留唯一 `source_task_id`。 |
| `tasks[].inputs`、`deliverables` | 数据与产物约束 | 规格输入映射到需求 ID。产物输入映射到已完成前驱的任务与产物端口。校验引用和环，同任务内输出 ID 唯一。保留输出说明及相关生产任务的接口。 |
| `tasks[].dependencies`、`derivation.edges` | 调度控制边 | 冻结任务的依赖是权威。派生边、工程图及跨工作包边必须等价。运行图保留真实任务关系，分层图可用两个独立工作区并行调度。 |
| `tasks[].stage`、`derivation.execution_stages`、`parallel_batches`、`ordered_task_ids`、`input_hash` | 分组与追溯 | 阶段名用于分组。派生批次描述可并行性，调度实时依据控制边、产物就绪和原生并发上限。显示顺序没有调度权限。 |
| `tasks[].assigned_role`、`category`、`priority`、`rationale`、`estimated_effort` | 能力提示及展示 | 分类经规划侧生成能力需求。角色、优先级、理由和估算不授予执行器或工具权限。 |
| `blueprint`、`modules[]` | 工作包及设计来源 | 工作包与 Subflow 不生成额外执行节点。保留任务归属、设计模块 ID、接口和局部约束。里程碑引用须落在已声明产物上。策略和风险仍保留在交付包中。 |
| `work_package_artifacts`、`modules[].inputs`、`modules[].outputs` | 工件来源及验收锚点 | 校验工作包产物有唯一生产任务、实际交付物和可解析引用。运行数据依赖从冻结任务输入恢复，工作包概览边不额外串行化。 |
| `planning_constraints`、`implementation_constraints`、`confirmed_assumption_ids`、`tasks[].assumptions` | 强制约束 | 核对假设 ID 集合，保留当前任务的确认假设、全局规划约束、任务实施约束及相关模块接口。 |
| `engineering_workflow.definition`、`content_hash`、`execution_policy.boundary_edges` | 确定性转换与交叉校验 | 验证类型、版本来源、图摘要、节点、数据端口、工作包别名和真实边集合。投影摘要写入 IR。调度以经交叉校验的任务图为准。布局和草稿不参与。 |
| `runtime_workflows`、`runtime_design_issues`、`capability_requirements.runtime` | 应用设计、追溯及诊断 | 留在规划包中，编译器不把应用的模型、检索、HTTP 等声明解析为宿主资源或调度节点。 |
| `capability_requirements.engineering` | 逐任务能力约束 | 实现任务使用已登记原生 Python/JSON 源码产物执行器。设计、评审、验证、集成、文档、打包、发布和未分类任务缺少可由当前冻结任务安全推导的独立配置，真实绑定逐任务阻断。S4 已有评审、验证、审批、构建和交付继续由显式兼容配置承载。 |
| `validation.version`、`layers`、`handoff.status`、`reasons` | 版本与质量门禁 | 沿用四层校验与包读取门禁。TEST、过期、被替代、归档及阻断包不能创建执行绑定。 |
| `handoff.registered`、`execution_ready`、`execution_binding`、`execution_preparation_path` | 交接登记及历史读取 | 包登记仍是规划侧事件。执行兼容性接口按源包摘要查询已有绑定。旧 `execution-preparation` 继续作为历史读取契约。 |

## 规划到执行链路及事务边界

1. 冻结计划后从规划工作台打开交付包，选择「进入开发执行」。链接携带冻结计划 ID。执行页面显示计划版本、工作包及任务数、交接和绑定状态、真实执行能力阻断，并使用既有的模型及验证授权控件。
2. `POST /execution-bindings` 始终由服务端交付包服务读取和验证输入。前端提交 `expected_package_hash` 以拒绝陈旧页面的意图。为了兼容现有程序客户端，允许省略该字段，此时仍由服务端读取、计算并冻结来源摘要。调用者提交的 JSON 无法替代任务来源。
3. `compile_package` 将权威冻结任务转换成内部 `execution-ir/v1`，复用旧任务编译、显式阶段和关卡编译以及现存的资源校验。显式兼容 JSON 仍可配置原有关卡、评审和交付功能，必须覆盖全部冻结任务，校验控制前驱与数据输入，并服从模型、工具和权限限制。
4. 交付包读取与登记沿用规划服务的冻结内容重读与并发门禁。登记以项目、版本和包摘要查询幂等事件。绑定在独立写事务中重验当前签收与冻结状态，并按项目、计划、IR 摘要和配置摘要复用同一绑定。运行开始再次读取交付包，在入队事务内重验版本。登记和绑定各自提交，登记事件不会创建执行权限。
5. 运行使用已保存的 IR 与配置。原生循环按任务接收目标、所需需求、上下游接口、产物、工作区权限和实际会话预算，委派沿用现有的需求与输入过滤。历史版本不会读取新草稿，既有运行在安全停点继续核对当前签收规格和冻结计划。

## 修改文件与复用

| 文件 | 变更或保留 |
| --- | --- |
| `backend/execution/compiler.py` | 增加统一包编译入口及能力、任务、产物和边界验证。复用 `compile_ir`、规划图投影与 S4 显式编译。 |
| `backend/execution/service.py`、`api.py`、`backend/main.py` | 注入现有交付包服务，添加兼容性读取、绑定摘要检查和启动版本门禁。复用现有绑定、幂等、运行状态机及资源配置。 |
| `backend/execution/graph_runner.py`、`real_runtime.py` | 分层包沿用 S4 两节点并发和隔离目录。单层默认编排沿用原串行工作区，已有显式流程保留原隔离与并行。传入任务范围内的约束、接口和真实预算。 |
| `frontend/src/planning/EngineeringPackagePanel.tsx`、`frontend/src/execution/ExecutionWorkspace.tsx` | 从规划包进入指定计划的执行页面，展示阻断和绑定状态。普通流程无需粘贴工作流 JSON。 |
| `tests/test_engineering_plan_package.py`、`tests/test_native_execution.py` | 新增摘要、确定性、真实边界、模拟/真实能力区分及应用运行期隔离验证。旧准备端点继续提供兼容数据。 |

## SQLite 与历史兼容

现有 `execution_bindings.binding_json` 承载新增来源字段及任务上下文。沿用 IR 和配置摘要、SQLite 迁移及现有索引，未引入数据重写。S4.1 历史测试库在 R1 下连续重启两次，确认绑定 JSON、事件正文、旧运行和产物路径未变，可读取观测、下载并核验产物。已有运行沿用其旧 IR。无包来源的历史绑定不能创建新运行。已存在的幂等请求仍可读取原运行。

## 验收记录

| 检查 | 实际结果 |
| --- | --- |
| 后端全量最终版 | 923 通过、9 跳过，另有 331 个子测试通过，退出 0。命令为 `python -B -m pytest -q -rs --tb=short tests backend/tests spec_handoff/tests observatory/prototype/tests`，使用独立临时数据库。 |
| 执行与契约回归 | 在最终修复后独立复跑交付包、委派、真实模式 API、Python Web 交付共 22 项，全部通过。 |
| 历史样例库 | S4.1 数据库连续两次重启通过，`quick_check` 与 `foreign_key_check` 通过。绑定和事件保持原始存储内容，兼容读取与下载通过。 |
| 前端 | 46 项测试通过。TypeScript 检查和 Vite 生产构建通过。Vite 报告既有 bundle 体积与模块指令提示。 |
| 浏览器 | 使用内置浏览器和离线待办临时数据。打开冻结 v1 的工程规划交付包，经链接进入同一计划的开发执行，使用本机验证启动运行。运行历史显示验证通过并显示验证产物。 |
| 真实 DeepSeek | 未运行在线模型。本地 Python Web 验收使用测试模型响应，实际执行已有源码检查、审批、打包、ZIP 校验和验收链路。 |

后端早期整轮记录为 911 通过、12 失败、9 跳过，随后一轮为 921 通过、2 失败、9 跳过。调整模型请求中的预算字段以序列化实际会话限额，并恢复单层默认编排的委派目录兼容后，最终整轮通过。条件跳过包括显式开启的在线模型、模拟基准和需要独立部署 SE-lib 的联调。

## 任务状态

| 专项 | 状态与证据 |
| --- | --- |
| R1.1 契约审计 | 已完成。记录 R0 双方来源、字段矩阵、权威关系和兼容路径。 |
| R1.2 唯一正式输入 | 已完成。绑定与入队读取服务端交付包，测试拒绝摘要错误、跨项目、TEST 和过期来源。 |
| R1.3 确定性编译 | 已完成。对同一交付包比较 IR 对象与摘要。复用缺失输入、重复身份与控制环校验。 |
| R1.4 分层工作流 | 已完成。合成工作包用例核对真实任务边及跨任务产物，并实际启动原生本机验证。篡改边界后，即使重算两个摘要也会被阻断。 |
| R1.5 运行期隔离 | 已完成。签收 RAG 用例的 LLM 与知识库声明留在交付包，工程 IR 只含工程任务与既有原生资源。 |
| R1.6 能力解析 | 已完成。当前有可靠映射的实现任务可执行，其他能力给出明确拒绝。保留现有配置承载的评审、验证、审批和交付节点。 |
| R1.7 绑定与追溯 | 已完成。绑定保存包摘要、图摘要、版本身份、工作包来源和配置摘要，重新绑定与历史读取有独立门禁。 |
| R1.8 任务上下文 | 已完成。上下文按冻结任务、相关工作包与输入产物提取。实际工具、路径及预算由原生执行器约束。 |
| R1.9 前端衔接 | 已完成。复用既有两个工作区，提交当前包摘要并显示兼容性检查。 |
| R1.10 验收 | 已完成。最终后端全量及前端构建通过。旧库、离线 Python Web 交付和浏览器链路有单独证据。在线 DeepSeek 未执行。 |

## 能力限制与 R2 建议

- 已有 DeepSeek 执行每个绑定最多四个模型节点。分层调度上限仍为两个并行节点。超出限额或缺少可靠能力配置的方案显示阻断。
- 规划包当前缺少可安全自动授权评审器、验收命令、构建目标及交付资源的结构化配置。R1 保留受校验的 S4 可选配置，正式工程图的所有任务保持受上游冻结合同约束。
- R2 可在现有运行内核上重点加固暂停、恢复和断线时的账本与执行证据核验，增加实际模型输入占用、工具失败和委派上下文的可观测性，并用带超限和失败恢复的真实小项目验证稳定性。
