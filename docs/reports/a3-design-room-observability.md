# A3 Design Room 可观测适配与 E/F 交接

## 源码审计

Design Room 默认分支为 b4d2b33，本次基于含 A1、A2 的实际工作区。SE-lib 接收端核对到默认分支 1ff5a3b4。相邻 AgentWorkflow 有自己的严格 WorkflowEvent 和检查点协议，目前没有证据表明它是 Workstream E 已发布的跨作业契约。A3 使用可替换的生产者契约 design-room.observation/v1。

| 事实源 | 记录时机、身份和边界 |
| --- | --- |
| discussion_sessions | 会话 UUID。引擎全量快照经 state_version CAS 提交。A3 比较相邻已提交快照，记录真实状态、任务、问题和评分变化。 |
| discussion_messages | 同事务按会话与消息序号追加，记录角色、时间、来源和任务。A3 保留引用，详情走原消息接口。 |
| discussion_events | 自增主键。业务动作提交，以及 A2 工程包和交接结果的审计。动作存在不足以证明任务成功。 |
| discussion_runs | 管理会话级队列、generation、租约与接管。由调度器控制，服务于执行恢复。 |
| discussion_milestones | 会话、阶段与对象组成主键。记录输入、初稿提交或可见、候选冻结、评审及尝试高水位。 |
| role_attempts | 自增 id，并以会话、逻辑任务和尝试号唯一定位。启动与完成分别写入，结果状态受提交、接管和版本变化影响。 |
| adaptive_drafts 与预算表 | 按会话、任务和快照持久化初稿阶段检查点及预算记账。初稿尝试可聚合多个模型请求。 |
| draft_revisions、review_results | 候选和评审各使用稳定 ID，在业务事务中持久化。需求来源、草稿父版本和评审 ID 用于追溯。 |
| spec_handoffs、spec_handoff_versions | 最新回执与按会话、草稿键保存的签收历史。签收和业务状态一起提交。 |
| change_requests、impact_reports、spec_patches | 各有稳定 ID 和基线。补丁应用与新版同事务，预览与结果分别可读。 |
| change_executions、spec_gap_reports | 变更执行图保留任务和预算；缺口报告按报告 ID 追加并绑定版本和内容。 |
| A2 工程交接表 | 包、提交和回执各有版本和身份。观测使用已有工程事件和同版回执，历史包继续引用冻结正文。 |

DiscussionActivity 和 discussionTimeline 消费原有分页执行记录及消息。原 SSE 负责刷新提示，重连后页面重新读取事实。A3 的投递游标独立于刷新频次。

## 研究与实现选择

- OpenTelemetry 的 Span Event 和 Span Link 区分调用生命周期与跨运行关系。本地使用稳定 Trace、任务、尝试和调用引用，按已有事实形成边，跨运行复用采用产物引用。 [Tracing API](https://opentelemetry.io/docs/specs/otel/trace/api/)
- Langfuse 将 generation、event、调用层级和实际用量分别记录。A3 单独观测物理请求，费用版本与缺失覆盖独立保留。 [Observations 和 traces](https://langfuse.com/docs/observability/data-model)
- Phoenix 按 Span 组织 LLM 调用和诊断。A3 默认提供诊断类别及业务引用，详细内容可从原资源 API 获取。 [What are traces](https://arize.com/docs/phoenix/tracing/concepts-tracing/what-are-traces)
- CloudEvents 的来源、稳定 ID 和版本适合重放和去重。A3 借用字段语义，并显式区分发生时间和记录时间。 [CloudEvents 规范](https://github.com/cloudevents/spec/blob/main/cloudevents/spec.md)
- LangGraph 的检查点让已持久化状态可以继续，而中断前的请求可能仍有未知结果。A3 继续使用现有检查点和租约，保留已有证据能支持的边。 [Persistence](https://docs.langchain.com/oss/python/langgraph/persistence)
- GitHub Actions 用运行、任务和产物版本组织日志和结果。A3 将尝试、签收版及真实 SE-lib 回执关联，继续采用本地 SQLite，不引入排队中间件或中央观测服务。 [运行日志](https://docs.github.com/en/actions/how-tos/monitor-workflows/use-workflow-run-logs) · [产物共享](https://docs.github.com/en/actions/how-tos/writing-workflows/choosing-what-your-workflow-does/storing-and-sharing-data-from-a-workflow)

## 运行上下文与增量输出

本地 project_id 和 discussion_id 仍由 Design Room 管理。调用方提交 global_project_id 和 workflow_run_id。execution 从绑定后的高水位开始归集真实执行，一个讨论一次有一个活动执行，关闭后可以再绑定。开始于旧区间的模型或 Agent 尝试，其迟到结果仍可在本地流查看，后续运行的过滤流不会认领。artifact_reference 可以让同一签收版本被多个运行引用，引用本身没有新增模型用量。

observation_events 是同库的追加投递索引。业务触发器随原事务提交，事件 ID 从讨论和事实键派生，sequence 是持久化投递顺序。外部模型开始与结果分别提交，观测写入失败会记录短诊断并继续原调用。进程中断后没有结果的请求保持未知；若仅结果写入成功，可作为孤立结果在本地流读取。业务恢复继续使用原租约和尝试台账。

首次启用时只补录有持久事实支撑的历史事件，明确标记 historical。早期没有记录的状态转换和物理请求保留缺失。消费者首次省略游标，后续传回 next_cursor，每页 1–200 条。游标限定讨论、事件或 Trace 视图及可选运行，空页保留原游标。重复拉取按来源和事件 ID 去重。历史迁移数据可按 occurred_at 展示，投递顺序用于续读。当前保留期与本地数据库一致。原 SSE 可作为拉取提示。

## API 与 E/F 接入

以下路径以 /api/v1/discussions/{discussion_id}/observability 为基路径。

| 方法与子路径 | 响应或操作 |
| --- | --- |
| GET 基路径 | 讨论状态、版本、Trace ID 和关联 |
| GET /events | 事件页，参数为 cursor、limit 和可选 workflow_run_id |
| GET /trace | 同一索引中的任务、尝试和模型事件，使用独立游标作用域 |
| GET /metrics | 会话级模型、讨论、预算与交付统计 |
| GET /artifacts | 版本索引；提供 draft_id 可取得需求和 evidence、评分、补丁、签收、包与下游引用 |
| GET /links、POST /links | 查询关联，或以 action 为 link/close 操作，提供运行、项目、关系与可选签收 artifact_id |

E 可用现有讨论列表发现来源，再按来源保存增量游标。事件外层有 id、source、type、Schema、发生及记录时间。trace_id 贯穿讨论，span_id 和 parent_span_id 关联有证据的任务、尝试或物理调用。请求结果归 call_id，任务尝试由 logical_task_id 与 attempt_no 关联，已有数据库 attempt_id 仍可使用。独立设计分析可通过草稿、变更及报告引用关联。A3 不主张这些字段构成已冻结的 Workstream E 协议。

F 可继续使用执行活动和消息定位。展开执行活动时按需加载全局关联。配置 WORKFLOW_OBSERVATORY_URL 后会附带 workflow_run_id 查询参数，供统一前端打开对应运行。工作台不会向该地址主动上传内容。

## 指标与隐私

模型调用按 call_id 去重。输入、输出、推理和两类缓存 Token 只累计真实报告值，每项都给出观察数，完全缺失返回 null。价格估算带版本和覆盖数。旧 Runner 聚合与模拟另列，消费方无需和已观测物理用量叠加。已有预算行反映已记账或预留，不能作为真实 Token。模型累计耗时使用单调时钟，活跃墙钟计算已观测调用区间并集。

讨论指标使用已提交轮次、议题、问题、带尝试的角色任务、独立评审与候选版本。可测用户等待来自通过 reply_to_seq 对齐的澄清和首个回答。交付提供首版里程碑时间和端到端经过时间；提交耗时依据 A2 回执的开始及最近结果，包含重试间隔。

输出通过字段白名单和长度校验。角色、状态、数字和稳定引用可输出。认证信息、环境变量、完整 Prompt、模型上下文、响应正文和原始异常详情没有对应输出字段。未知错误类别显示为 other。现有本地访问边界继续适用，跨设备身份鉴权和详细内容授权由平台接入明确。

## 文件清单与 A4 接口

| 范围 | 变更 |
| --- | --- |
| 索引及只读投影 | backend/discussions/observation_store.py、observability.py、schema.sql、repository.py、routes.py |
| 模型调用边界 | backend/roles/model_observation.py、provider.py、runner.py；backend/discussions/agent_execution.py、impact_service.py、gap_service.py、execution_service.py |
| 契约与工作台 | tech/artifacts/schema/design-room-observation.schema.json、frontend/src/DiscussionActivity.tsx、.env.example |
| 验收 | tests/test_design_observability.py、backend/tests/test_acceptance.py、scripts/benchmark_observability.py |

A4 可用 draft_id、input_version、content_hash、spec_revision_id、需求 ID、证据引用和关联运行定位反馈基线，继续走原有变更提案、影响报告、用户确认及补丁。A3 范围止于 Design Room 观测生产者。

## 实际验证与性能

- 后端两组全量回归共 408 项通过，6 项沿用原有跳过条件。包含现有讨论压力测试、A2 交接和 A3 追溯。前端 24 项测试、TypeScript 检查和 Vite 构建通过。
- 在真实 SE-lib FastAPI 服务、独立 SQLite 和合成设计规格上验证了正式交接。生产者产物接口读到了同版签收哈希及实际 SpecRevision，同一规格可关联两个运行。全局运行 ID 是测试关联，E/F 服务未联调。
- DeepSeek 真实探测记录了一次物理调用、模型 deepseek-flash、约 0.63 秒及 insufficient_balance。没有成功生成或供应商报告的 Token，相关用量为 null。Token、价格、并行时钟和超时恢复的正向案例用测试替身或明确的故障注入验证。

基准使用 5 对独立的新 SQLite 库，交替启用和关闭采集。以下为本机合成模拟流程中位数。审计 INSERT 的计时包含触发器，测试写入随后回滚。讨论 API 用时包含原有后台模拟执行，易受并发负载波动影响。

| 指标 | 关闭 | 启用 |
| --- | ---: | ---: |
| 初稿 API | 232.519 ms | 237.331 ms |
| 继续讨论 API | 1194.310 ms | 1141.498 ms |
| 单条审计 INSERT | 0.0236 ms | 0.0559 ms |
| 增量页 API | 13.337 ms | 21.758 ms |
| SQLite 文件 | 352,256 B | 413,696 B |
| 每会话观测事件 | 0 | 74 |
| 每会话模拟角色尝试 | 9 | 9 |

还需联调 E 的正式协议、F 的统一页面及成功在线生成用量。生产者的本地保留策略当前与业务数据库一致，长时间运行后的容量和清理策略需根据真实用量评估。物理调用缺失采用未知或覆盖率表达，独立于讨论业务状态。
