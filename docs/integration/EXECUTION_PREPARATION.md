# S3 到 S4 执行准备契约

新接入方可以读取 Engineering Plan Package 1.0 和包摘要，并使用当前版本门禁登记交接。以下保留执行准备 1.0 适配说明。 [工程规划交付包](ENGINEERING_PLAN_PACKAGE.md)

规划应用服务 `PlanningReview.preparation` 是当前单体内的来源端。HTTP 路由面向工作台和查看 JSON，执行应用调用内部服务。读取冻结的 `project_id`、`spec_revision_id`、`plan_revision_id`、规格与计划摘要、签收凭证及需求来源；任务沿用 SE-lib 的 `Task`。批次表示依赖层面的并行机会，工作区隔离与资源约束在 S4 判定。

| FlowStudio | wf-observability 对接需求 |
| --- | --- |
| `project_id`, `spec_revision_id`, `spec_hash`, `signoff` | SourceResolver 的项目与已签收规格校验，提供同进程来源、签收凭证及原始需求 |
| `plan_revision_id`, `plan_hash`, `derivation` | 对应冻结计划来源及任务依赖。S3 摘要覆盖规格 ID、规格摘要、候选正文、编排、确认假设与模式；旧上游导出包摘要独立计算，不直接借用字段值 |
| `tasks[].task_id`, `description`, `acceptance_criteria`, `inputs` | 对应 AgentRequest 的任务身份、目标、验收与输入。任务输入引用冻结需求或前置任务产物，由执行侧解析已产出的证据 |
| `tasks[].dependencies`, `deliverables`, `source_requirement_ids`, `assigned_role` | 依赖图、预期结果、可追溯引用与建议角色。执行侧从受控工作流配置解析实际执行器 |
| `execution_binding: null` | S4 校验可信仓库、基础提交、目标、执行器及配置版本，创建具有独立摘要的 ExecutionBinding。工作区读写范围、注册检查列表和预算在执行域授权 |

`prototype/wf_observe/execution/sources.py` 当前通过阶段来源适配器取规格和计划，`execution/service.py` 调用来源、调度器和工作区，`engineering_agent/contracts.py` 的 AgentRequest 包含仓库、提交、路径权限、检查和输出目录。S4 替换当前跨应用 HTTP 来源，继续验证任务约束。上游 `contracts/run-event.schema.json` 与 `run-snapshot.schema.json` 描述运行期契约，当前接口仅发出 S2 规划准备事件。

`PREVIEW_ONLY` 表示 TEST、过期、被替代或项目已归档。当前 REAL 计划可得到 `AWAITING_EXECUTION_MODULE`。S4 开始实际运行前应再次读取并验证模式、规格与计划头、绑定输入和权限。规划输入与角色仅作为业务数据。准备接口只登记准备事件。S4.1 在同一进程按冻结源单独建立执行绑定和 Run，准备响应仍沿用历史状态与空 `execution_binding` 字段。见 [执行验证入口](S4_1_REPORT.md)。

[Schema](../../tech/artifacts/schema/execution-preparation.schema.json) · [学生选课 TEST API 实测样例](../../tech/artifacts/examples/execution-preparation.test.json)。
