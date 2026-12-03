# Adaptive Draft Engine

本报告记录轻量化重构前的实现与测量。当前默认流程和兼容策略见[初稿轻量化交付报告](minimal-viable-draft.md)。

## 问题定位

真实模式下，工作台先创建 `initial_outline` 主持人任务。角色请求由 `AgentExecution._jobs` 组装，`RoleRunner` 调用模型，`validate_output` 校验输出与来源，`AgentExecution._apply` 将通过检查的 `WorkingDraft` 与议题一起提交。审阅、收敛与签收继续使用现有协议。

旧路径将初稿正文、业务结构、澄清与路由都放在一次 JSON 生成内。旧策略默认请求 6,144 token，截断重试可请求 8,192 token，适配器再取自身上限与任务上限的较小值。供应商以 `finish_reason=length` 结束时，残缺 JSON 无法提交。重试从头输出整个对象，所以早先生成的章节无法复用。浏览器中的 8,046 是用户给出的验收上限，当前查阅的本地执行记录无法独立确认该历史失败的实际请求参数或用量。执行记录能确认过往出现了 `output_truncated` 与 `invalid_output`。

本地运行配置为真实模式，模型是 `deepseek-flash`。该模型的官方规格为 1M 上下文、384K 最大输出。工程调用上限独立于模型上限。历史模型名使用保守适配值，未知模型按 32K 上下文与本地配置上限估算。供应商报告的 completion tokens 已包含推理用量，有独立 reasoning tokens 时才显示该分类。具体历史失败中推理占比仍需供应商用量记录核实。 [DeepSeek 模型规格](https://api-docs.deepseek.com/quick_start/pricing/) · [Chat Completion 协议](https://api-docs.deepseek.com/api/create-chat-completion/) · [原生前缀续写](https://api-docs.deepseek.com/guides/chat_prefix_completion/)

## 参考项目与采用方式

| 参考实现 | 阅读所得与本项目采用方式 |
| --- | --- |
| GPT Researcher | `DetailedReport` 先列子主题，再给写作单元提供已有标题和相似已写内容，最后按组件组装。这里固定结构化字段归属并传递已写内容索引，使用程序合并。 [详细报告源码](https://github.com/assafelovic/gpt-researcher/blob/main/backend/report_type/detailed_report/detailed_report.py) |
| Stanford STORM | 从多视角材料和先验大纲规划章节。文章生成器按章节检索证据、独立生成，再调用 `update_section` 写回文章。这里复用任务快照与来源序号，并按目标、流程、范围、风险的依赖顺序执行。 [大纲生成](https://github.com/stanford-oval/storm/blob/main/knowledge_storm/storm_wiki/modules/outline_generation.py) · [章节生成](https://github.com/stanford-oval/storm/blob/main/knowledge_storm/storm_wiki/modules/article_generation.py) |
| Hermes Agent | 区分无正文、输出截断、上下文溢出与重复片段。公开反馈说明原样重放空正文或将不断增长的片段追加进上下文会导致额外费用和循环。这里续写只使用有效正文，压缩前缀并限制无进展恢复。 [截断处理源码](https://github.com/NousResearch/hermes-agent/blob/main/agent/turn_truncation.py) · [重复续写 #86581](https://github.com/NousResearch/hermes-agent/issues/86581) · [推理或空正文 #90422](https://github.com/NousResearch/hermes-agent/issues/90422) · [上下文增长 #106120](https://github.com/NousResearch/hermes-agent/issues/106120) |
| Aider | 用 `supports_assistant_prefill` 判断是否能把已生成正文设为原生前缀。用量诊断分别列输入、输出和模型能力。这里按模型适配前缀协议，未知模型使用助手消息加续写指令。 [源码](https://github.com/Aider-AI/aider/blob/main/aider/coders/base_coder.py#L1375-L1386) · [Token 限制说明](https://aider.chat/docs/troubleshooting/token-limits.html) |
| LangGraph | 节点完成后立即落盘 pending writes。恢复时复用已完成节点。这里沿用 SQLite 与讨论租约，每个成功单元独立提交检查点。 [Checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers) |
| OpenHands | 用 Condensation 事件定义有效上下文视图，原始日志保留。这里压缩请求视图，保留用户原话、正式约束、来源与已经完成的章节记录。 [Condenser 源码](https://github.com/OpenHands/software-agent-sdk/tree/main/openhands-sdk/openhands/sdk/context/condenser) · [上下文压缩实现](https://github.com/OpenHands/software-agent-sdk/blob/main/openhands-sdk/openhands/sdk/context/condenser/llm_summarizing_condenser.py) |

## 执行与恢复

- 短任务尝试一次完整 JSON。中等任务先尝试原契约，截断或校验失败后切到分段生成。复杂任务直接生成主持人计划，再按固定字段归属与依赖顺序生成章节。补充需求优先沿用 `UPDATE_OUTLINE` 与稳定 ID，必要时拆分变更任务。
- 结构化章节先通过局部 Schema 校验。截断时缩小生成单元，列表仍超限时规划稳定 ID 并继续分片。章节按计划顺序在代码中合并。完整门禁检查必填视图、证据、范围、ID 和跨章节引用。可定位的校验错误只回补相应章节。
- 增量流程章节使用原稿与上游增量合并后的模块、角色 ID。流程步骤保存前核对引用，在下一次局部生成中提供错误字段路径与可用标识。旧检查点按计划顺序复核，继续复用通过校验的章节。
- 主持人概览使用正文流。在可恢复的截断或断流上保存已收到的正文。前缀续写检查重复、重叠和空增量。只有推理时关闭思考并恢复当前单元。上下文溢出时压缩非必要历史、文本索引和长前缀。
- 检查点按会话、任务及请求指纹保存。租约与输入版本守卫检查写入权限。取消或替换输入后，旧执行无法写回当前讨论。重启复用已提交单元，无供应商幂等键时，尚未写入的在途调用可能再次发起。
- 已通过局部校验的章节留在内部检查点。工作台只公开章节进度、用量与恢复次数。预算批次耗尽或局部失败时显示「继续生成」。相同会话下的任务与讨论绝对额度持续累计。通过完整门禁的初稿按原流程进入专业审阅与收敛。

如果整稿合并后的校验连续指向同一生成单元，本轮先撤销该单元的完成标记，再保存检查点并暂停。点击「继续生成」后，主持人带着具体校验路径回补该单元，复用已通过的章节，并重新执行整稿校验。旧版保留了错误章节的暂停记录也可直接恢复。每次运行的自动回补有界，会话与任务的总额度延续累计。

用户补充需求后，分章节生成的增量变更会先尝试应用到冻结原稿。来源遗漏新增用户证据、条目 ID 与操作不匹配等问题会在对应章节内重试。恢复旧版检查点时，已保存的变更也执行这项校验，保留能成功应用的章节。

## 预算

| 预算项 | 默认值 |
| --- | --- |
| 初稿单次输出上限 | 8,046 token，与模型能力及适配器上限取较小值 |
| 章节目标与细分 | 结构化章节目标约 5,600 token，计划首次最高 3,072、局部恢复最高 8,046，概览单次最高 2,048 |
| 推理 | 结构化调用关闭，概览首轮可启用并共享该轮输出额度，推理无正文后关闭 |
| 初稿任务绝对上限 | 280,000 累计输入与输出 token，最多 48 次模型调用，最多 20 次同一单元恢复 |
| 单次运行窗口 | 18 次调用，最多 5 次同一单元恢复，每个局部生成最多尝试 3 次 |
| 讨论绝对上限 | 600,000 累计输入与输出 token，覆盖启用新引擎后该会话的真实模型调用 |

调用前预留输入与最大输出。收到供应商用量时按实结算。请求未返回用量时保持预留，避免服务重启后遗漏可能已产生的费用。现有价格表仍用于折算估计金额，硬性限额以 token 计量。供应商未报告的推理用量保持未知。

## 可重复验证与剩余边界

`python -m pytest -q tests/test_adaptive_draft.py` 使用 SQLite 临时数据库、模拟模型以及 HTTP 流传输。固定测试模型的物理输出上限为 8,046，完整结构化正文计数为 17,755，调用 6 次，报告输入 720、输出 17,836，恢复 0 次，完成 1/1，测试机运行约 0.3 秒。这里的正文计数器按测试规则计数，输入与输出用量来自模拟响应。生产 tokenizer、真实端到端时延和美元账单需要在线测量。

覆盖整稿截断转分段、列表再分片、分片局部故障、进程中断后的租约接管、只推理、正文重复、上下文压缩、恢复窗口、任务绝对预算以及发布门禁。独立的超长标量或单条结构化记录仍需落在一个可校验的响应内。模型在这类记录持续输出超长时，检查点保留进度并暂停。自动上下文压缩保留可信证据，即使用户材料本身过大也会保留并暂停。真实 DeepSeek 流和 Beta 前缀恢复本轮通过 HTTP 模拟验证。

全量后端测试 326 项、前端测试 24 项通过。TypeScript 检查和 Vite 生产构建通过，Vite 报告现有主包超过 500 kB 的体积提示。
