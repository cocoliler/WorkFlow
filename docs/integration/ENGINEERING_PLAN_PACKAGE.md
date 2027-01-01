# Engineering Plan Package 1.0

在任务规划工作台选择冻结计划，展开「工程规划交付包」即可查看版本、摘要和交接状态，并下载完整 JSON。交付包由已签收规格、冻结任务和服务端工作流投影组合。工作流画布的布局、工作流草稿和显示名称独立于交付包。

## 读取与登记

| 接口 | 用途 |
| --- | --- |
| `GET /api/v1/projects/{project_id}/planning-plans/{plan_id}/engineering-plan-package` | 读取交付包、当前交接状态和已登记标记。传 `download=true` 可下载相同 JSON。 |
| `POST /api/v1/projects/{project_id}/planning-plans/{plan_id}/engineering-plan-package` | 提交 `expected_package_hash`，复核来源和版本后登记交接 |
| `GET/POST /api/v1/projects/{project_id}/planning-plans/{plan_id}/execution-preparation` | 保留执行准备 1.0 的字段、状态和事件，供已有集成使用 |

新接口在服务的 `/openapi.json` 中声明 `EngineeringPlanPackage` 与 `RegisterPackage`。同进程执行应用也可以使用 `app.state.engineering_plan_packages.get(project_id, plan_id, request_id)`，并在登记时传入 `expected_hash`。

`package_hash` 为 `content` 的 SHA-256。散列输入使用 UTF-8 JSON，按对象键排序，紧凑分隔，保留 Unicode 字符与数组顺序。项目、签收及计划版本都参与散列。`handoff` 是每次读取时评估的状态，布局调整、版本过期和交接登记均无需重写原始冻结事实。

## 包内契约

| 字段 | 下游使用方式 |
| --- | --- |
| `source_spec` | 已签收正文、规格版本及摘要、签收凭证、交接包标识、设计摘要与需求来源。规格输入和 JSON Pointer 从此解析。 |
| `frozen_plan` | 项目内冻结计划版本、摘要、运行来源、模式以及增量基准和差异审核摘要。 |
| `blueprint`、`modules` | 分阶段骨架的项目理解、集成及交付策略、里程碑和工作包。模块列出真实任务 ID、设计模块、接口与局部约束。轻量计划沿用有签收依据的模块和原任务 DAG。 |
| `engineering_contract` | 分阶段真实计划在任务规划前冻结的统一工程契约：数据库数据模型与归属模块、HTTP API、业务状态枚举、模块接口（导出符号与依赖）及时间格式等约定。内容摘要覆盖契约定义全文；宿主保存完整契约并拒绝重复建表、重复实现其他模块导出符号或使用错误时间格式的产物。规划模块材料与执行节点提示词只注入按工作包裁剪的契约切片（本包数据/接口/枚举、直接上游接口摘要、全局约定与全部导出符号），详见[上下文管理效率专项](../reports/context-management-efficiency.md)。 |
| `tasks`、`derivation` | 原任务契约、已验证的控制依赖、真实产物引用、拓扑顺序和可并行批次。执行侧用任务验收条件核对结果，用交付物 ID 关联证据。 |
| `planning_constraints`、`implementation_constraints`、`work_package_artifacts` | 规划补充约束、按任务登记的实施约束，以及工作包、里程碑所引用的真实生产任务和产物 ID。 |
| `engineering_workflow` | 由冻结任务生成的分层工程定义与内容摘要。工作包概览边的精确展开保留在 `execution_policy.boundary_edges`。 |
| `runtime_workflows`、`runtime_design_issues` | 按签收业务流程列出可选运行期定义。有效声明带独立摘要，缺少声明和无效声明均保留状态，运行期节点通过步骤及需求追溯。 |
| `capability_requirements` | 工程能力按任务类别及阶段提取，运行期资源需求附流程 ID、节点 ID 和抽象资源引用。执行侧将这些能力绑定到自己的执行器、资源和权限配置。 |
| `validation`、`confirmed_assumption_ids` | 四层校验及已确认的假设 ID。验收原文在任务及签收需求中，分阶段计划还提供验证里程碑。 |

## 版本门禁

- `AWAITING_EXECUTION_BINDING` 表示项目处于有效状态，来源规格和同模式计划均为当前版本，任务及工程投影校验通过。提交匹配摘要后登记一次 `planning.package_prepared` 事件。同一项目、计划和摘要的并发重试共享登记结果。
- `PREVIEW_ONLY` 保留 TEST、过期、被替代、归档项目的交付包供阅读。`BLOCKED` 表示当前计划缺少完整工程投影或存在其他阻断诊断。这两种状态的登记请求均返回 HTTP 409。
- `execution_ready` 保持 `false`，`execution_binding` 保持 `null`。第三部分开始运行前复核最新版本与包摘要，并完成仓库、工作区、能力、资源及验收证据的绑定。可选运行期工作流继续由应用部署侧解析。
