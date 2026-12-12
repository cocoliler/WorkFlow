# 4.2 缓存友好的 Prompt 构建

入口沿用 `build_messages(RoleRequest)`。调度端选择快照和证据，运行器负责构建请求并执行既有校验，Provider 发送 DeepSeek Chat Completions。首次发送 system 和 user，结构校验重试在这两个消息之后追加一条诊断。 [角色契约](../../backend/roles/contracts.py) · [构建工具](../../backend/roles/prompt_builder.py) · [运行器](../../backend/roles/runner.py) · [Provider](../../backend/roles/provider.py)

## 分层及序列化

| 层 | 位置 | 内容 |
| --- | --- | --- |
| L0 | system 起始 | 服务端通用协作、安全、证据引用、事实与假设、用户硬约束及输出规则。首稿任务也使用这些规则。 |
| L1 | system 后部 | Prompt、Schema 和策略版本，角色与任务说明，固定输出 Schema。成稿另携正式规格 Schema。 |
| L2 | 首个 user JSON 前部 | 当前输入版本与需求、适用的草稿快照。首稿优先放模板、策略和证据中的硬约束。工作稿优先放草稿身份、修订、项目名、目标和约束。 |
| L3 | 首个 user JSON 后部及复合对象内 | 快照引用、议题、轮次、角色范围、Issue、备选项、任务相关历史、决议及草稿条目。证据以当前任务限定的 `messages` 为准。 |
| L4 | 校验重试时的第二个 user JSON | `previous_validation_error`，用服务端已知字段、规则或 JSON 错误定位指导重新生成。 |

一个复合对象可以同时包含 L2 和 L3。例如工作稿审查的修订与目标在前，选定的条目随后。L2 使用当前任务快照实际提供的稳定字段。正式评审继续使用冻结稿。重试保留首次的 system 和 user。网络错误的处理、预算、最大尝试数、幂等身份和快照回写校验沿用原实现。

JSON 使用 UTF-8、紧凑分隔符和确定性键序，`None` 沿用 Pydantic 排除规则。角色范围和草稿可引用 ID 按集合语义排序。历史消息、业务流程步骤、备选方案和其他具有顺序的数组按原顺序发送。

## Schema 与动态约束

`output_model()` 继续决定实际响应契约。常规发言／整合与工作稿发言／整合使用各自的固定 Schema，因为支持的输出字段不同。固定 Schema 按模型类和 Schema 版本复用。系统字符串按 Prompt、Schema、策略版本、角色、任务和静态内容复用。两个缓存均有上限，并存储不可变值。

| 约束 | 任务数据 | 服务端检查 |
| --- | --- | --- |
| 可用角色、引用消息 | `allowed_roles`、`messages[].seq` | 角色范围、消息可见性及子项来源 |
| Reviewer 历史 Issue、复核数量、负责人 | `issues`、`allowed_roles`、冻结稿 | 严格覆盖、ID 唯一、原历史项元数据、阻断条件和冻结稿身份 |
| 工作稿目标、成稿父需求 ID | `_task_constraints.draft_target_ids`、`draft.source_map` 或 `previous_requirement_ids` | 编辑条目可见，建议按版本受控合并，正式需求变更记录及去向合法 |
| 开题是否需要初始框架 | `agenda_only` 与固定条件说明 | 现有 Host 输出校验和兼容重试路径 |
| 首稿生成策略与模板 | `initial_task`、`_task_constraints.initial_requirements` | 输入及证据版本、模板门禁与硬约束覆盖 |

`_task_constraints` 是模型输入 JSON 的派生区。Pydantic 的 `RoleRequest`、响应验证和持久化契约继续使用原有对象。用户输入、Agent 发言和外部证据留在 user JSON。应用只复用静态模板，业务数据按当前授权快照重建。

## 版本、计量与维护

修改 L0/L1 规则或布局时更新 `PROMPT_VERSION`。输出契约变更时同步审查 `SCHEMA_VERSION`、提示规则及回归测试。首稿策略引用来自 `DraftPolicy.ref`，企业约束正文随有效快照读取。

`/draft-metrics` 每次尝试记录角色、任务、模型、尝试号、用量、耗时及估算金额。Prompt 计量包含三类版本、固定 system 的 SHA-256，以及同会话、角色、任务和模型相邻请求的公共字节前缀。前缀按紧凑 messages JSON 计算，比较上限 256 KiB。前缀比较沿用有界内存，持久化诊断保存字段大小、版本、哈希等信息。 [计量实现](../../backend/roles/telemetry.py)

缓存命中率为已完整观察请求的累计命中 Token 除以这些请求的累计输入 Token。缓存用量缺失的真实请求单独计数。模拟缓存用量保持未知。费用按部署时的版本化价格表估算。DeepSeek 接收完整 messages，其服务端缓存与数据隔离依供应商公开能力、合同和组织政策判断。

离线复现和回归结果见[阶段 4.2 验收报告](../reports/prompt-cache-optimization-report.md)。
