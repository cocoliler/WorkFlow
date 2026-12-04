# 统一数据契约

以下为 S0 提案。现有输入、输出和事件版本兼容由适配器维护。

## 实体和所有者

| 实体 | 键与关系 | 不变量 |
|---|---|---|
| Project | server UUID。1:N DiscussionSession、DesignSpecRevision、Plan、Run。LegacyProjectRef 按 source+legacyId 唯一 | 所属项目在服务端解析，客户端 UUID 不授予访问权 |
| DesignSpecRevision | UUID、project_id、revision、parent_id、来源 session/draft/signoff、signed_by/at、schema_version、content、签收与规范化摘要 | 项目+revision 唯一，来源签收幂等。正文和证据不可变。工作稿/候选稿仍由讨论域管理 |
| PlanRevision | UUID、plan_id、project_id、spec_revision_id、parent_revision_id、planning_run_id、policy_snapshot、tasks、确认的假设、derivation、plan_hash | 每版恰好一份规格；引用同项目；服务端重算；布局独立。PlanningRun 只负责生成候选 |
| ExecutionBinding | UUID+版本、plan_revision_id、plan_hash、目标配置版本、Profile 版本、任务执行器、读写范围、可信检查、输入/输出连接 | 将任务需求追溯和任务执行授权区分；绑定至少与该计划和目标版本匹配 |
| Run | UUID、project_id、plan_revision_id、binding_id/version、mode、frozen_context、目标 commit、created_at | 冻结规格/计划摘要、DAG、绑定、预算、目标与 Profile；attempt 重试生成新 attempt_id |
| Event | event_id、project_id、stream_kind、stream_id、seq、type、schema_version、occurred_at、recorded_at、actor、severity、correlation_id、payload；task_id/attempt_id 等按域可选 | 每流正整数单调连续，event_id 幂等，追加后不可改。时间仅展示和度量，顺序以 seq 为准 |
| Artifact | UUID、project_id、run_id、task_id、attempt_id、kind、bytes、sha256、media_type、locator、来源和输入引用 | 成功发布需登记实际文件、验证结果和摘要，同项目授权下载，重试不覆盖上一尝试产物 |

Run 归工程执行。A 的 discussion_runs 是 Agent 工作协调与租约，B 的 PlanningRun 是生成作业。二者有各自实体和终态，通过关联 ID 投影。

## A → B

以 A 的 `spec_handoff.sign_off` 和签收记录为输入，保留评审状态、来源版本和原始 canonical bytes，使用 B 的 `DesignSpecContent` 做严格校验。A 导出契约和 B 已共享字段及摘要算法的设计，先以当前固定提交验证。逐字段验证 schema_version、product_name、background、goals、target_users、requirements[].id/kind/text/priority/acceptance_criteria、技术和开发约束、交付与验收、补充文本及确认假设；保持排序和重复项语义。A 的讨论元数据、评审、差距报告等保留在来源引用。任何规范化导致的摘要差异返回带字段路径的错误或进入显式版本适配，既有签收记录保持原样。SE 保存计划继续用 `prepare_plan` 校验任务 ID、依赖、must 需求覆盖、假设、规划来源和 layout；任务引用来自绑定规格的原 ID。

## B → C

SourceResolver 当前组合 A 签收、B 导出计划及本地可信 binding/target 配置。改为同进程读端口，复用其校验。SE 的任务到 requirement 的业务绑定与执行器、工具、文件、产物类型绑定分别核验。根据冻结计划重算目标绑定哈希，检查 DAG、typed inputs/output、审批依赖和预算，校验跨项目/版本的引用。动作携带预期状态或游标、理由及审批所见产物摘要。唯一键 scope 为项目、主体、命令和资源，记录规范化请求摘要。重传同体返回原回执，异体 409。错误信封统一 code、message、path、retryable、request_id，保留旧 API 映射。

## 事件与恢复

A 的消息 seq、SSE 变更、observation_events sequence 含义不同，保留原 ID/游标。C 的 run-event 1.0 仍以 run_id、seq 及 actor 为权威，进入统一 envelope 时加 project/stream 引用，旧传输版本由映射保留。原生 Agent session seq 作为 payload 元数据，映射至统一 run seq 后才出 SSE；diagnostic 类型不驱动终态。相同 event_id 带不同正文视为冲突。事件追加和幂等回执同事务，读模型可按截止 seq 重建。订阅断开时用 after_seq 补齐，使用批次快照校验回放偏移。未知事件保留供诊断，必需语义升级契约版本。复盘报告记录版本与输入事件区间。日志输出保留必要证据引用，凭据、私有模型内容和非必要工具输入留在受控边界。

## S3.1 实施确认

S2 签收版本继续保存原始正文。S3.1 复用 SE-lib DesignSpecContent 并验证规范化哈希不变，使用现有冻结工程包与成功回执提供规划只读输入。Python 接口为 `app.state.spec_handoff.read(project_id, revision_id)`，HTTP 只读接口和诊断见 [S3.1 报告](S3_1_REPORT.md)。
