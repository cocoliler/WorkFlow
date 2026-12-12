# 定向 Agent 交互与专项分析

工作台通过现有 `POST /api/v1/discussions/{session_id}/interactions` 提交专项请求。路径确定会话，`Idempotency-Key` 是稳定交互 ID。专项使用持久化的 `DirectedTask` 和现有 `SpeakerTask`、`RoleRequest`、`RoleRunner`，共享 SQLite、会话执行租约和调用记录。 [API](../../backend/discussions/routes.py) · [契约](../../backend/discussions/schemas.py) · [派发与回写](../../backend/discussions/directed.py)

## 类型及请求

| 类型 | 目标选择 | 结果 |
| --- | --- | --- |
| `ask_agent` | 指定角色，发言追问会预填合法作者及消息编号 | 回答问题、说明证据或适用条件 |
| `focused_analysis` | 指定专业角色，可定位议题、问题和草稿条目 | 分析发现、风险与可执行验证 |
| `compare_options` | 指定专业角色，传 2–8 个不同方案，或使用当前议题同版本评分卡 | 比较取舍和适用条件，正式 Scorecard 保持原业务语义 |
| `request_second_opinion` | 必须引用原发言。可指定不同专业角色，也可让主持人分派 | 由一位独立专家复核原观点 |
| `team_delegation` | 主持人路由按合法负责人、来源作者、能力词匹配、产品经理兜底选择一人 | 将单个专项结果回传讨论 |

必填 `content`、`expected_input_version`、`expected_state_version`。可选 `target_role`、`target_topic_id`、`target_message_seq`、`issue_id`、`target_draft_id`、`draft_item_id`、`base_revision`、`options`。问题 ID 可以来自当前会话的 Issue 或当前冻结稿已发布的评审发现。前端显示名称用于检索与展示，服务端校验角色 ID。已有 `question`、`directed_analysis` 与 `requirement_change` 兼容。

`GET /discussions/{session_id}` 返回 `directed_roles` 与 `directed_tasks`。任务带 `interaction_id`、逻辑任务 ID、角色、议题、原问题编号、基准版本、状态、结果消息编号及提交主持人的消息编号。通过原有消息分页加载内容，通过原有 SSE 观察状态与尝试变化。

## 安全执行点与生命周期

1. 使用原有会话版本校验和幂等事务登记。专项队列最多接收四个待执行或在途任务，同一会话每次只执行一个专项。
2. 正在执行的主讨论批次继续执行。执行器在批次边界优先检查专项，按入队顺序取可执行任务。等用户澄清、等待决策和等待签收时也可执行专项。
3. `role_attempts` 提供真实的运行及失败状态，`DirectedTask` 保存取消、重试水位和结果，状态投影为 `QUEUED`、`RUNNING`、`COMPLETED`、`FAILED`、`CANCELING`、`CANCELED` 或 `STALE`。
4. 执行前及回写时校验输入版本、快照和草稿基准。过期结果不发布。任务结果独立落库，无轮次覆盖、评审、Issue 或草稿写权限。
5. `POST /actions` 的 `cancel_directed`、`retry_directed`、`submit_directed_to_host` 使用 `payload.interaction_id` 和现有版本检查。排队取消不发起调用。已发请求等待返回，其结果丢弃并计量已报告的用量。一次执行最多两次尝试，失败后允许一次用户重试。
6. 重启恢复继续使用 `discussion_runs` 租约。待发任务从快照恢复，租约中断的已发任务记录为失败，等待显式重试。暂停期间不会派发排队任务。已签收会话保留查看入口。

交互授权复用本地应用当前会话边界。服务端专项角色白名单、对象归属和版本检查始终生效。`DiscussionService.directed_authorizer` 在写操作和幂等响应重放前运行，可接入宿主的权限上下文。`actor_id` 仍为保留字段，不能作为身份凭据。

## 上下文、输出与采纳

任务冻结可见消息序号，包括问题、引用发言及相应证据、有效用户输入、问题和所选条目依据，以及同议题最近相关整合或决策。执行复用工作稿投影，提供项目目标、相关条目和约束。候选稿提供选中需求或有限片段及技术、开发约束。配置的企业约束继续发送。专项输出只允许 `text`、可选 `plain_summary` 和 `source_seqs`。前缀复用阶段 4 的稳定规则及固定 Schema。`ask_agent` 输出上限 768 Token，其他专项上限 2,048 Token。

结果默认供参考。提交给主持人时，服务端要求当前基准和仍有效的来源。提交记录幂等保留，匹配现有议题或总成稿的后续 Host 任务可读取待核对的专项观点。该操作不创建 Issue、不写入草稿，也不自动发起模型调用。实际采纳仍经现有约束、问题去重、修订和独立评审流程。

修改规则时，应同时检查目标验证、快照一致性、白名单、角色输出 Schema 和费用计量。详见[验收报告](../reports/directed-agent-interaction-report.md)。
