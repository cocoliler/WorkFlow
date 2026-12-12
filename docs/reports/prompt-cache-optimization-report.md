# 4.2 Prompt 缓存优化验收

同一会话内发生重复调用的三个离线场景中，公共前缀中位数由 **454–617 字节**增至 **8,845–9,511 字节**。六个场景的 156 次模拟请求在优化前后的调用数、输出校验结果和评审结论相同。完整输入的本地估算由 **694,030** 增至 **723,834 Token（+4.3%）**。本阶段没有调用真实模型 API，实际缓存命中、扣费及真实模型输出质量仍为未知。

## 参考机制

| 来源 | 已核对的实现或规则 | TW2 的采用方式 |
| --- | --- | --- |
| Codex Agent Loop | 公开文章说明模型采样与工具结果的迭代，以及保持共同前缀的原因。工具描述、初始说明和历史顺序变化都会影响匹配。 [官方技术文章](https://openai.com/index/unrolling-the-codex-agent-loop/) | 固定规则先发送，单独追加可验证的重试诊断。 |
| Codex 公开源码，`065e18b04021008e2e7d504db8dc50275f589f73` | `ModelClient::build_responses_request` 组装工具、指令及输入，`prompt_cache_key` 按策略选择。客户端比较完整工具定义等非 input 属性。仅当前请求延续前一次已知的输入和响应项时，`ModelClientSession::get_incremental_items` 才可提供增量。测试覆盖工具规范变化和 WebSocket 续传元数据。 [客户端](https://github.com/openai/codex/blob/065e18b04021008e2e7d504db8dc50275f589f73/codex-rs/core/src/client.rs) · [测试](https://github.com/openai/codex/blob/065e18b04021008e2e7d504db8dc50275f589f73/codex-rs/core/src/client_tests.rs) · [用量归集](https://github.com/openai/codex/blob/065e18b04021008e2e7d504db8dc50275f589f73/codex-rs/core/src/state/turn_token_usage.rs) | 稳定字段、数组顺序和版本标识。继续发送 DeepSeek 所需的完整 messages。 |
| Claude Code 与 Anthropic API | Claude Code 文档把缓存列为成本控制手段。Anthropic API 的缓存匹配依工具、system、messages 顺序和可用缓存边界，单列读取与写入用量，受有效期与最低长度影响。Claude Code 内部具体边界选择缺少公开源码。 [Claude Code 成本](https://code.claude.com/docs/en/costs) · [Anthropic API 缓存](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) | 借用稳定与动态分区，DeepSeek 请求使用现有标准消息字段。 |
| DeepSeek | 硬盘缓存自动启用，只有匹配已落盘的完整前缀单元才能复用。首波并行请求可能发生在缓存写入之前。输入按命中与未命中两档计费，分别读取 `prompt_cache_hit_tokens` 和 `prompt_cache_miss_tokens`。 [硬盘缓存](https://api-docs.deepseek.com/zh-cn/guides/kv_cache/) · [接口](https://api-docs.deepseek.com/api/create-chat-completion/) · [价目](https://api-docs.deepseek.com/quick_start/pricing/) | 复用原有 Provider 计量、并行度和价格表。没有预热调用。 |

## 从请求到校验

| | 优化前的请求 | 优化后的请求 |
| --- | --- | --- |
| 正常 | system 内夹入可见 seq、草稿目标、旧需求 ID、含角色／Issue 动态枚举的 Schema，随后发送完整 RoleRequest JSON。 | `[system(L0,L1), user(L2,L3)]`。相同输出模型的固定 Schema 不随快照变。业务数据和允许值序列排在固定规则之后。 |
| 结构校验重试 | `[system, user(诊断), user(任务)]`，断点在完整任务正文前。 | `[system, user(同一任务), user(诊断)]`。重试直接复用首次的两个消息。 |
| 数据变化 | 议题或引用编号变化可在角色规则开头打断前缀。 | 用户、草稿和企业规则更新时按有效快照重建 L2/L3。结构版本、角色规则及策略版本变化触发固定前缀更新。 |

动态允许值继续携带在任务 JSON。Reviewer 的 Issue 覆盖规则和其他约束仍由服务器执行，包括草稿身份和证据合法性。发言与整合按原合同选用普通或工作稿输出模型。首稿的模板策略与正式候选的双层 Schema 均有保留。稳定区、序列化顺序、校验映射和版本更新规范已写入开发文档。 [开发说明](../development/cache-friendly-prompt-builder.md)

## 离线性能

对比阶段 4.1 保存的 SimulationProvider JSONL 基线与本阶段运行。同一基准脚本、六组固定输入、模拟 Provider、独立 SQLite。大型项目触发方案评分，多轮整改两次提交退回，频繁修改与长历史覆盖输入版本更新。表中的公共前缀来自同会话、角色、任务类型及模型的相邻请求，长度为紧凑 messages JSON 的 UTF-8 字节。估算单位采用 bytes ÷ 4，独立取整。首次请求和没有重复任务的场景无配对样本。

| 场景 | 调用数，两版相同 | 估算输入 Token，前 → 后 | 可比较样本 | 前缀中位数 B，前 → 后 | 最终评审，两版相同 |
| --- | ---: | ---: | ---: | ---: | --- |
| 简单内部工具 | 9 | 34,541 → 36,404 | 0 | — | 建议修订 |
| 中型审批 | 9 | 35,827 → 37,691 | 0 | — | 建议修订 |
| 大型项目及权衡 | 11 | 44,622 → 46,779 | 0 | — | 建议修订 |
| 两次定向整改 | 19 | 90,190 → 93,219 | 10 | 616.5 → 8,844.5 | 通过 |
| 频繁修改 | 27 | 109,302 → 114,638 | 18 | 453.5 → 9,511 | 通过 |
| 长历史 | 81 | 379,548 → 395,103 | 72 | 473.5 → 9,511 | 通过 |

长历史按任务类型拆分，定向回应为 462 → 5,817 B，Host 整合为 324 → 6,122 B，Reviewer 复核为 719 → 8,320 B，每类各有 8 个配对。定向整改场景的两条同类回应前缀中位数为 451 → 8,844.5 B。独立并行与快照隔离由自动化用例验证，离线比较没有逐一控制并行任务的完成顺序。

另用相同的人工构造 RoleRequest 和诊断对比首次请求与重试。旧结构公共前缀为 6,549 B，首次请求为 7,110 B。新结构公共前缀为 8,945 B，首次请求为 8,946 B。差 1 B 对应序列化数组的闭括号。六组正常模拟基准两边均为零无效输出及零结构重试，强制非法 JSON、非法引用与缺少字段的修复结果由回归测试验证。

两版的固定 Schema 估算字节从 679,089 降至 630,901，系统说明从 629,306 增至 757,630。首稿过去覆盖了通用说明，现在也接收 L0。固定条件说明以及任务端显式约束带来了额外字节。原证据、草稿内容和历史投影未压缩。冷请求可能承担更大的未命中输入。本地模拟耗时只反映本机进程执行，未作为 API 时延或成本收益证据。

没有真实 API 请求或新增账单。真实输入、输出和缓存两档 Token、命中率、API 延迟、费用和专业语义质量均缺少实测值。MockTransport 验证了请求顺序、JSON 协议、用量解析、重试以及冻结稿最终签收。模拟 Provider 按任务契约生成固定结果，其评审一致性只验证流程。

### 复现

使用阶段 4.1 源码或已保存基线产出前一组 JSONL，在本阶段代码上产出后一组 JSONL。对比工具只输出统计摘要，可加 `--task-kind response`、`integration` 或 `review` 分析特定任务。

```powershell
.venv/Scripts/python.exe -m scripts.benchmark_context_usage --output .tmp/phase42-context.jsonl
.venv/Scripts/python.exe -m scripts.compare_prompt_prefixes .tmp/phase41-context-final.jsonl .tmp/phase42-context.jsonl
```

## 自动化验收与变更文件

| 测试 | 结果 |
| --- | --- |
| `python -m unittest discover -s tests` | 153 通过 |
| `python -m unittest discover -s backend/tests` | 82 通过 |
| `python -m unittest discover -s spec_handoff/tests` | 53 通过 |
| `node --test frontend/tests/discussionTimeline.test.mjs` | 6 通过 |
| 前端生产构建 | TypeScript 和 Vite 通过 |

测试覆盖固定模板和序列化稳定性、动态 Issue、角色与 Schema 更新、企业规则和输入版本更新、不可信历史正文的消息角色、跨会话和并行工作稿投影、校验重试、来源与角色约束、首稿、定向回应、整合、评分、冻结、独立复核、签收及规格导出。

| 文件 | 用途 |
| --- | --- |
| [contracts.py](../../backend/roles/contracts.py)、[prompt_builder.py](../../backend/roles/prompt_builder.py) | 固定规则、固定 Schema 与确定性任务序列化 |
| [runner.py](../../backend/roles/runner.py)、[telemetry.py](../../backend/roles/telemetry.py) | 末尾诊断、版本和哈希、缺失缓存用量计数 |
| [test_prompt_telemetry.py](../../tests/test_prompt_telemetry.py)、[test_role_contracts.py](../../tests/test_role_contracts.py) | 稳定性、版本、隔离及动态校验契约 |
| [test_discussion_agent_execution.py](../../tests/test_discussion_agent_execution.py)、[test_host_working_draft.py](../../tests/test_host_working_draft.py)、[test_initial_outline.py](../../tests/test_initial_outline.py) | 实际生产请求格式的模拟 transport、首稿修复以及旧开题路径回归 |
| [compare_prompt_prefixes.py](../../scripts/compare_prompt_prefixes.py)、[开发说明](../development/cache-friendly-prompt-builder.md)及本报告 | 可复现的离线比较、维护及验收说明 |

## 已知限制与 4.3 条件

- 静态 Schema 删去了随任务变化的枚举和 Reviewer 复核数组长度限制，准确范围由任务数据及原校验器确定。真实模型可否同样遵守这些提示，需要获授权后用成对场景验证合法输出率、专业质量与重试成本。
- 本地前缀相等只证明字节结构相容。实际模型输入序列、分词、缓存落盘、授权域及计费需要 Provider 数据确认。缺少缓存用量或价格时须保留未知值。缓存限制受企业数据政策和服务商能力约束。
- 现有消息重复、语义检索、上下文压缩、按需历史加载、模型路由和企业配置属于后续工作。阶段 4.2 的离线及契约验收已通过，可以提交阶段 4.3 审议。真实缓存收益和质量没有完成实测，后续执行须待用户确认。
