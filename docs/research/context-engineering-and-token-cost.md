# 4.1 上下文工程与 Token 成本专项研究

## 结论

推荐组合 **Codex 的稳定前缀、Claude Code 的角色上下文隔离与按需加载，以及现有 WorkingDraft、Issue、Scorecard 的结构化记忆**。保留原始历史和证据，由任务快照决定本次模型看什么。先消除重复序列化并测量前缀稳定性，再验证可回溯的压缩和模型路由。本阶段只增加统计与离线基准，沿用现行提示内容、消息顺序、派发和正式评审门禁。

## Codex 公开机制

固定源码快照为 `openai/codex@065e18b04021008e2e7d504db8dc50275f589f73`。官方文章给出设计背景，实现细节以固定源码为准。

| 主题 | 已核对的机制 |
| --- | --- |
| Agent loop 与 Prompt | 一轮中可多次模型采样，工具结果进入下一次输入，最终回答结束本轮。初始 Prompt 由模型说明、工具宣告、用户及环境上下文组成。将相对稳定的材料放在前缀，追加本轮变化。 [技术文章](https://openai.com/index/unrolling-the-codex-agent-loop/) |
| 历史与 Token | `ContextManager::record_items` 记录输入项并接收 `TruncationPolicy`，`for_prompt` 按模型模态与工具调用配对生成投影。`estimate_token_count_with_base_instructions` 支持估算，已知服务端用量带有覆盖位置，新增项可另外估计。轮次计量也有按模型的 `record` 与 `emit`。测试检查基础说明只计一次、服务端计量后新增项计入、采样快照排除随后输入及执行输出截断。 [实现](https://github.com/openai/codex/blob/065e18b04021008e2e7d504db8dc50275f589f73/codex-rs/core/src/context_manager/history.rs) · [测试](https://github.com/openai/codex/blob/065e18b04021008e2e7d504db8dc50275f589f73/codex-rs/core/src/context_manager/history_tests.rs) · [轮次用量](https://github.com/openai/codex/blob/065e18b04021008e2e7d504db8dc50275f589f73/codex-rs/core/src/state/turn_token_usage.rs) · [工具输出截断](https://github.com/openai/codex/blob/065e18b04021008e2e7d504db8dc50275f589f73/codex-rs/utils/output-truncation/src/lib.rs) |
| 稳定前缀与传输增量 | `ModelClientSession` 的 Responses WebSocket 分支检查模型、工具及选择策略是否相容，合适时用前次响应 ID 和增量 input。传输增量与供应商缓存命中独立计量。TW2 当前使用 DeepSeek Chat Completions 的完整 messages 请求。 [客户端实现](https://github.com/openai/codex/blob/065e18b04021008e2e7d504db8dc50275f589f73/codex-rs/core/src/client.rs) |
| 自动压缩 | `run_inline_auto_compact_task` 与 `build_compaction_replacement_history` 组织压缩后的工作历史，另存压缩边界与运行数据。测试核对固定前缀、摘要放置位置、过长消息限制和重试保留的工具元数据。 [压缩实现](https://github.com/openai/codex/blob/065e18b04021008e2e7d504db8dc50275f589f73/codex-rs/core/src/compact.rs) · [压缩测试](https://github.com/openai/codex/blob/065e18b04021008e2e7d504db8dc50275f589f73/codex-rs/core/src/compact_tests.rs) |
| 子 Agent | 子任务在独立线程执行，继承范围取决于创建入口。TW2 可借用最小交接方式，让专业角色只接收任务、草稿切片和必要证据，再把增量发现交给 Host。 [创建实现](https://github.com/openai/codex/blob/065e18b04021008e2e7d504db8dc50275f589f73/codex-rs/core/src/agent/control/spawn.rs) |
| AGENTS.md 与 Skills | 项目说明遵循目录范围。技能目录先呈现名称、描述与定位符，选择技能后才读取 SKILL.md 和必要资源。TW2 可按作用域维护企业规则索引和角色能力目录。 [AGENTS.md 源码](https://github.com/openai/codex/blob/065e18b04021008e2e7d504db8dc50275f589f73/codex-rs/core/src/agents_md.rs) · [目录渲染](https://github.com/openai/codex/blob/065e18b04021008e2e7d504db8dc50275f589f73/codex-rs/ext/skills/src/catalog_prompt.rs) · [官方指南](https://developers.openai.com/codex/guides/agents-md) |

## Claude Code、Anthropic、LangGraph 与 OpenSpec

- **Claude Code** 官方文档描述子 Agent 独立上下文、系统提示与工具权限。子 Agent 可独立自动压缩，向主会话交回结果摘要。技能先暴露用于发现的描述，内容按需读取，显式预载除外。可按任务配置模型和思考投入，结合自动缓存、接近上下文上限的压缩及用量归因诊断成本。压缩、子任务及后台活动也可能消耗 Token。内部缓存键、路由算法、摘要选择和估算实现缺少可验证的完整源码。 [成本](https://code.claude.com/docs/en/costs) · [子 Agent](https://code.claude.com/docs/en/sub-agents) · [技能](https://code.claude.com/docs/en/skills)
- **Anthropic 上下文工程**描述即时检索、结构化记事、压缩及子 Agent 隔离。长任务 Harness 用可检查的进度文件和工作检查点跨会话接续。TW2 适合从已保存的 WorkingDraft 修订、未决 Issue、Scorecard 和签收记录恢复；标明摘要覆盖范围，按需获取原始证据。 [上下文工程](https://www.anthropic.com/research/effective-context-engineering-for-ai-agents) · [长任务 Harness](https://www.anthropic.com/research/effective-harnesses-for-long-running-agents)
- **LangGraph** 快照 `3e3dbd42c5329dd404669ccd923c005c814bee3a`。`add_messages` 按消息 ID 合并并支持显式移除，`BaseCheckpointSaver.get_tuple / put / put_writes` 支持线程状态和中间写入。文档示例还展示 trim 与摘要。TW2 可以借用权威状态与任务输入视图的分离，沿用自己的 SQLite、版本与 CAS。 [消息 reducer](https://github.com/langchain-ai/langgraph/blob/3e3dbd42c5329dd404669ccd923c005c814bee3a/libs/langgraph/langgraph/graph/message.py) · [检查点源码](https://github.com/langchain-ai/langgraph/blob/3e3dbd42c5329dd404669ccd923c005c814bee3a/libs/checkpoint/langgraph/checkpoint/base/__init__.py) · [记忆文档](https://docs.langchain.com/oss/python/langgraph/add-memory) · [持久化文档](https://docs.langchain.com/oss/python/langgraph/persistence)
- **OpenSpec** 快照 `dff0188f8bfb526cd19390331fc3dfb10381fb88`。`buildUpdatedSpec` 对基准规格应用 ADDED、MODIFIED、REMOVED、RENAMED，检查场景遗漏和名称冲突，已同步的相同内容可跳过。MODIFIED 是单条需求的完整替换。TW2 优先复用 `DraftSuggestion` 的稳定条目、基准修订与证据，正式候选增量以后再做验证，独立 Reviewer 继续核对完整冻结结果。 [增量实现](https://github.com/Fission-AI/OpenSpec/blob/dff0188f8bfb526cd19390331fc3dfb10381fb88/src/core/specs-apply.ts) · [增量规范](https://github.com/Fission-AI/OpenSpec/blob/dff0188f8bfb526cd19390331fc3dfb10381fb88/docs/writing-specs.md)

## DeepSeek 缓存与计费

硬盘缓存默认启用。后续输入要匹配已落盘的完整前缀单元。文档列出请求／输出结束、公共前缀检测及长流按 Token 间隔等写入时机。并行首波可能尚未形成可匹配的前缀。本地公共字节长度用于定位分歧，实际命中以 Provider 返回的两档输入用量为准。缓存命中率为 hit / (hit + miss)。 [硬盘缓存](https://api-docs.deepseek.com/zh-cn/guides/kv_cache/)

费用按生效价目计算，美元估算为 `(hit × hit_rate + miss × miss_rate + completion × output_rate) / 1_000_000`。Chat Completions 定义了 `completion_tokens_details.reasoning_tokens`，已包含在输出用量的细项不另计。TW2 目前显式关闭 thinking，自动执行输出上限为 8,192，首稿另受策略输出额度约束。模型容量、输出上限、思考档位和峰时价目以官方当前文档为准，部署传入带版本的实际价格。 [API 字段](https://api-docs.deepseek.com/api/create-chat-completion/) · [思考模式](https://api-docs.deepseek.com/guides/thinking_mode/) · [价目](https://api-docs.deepseek.com/quick_start/pricing/)

## 当前请求链与重复数据

审查 `_jobs → _job → _select_context → build_messages → RoleRunner.run → DeepSeekProvider.complete`。最终请求由 model、messages、max_tokens、response_format、thinking 和 stream 组成。正常消息是 system + 序列化的 RoleRequest，重试在二者之间插入诊断。记录实际发出的 messages 字节，区分本地估算与供应商计量。

| 路径 | 主要开销与保护项 |
| --- | --- |
| 初始框架与开题 | `_jobs` 将有效用户消息拼成 `user_input`，相同原文也在 `messages`。模板、策略与已确认约束进入 `initial_task`，system 同时有首稿 Schema 和必填项说明。 |
| 发言、质疑和指定分析 | `RECENT_CONTEXT_LIMIT=24`，`OPTIONAL_CONTEXT_CHARS=16000` 是可选正文预算。结构化审查的附加候选还取本议题最近 8 条。用户输入和强制引用可超过此预算，`_message_analysis`、草稿、问题和 JSON 也在正文限制之外。`WorkingDraftReview` 的 goals、assumptions、entries 可重叠，草稿证据也可能在历史正文出现。 |
| 定向回应、评分与立场 | `routing.py` 的事实路由和停滞判断在程序内执行。模型收到已指派 Issue、候选项、论据和必要快照。关闭条件常同时出现在问题对象和历史发言。关闭判据与原证据各有职责，应共享引用避免重复序列化。 |
| 整合、成稿 | 整合带同版本建议、采纳状态、历史结论。正式成稿可能同时携带完整 WorkingDraft 投影、父候选或旧需求 ID、两套 Schema。输出中的 text、plain_summary、论据和结构化条目可能重复表达。 |
| Reviewer | 使用独立冻结稿及父稿待复核发现。draft.content 与 source_map 分属正文与引用索引。校验用证据、阻断事项和原关闭条件要完整保留。历史复核已经由程序补回原目标、严重程度和关闭条件。 |
| 快照、重试与追溯 | `_jobs` 剔除被替换的回答，任务快照限制输入版本与消息上界。RoleRequest 与引擎检查来源和回写版本。`DraftSuggestion` 按 base revision 受控应用。单次 `RoleRunner` 最多尝试 2 次，后续显式重试使用新持久化 attempt_no。进程中断而未回传用量无法用估算冒充供应商实测。 |

[Agent 调度](../../backend/discussions/agent_execution.py) · [路由](../../backend/discussions/routing.py) · [角色契约与 build_messages](../../backend/roles/contracts.py) · [Runner](../../backend/roles/runner.py) · [Provider 与 _reported_usage](../../backend/roles/provider.py) · [SQLite](../../backend/discussions/repository.py) · [WorkingDraftReview 与 DraftSuggestion](../../backend/initial_drafts/collaboration.py) · [引擎](../../discussion_orchestration/engine.py) · [状态模型](../../discussion_orchestration/models.py)

## 为什么当前前缀过短

1. system 的第二段拼接可引用消息 seq，编号变化会让后面的长规则和 Schema 失去公共位置。
2. allowed_roles 动态修改目标角色与异议负责人枚举，Reviewer 将 Issue ID 和数量写进 Schema。成稿还会拼接旧需求 ID。可试验把这些约束放入动态后缀，同时保留服务端强校验。
3. 模板、企业规则或版本变更属于有意失效。各租户和角色必须分别解析作用域和当前权限。
4. 校验重试把诊断插到相同任务正文前，使未变的正文也落在差异后面。后续可对比追加诊断的布局，并用同组失败用例确认纠错有效性。

## 已落地的统计

复用 role_attempts 的会话、逻辑任务和尝试号作为调用身份，SQLite 自动补充可空的 call_metrics。现有会话的 `/draft-metrics` 提供逐次状态、角色、任务类别、配置模型、耗时、错误、实际用量、缓存两档、推理 Token、价目版本和估算费用。按会话、角色和任务类别聚合，失败、重试以及提交时发现版本过期的已发调用仍有计量记录。历史行、进程中断和缺失的 Provider 报告各自保留未知字段。 [计量](../../backend/roles/telemetry.py) · [存储](../../backend/discussions/repository.py)

本地估算使用紧凑 JSON 的 UTF-8 字节除以 4，标记为 `json-utf8-bytes-div-4/v1`。统计角色与系统指令、Schema、用户需求、用户和企业约束、历史正文与分析、工作稿和冻结稿、证据、当前问题、任务参数及重试。证据分类根据请求内显式 source_seqs，实际发送的重复数据仍按字节计入。逐项估计独立取整，封装剩余字节计入 framing。中文、密集 JSON 与 Provider 隐含模板会带来偏差。单条实际输入可用时输出实际值和本地估算的差。

同一会话、角色、任务类型与模型的相邻请求比较最多 256 KiB 的字节前缀。首样本、重启或缓存驱逐返回 null。数据库只新增统计数字和版本元数据，比较样本只在有限内存中保留。实际缓存命中率独立统计，仅基于已上报且一致的两档使用量。

可用环境变量 `DISCUSSION_PRICE_BOOK_JSON` 传入 version 和 models。models 以配置模型别名为键，每条价目有 cache_hit、cache_miss 和 output，单位为美元／百万 Token。部署时选用匹配生效时段的价目。价目缺失、用量未上报或缓存档位和输入总量矛盾时，单次估价保持 null。聚合展示已观测和已定价覆盖数。失败费用与重试费用可能交叠，均已计入已知总成本小计。

## 实际基线与离线基准

重算阶段 2.5 原始记录得到 27 次真实工作流、130 次调用尝试、9 份首稿，全部未到达正式独立评审。记录中 61 次输出校验失败、25 次限流、10 次一般 HTTP 错误。12 次完整上报的工作流合计 267,281 输入、104,154 输出 Token，按当时所用峰值未缓存价目计算，此部分约 USD 0.2052 上界。其余 15 次用量不完整，历史实际命中率、独立重试费用和实际扣费未知。历史批次的配置与负载不同，不应用作阶段 4.2 实验的成对比较。阶段 4.1 未调用真实 API。 [真实逐次记录](../reports/assets/initial-draft/benchmark-real.jsonl) · [阶段 2.5 报告](../reports/initial-draft-optimization-report.md)

以下六组用 SimulationProvider、独立 SQLite 单次采样。大型项目注入权衡分歧，覆盖评分与立场。多轮整改实际提交两次退回。长历史包含八次需求追加。首稿时间为落库，完整时间含模拟流程执行及脚本提交反馈。实际输入、实际输出、缓存命中和成本没有实测值，无账单产生。

| 场景 | 调用 | 估算输入 Token | 首稿／完整毫秒 | 无效调用 | 最终评审 |
| --- | ---: | ---: | ---: | ---: | --- |
| 简单内部工具 | 9 | 34,541 | 91 / 1,097 | 0 | 建议修订 |
| 中型审批 | 9 | 35,827 | 97 / 1,084 | 0 | 建议修订 |
| 大型模块与权衡 | 11 | 44,622 | 84 / 1,283 | 0 | 建议修订 |
| 两次定向整改 | 19 | 90,190 | 82 / 2,717 | 0 | 通过 |
| 频繁修改 | 27 | 109,302 | 103 / 4,018 | 0 | 通过 |
| 长历史 | 81 | 379,548 | 90 / 16,665 | 0 | 通过 |

156 次请求共估算 694,030 输入 Token。字节占用最大的是 Schema 679,089、系统说明 629,306、工作稿 362,784，其次为任务参数 234,054、历史正文 223,168。成稿 messages 中位数 26,940 字节，首稿 20,692，其中首稿 Schema 12,314 字节。整改、频繁修改、长历史分别有 10、18、72 次可比较前缀，中位数约 617、454、474 字节，变化出现在大段规则和 Schema 之前。这些结果只说明前缀优化机会。MockTransport 另行验证了命中与推理用量、已知失败费用、重试费用和同一调用的计量归因。

```powershell
.venv/Scripts/python.exe -m scripts.benchmark_context_usage --output .tmp/phase41-context.jsonl
```

## 推荐 Context Harness

| 组件 | 设计与约束 |
| --- | --- |
| ContextSelector | 以会话、输入版本、快照、角色和目标模块选择。先挑必需项，再用预算选可选项。Host 获取决策视图，专业角色获取相关草稿切片，独立 Reviewer 获取完整冻结候选及待复核发现。 |
| EvidenceResolver | 复用已有 seq、Issue、需求来源和草稿 ID。验证任务截止点、会话、版本、归属和替换关系，同一证据正文序列化一次。模型输出仍引用可核验的原文。 |
| ContextCompactor | 优先整理已收敛的重复讨论。记录覆盖 seq、版本、未决问题以及摘要到原文的指针，用户补充或撤回后失效。独立评审保留完整候选与必要原始依据。 |
| CacheFriendlyPromptBuilder | 固定前缀是服务端规则、版本化角色说明和静态 Schema。相对稳定区含同一授权域的规则与工作草稿检查点，动态后缀含任务目标、编号清单、当前 Issue 和修复诊断。排序确定且独立维持服务端验证。 |
| TokenBudgetManager | 发送前估算完整 messages，为输出预留空间，按实际 Token 校准。超预算先消除重复投影，再按需展开材料。必需约束和评审证据超额时呈现诊断并调整任务粒度。 |
| ModelRouter | 按任务风险、企业约束与允许模型选型。先用影子测试评价，统计重试和总成本。改变独立评审模型须另行证明质量与获授权。 |
| UsageTracker | 延伸现有统计，保留调用身份、价格版本和供应商实际回报。待后续处理进程中断和租约过期后的结算边界，分别对照估算与供应商账单。 |

记录建议仍复用现有 DraftSuggestion、Issue 和 Scorecard，保留受控合并。原始消息继续作为权威证据。任务视图的筛选和压缩边界不改变企业规则或权限。

## 分阶段路线、收益与风险

| 顺序 | 变更方向 | 收益假设与风险 |
| --- | --- | --- |
| 4.2 首批 | 固定 Schema 与稳定规则前置，动态编号移到后缀，去除重复用户和证据正文 | 提高可缓存前缀，减少实际序列化。移除动态枚举会使提示约束更弱，应由服务端继续验证，并比较校验重试率。 |
| 4.2 第二批 | 从角色与任务选择可选材料，并校准预算 | 控制长历史的输入增长。优先校验用户硬约束、Issue 闭环与评审证据覆盖，避免省掉必要信息。 |
| 后续独立实验 | 可回溯检查点、可重现 compaction、候选稿受控增量 | 减少整改时重复发送整稿。验证摘要失效、版本冲突和完整冻结候选重建。 |
| 后续独立实验 | 模型选择和推理投入 | 可能降低低风险任务费用，也可能增加无效输出、重试和总延迟。用同场景的整轮结果决定。 |

Schema 的主要收益候选是稳定位置与去冗余。将 Schema 移入前缀本身不减少输入长度，也无法保证硬盘落盘命中。收益以成对实验中的实际未缓存输入、总费用、首稿时间和最终结果判定。

## 测试与下一阶段验收

本阶段 284 项离线 Python 测试通过，分别覆盖核心 149、后端 82、规格交付 53 项。后端端到端替身覆盖失败、重试和人工签收，验证统计调用数与传输实际收到的请求数一致。

1. 固定六类输入和预期流程，用相同模型设置进行成对的影子评估。模型侧至少比较真实输入／输出、缓存覆盖、失败／重试费用、首稿与全程用时，分榜报告模拟和真实结果。
2. 输入改版、替换回答、跨会话与并行快照回归应保留所有强制约束与必要证据。权限违规、失效证据和无关回写的通过次数必须为零。
3. 同一逻辑任务重放不增加调用计数。实际已发的失败与重试各计一次。对比用量统计覆盖，避免将缺失字段当成零、将模拟数当成实测或将推理细项重复收费。
4. 语义验收覆盖核心需求、关键约束、未决阻断和引用链，同时验证冻结、独立评审、退回与签收路径。若指标改善但闭环质量下降，应回退候选方案并重新测量。
5. 真实试验先取得预算授权，上线前先冻结价目版本和上限，分开进行冷缓存、暖缓存及模型随机性复测。

本阶段停在统计和设计，待确认后再实施 4.2。
