# 上下文管理效率专项：规划与执行阶段

审计日期：2027-01-01。范围：规划器输入预算与分阶段材料、执行节点契约注入、上游代码读取、工具结果历史和跨节点知识传递。

## 1. 问题复现与根因

### 1.1 规划阶段：字节被当成 Token，修复轮提前判超限

真实器材台账项目的一份规划作业（本地运行库 `planning_jobs.id=cf51c69c-09b8-4cc1-a63d-4d4ed7b06ffe`）在加入详细的数据库结构与开发约束后失败，错误为 `MODEL_BUDGET: 剩余 Token 预算不足以预留本次请求`。但该作业第一次请求的供应商回执只有 **5,672 prompt + 3,587 completion = 9,259 Token**，提示材料仅 **16,794 字节**（其中 `planning_constraints` 1,808 字节、规格正文 8,648 字节、TaskProposal Schema 5,097 字节）。

原因在于 `backend/planning/pm/planner.py::estimate_input_tokens` 直接把消息的 UTF-8 字节数当作 Token：

| 步骤 | 旧估算（字节=Token） | 新估算（3 字节≈1 Token） |
| --- | ---: | ---: |
| 首次请求输入 | 20,013 | 约 6,683 |
| 首次预留（+8,192 输出） | 28,205 | 约 14,875 |
| 首次实际结算 | 9,259 | 9,259 |
| 修复请求输入（含 8,192 字节上次回复预览） | 约 26,620（用户消息） | 约 8,884（用户消息） |
| 修复预留 | 约 34,812 > 剩余 30,741，拒绝 | 约 17,076 < 30,741，放行 |

同时，分阶段规划在模块阶段把**完整冻结工程契约**原样塞进每个工作包的材料。最大 16 KB 的契约里，大部分表、接口、职责属于其他模块，却被每个模块重复序列化；同一工作包有多个设计模块时，`requirement_sources`、`global_requirements`、`spec_constraints` 和 `source` 也在每个切片里重复出现。

### 1.2 执行阶段：硬上限远高于预算，历史全文每轮重发

执行节点 `DEEPSEEK_BUDGET` 的基线额度为 `6 × 12,000 = 72,000 Token`（每个上游输入再补 8,000）。`MAX_CONTEXT_BYTES=131,072` 对应的压缩阈值约 43,562 Token，远高于节点总预算。结果是压缩尚未触发，节点预算已被每轮累计的上下文耗尽。

`scripts/benchmark_context_management.py` 模拟了一个服务入口节点：6 个约 14.4 KB 的上游业务模块，逐轮 `read_content` 后写出并提交，节点预算 120,000 Token。在改动前的提交 `04d0a15` 上运行三次，三次均未完成开发即失败：

| 指标（3 次运行一致） | 改动前 | 改动后 |
| --- | --- | --- |
| 结果 | 全部 `FAILED` / `TOKEN_BUDGET_EXCEEDED` | 全部 `SUCCEEDED` |
| 模型调用次数 | 6（第 7 次无法发出） | 7（完成写入与提交） |
| 累计提示字节 | 261,070 | 184,577（−29.3%） |
| 峰值提示字节 | 83,584 | 29,981（−64.1%） |
| 已报告总 Token | 87,165（仅 6 次、未完成） | 61,702（7 次、完成） |
| 历史裁剪次数 | 0 | 5 |
| 首轮下发的大纲字节 | 2（空数组） | 6,432 |

改动前第 7 次请求需要约 99 KB 提示（约 3.3 万 Token），剩余额度已不足以覆盖上下文加输出，直接抛 `TOKEN_BUDGET_EXCEEDED`。另外，每个节点每轮还会重复携带最多 16 KB 的完整工程契约、按原始大小返回的 `read_content` 全文，以及没有任何结构摘要的上游文件。

## 2. 参考实践与取舍

查阅时间 2027-01-01。以下判断用于本轮设计，不直接引入新模型调用或外部依赖。

| 来源 | 关键做法 | 本轮取舍 |
| --- | --- | --- |
| Anthropic《Effective context engineering for AI agents》（2025-09-29） | 目标是「最小的高信号 Token 集合」；上下文是有限资源，随长度增加会出现召回下降；推荐即时检索（保留轻量标识符，运行时按需加载）、压缩、结构化笔记与子代理隔离。 | 上游大文件先给确定性大纲（签名/行号/键结构），正文按需 `read_outline` / `read_lines` / `read_content` 获取；不把整个上游源码预置进提示。 |
| Anthropic 上下文编辑（`clear_tool_uses_20250919`） | 上下文增长超过阈值时清理最旧的工具结果并留下占位，近期结果保留；前提是旧工具结果处理完就不再需要。 | 采用确定性「老化」：只处理较早轮次的 `read_content`，保留最近一轮全文；占位不是空文本，而是可继续定位的 sha256 + 大纲 + 行号。 |
| OpenAI Codex Agent Loop 与压缩文档 | 工具定义、指令和早期对话的稳定顺序有利于前缀缓存；压缩是一次 handoff；工具输出过长时截断并显式标注；自动压缩阈值与上下文窗口绑定。 | 保留系统提示与冻结任务消息不动；只在超过软阈值时批量缩短旧工具结果；大纲由宿主生成，零模型调用；仍保留现有 `_compact_context` 作为 131 KB 硬上限的兜底。 |
| Claude Code / OpenCode 的压缩与工具截断实践 | 区分近期状态、冻结输入和较旧工具输出；保留受保护结果；工具返回 token 高效的信息。 | 与 R3 的既有方向一致：冻结消息、最新验证诊断、近期读取不丢；只裁剪已过时且可重新获取的正文。 |
| DeepSeek 上下文缓存文档 | 前缀完全匹配时命中硬盘缓存，命中仍计入逻辑用量与上下文限制。 | 稳定前缀由系统消息、任务 JSON 和工具定义组成；裁剪在单轮内批量发生，之后若干轮不再改动已裁剪前缀；实际命中率仍以供应商 usage 为准。 |

结论：本轮不需要模型摘要或新的子代理来「省上下文」。在 16 KB 单产物和 8–10 轮以内的节点里，**精确的 Token 估算 + 按包裁剪契约 + 结构化大纲 + 历史工具结果老化** 已经能以零额外模型调用解决主要浪费，并且完全可离线回归。

## 3. 实现设计

| 建议 | 落点 | 行为 |
| --- | --- | --- |
| 准确的规划预算 | `backend/planning/pm/planner.py` | `estimate_input_tokens` 改为按 UTF-8 字节每 3 字节折 1 Token（另加每消息 8 的固定开销），与执行侧 `_context_tokens` 同口径；保留 `MAX_BODY_BYTES` 和模型上下文窗口检查。 |
| 上游模块接口摘要 | `backend/planning/pm/staged_contracts.py::scoped_contract` | 契约按工作包裁剪：本包拥有的表/API/状态保留完整定义；直接上游模块保留完整接口（职责、导出、依赖）；其他模块只保留包 ID 与导出符号，用于避免重复实现；表字段对非所属模块只留名称与类型；全局时间格式与全部状态枚举保留；架构说明限制 800 字节；附带 `content_hash` 与 `scope`。 |
| 规划模块材料去重 | `backend/planning/pm/staged.py` | 模块阶段使用契约切片；`requirement_sources`、`global_requirements` 合并后只随工作包发一次；`spec_constraints`（与 `global_constraints` 重复）和每个切片的 `source` 移除；`source` 提升为工作包级唯一字段。 |
| 函数签名提取 | 新增 `backend/execution/outline.py` | Python 用 AST 提取导入、短常量、类/异步函数签名、方法签名、文档首行与行号，不包含函数体；JSON 提取两层键结构；HTML 提取标题、元素 id、脚本函数与 `/api` 路径；统一限制 2,400 字节，超出时截断并标记。 |
| 依赖文件按需读取 | `backend/execution/real_runtime.py` | 新增 `read_outline(source_kind, id)` 与 `read_lines(source_kind, id, start_line, line_count)`；`read_lines` 限制最多 80 行/4,000 字节并返回总行数；`read_content` 保留全量语义；三者共享候选/输入解析、SHA 校验、凭据检查与重复读取引用。 |
| 跨节点共享工程知识 | `backend/execution/real_runtime.py` | 节点启动时读取已验证的上游产物，若体积 ≥1,500 字节且大纲不超过原文 60%，把 `{id, deliverable_id, sha256, size_bytes, outline}` 放进任务 `input_outlines`（每个节点总计 ≤8,000 字节）。下游无需先读完整上游文件即可知道签名/结构，再按需取行段。 |
| 契约只注入相关切片 | `backend/execution/real_runtime.py` | 提示词中的 `engineering_contract` 改用 `scoped_contract`；完整契约仍保留在 `WorkspaceTools` 与 IR 的 `task_context` 中，提交时继续执行建表归属、导出符号重复与时间格式检查。 |
| 上下文压缩与历史裁剪 | `backend/execution/real_runtime.py` | 每轮模型调用前若提示超过 24,000 字节，把除最近一轮外的旧 `read_content` 工具结果替换为 `{aged:true, sha256, size_bytes, kind, outline, note}`；裁剪后若仍超过软阈值，再按时间顺序把更早的已老化大纲压缩为仅含身份与重新获取提示的摘要，避免多输入节点累积大纲；同步失效对应的 `visible_reads` 引用，触发 `agent.context.trimmed`（`model_calls: 0`）；131 KB 硬上限的 `_compact_context` 继续保留。 |
| 观测与界面 | `backend/observation/native.py`、`frontend/src/execution/runEvents.ts`、`RunActivity.tsx` | 效率投影新增 `context_trim_events`、`trimmed_tool_results`；前端技术事件集合与中文标签补充「裁剪历史工具结果」。 |

另外修正了一个与读取工具并存的既有参数校验缺口：修订已有候选时省略 `expected_sha256` 原先被当作参数键不匹配，导致同批 `submit` 仍可提交旧候选。现在该情况按 `CANDIDATE_CONFLICT` 返回当前 SHA，并延迟同批提交，符合既有测试意图。

## 4. 量化结果

### 4.1 执行基准

命令（在目标检出根目录运行）：

```powershell
.\.venv\Scripts\python.exe -B scripts\benchmark_context_management.py --repeat 3
```

在改动前提交 `04d0a15` 的归档副本上运行同一脚本，结果见 §1.2 表格：基线三次全部在写入前耗尽预算，改动后三次全部完成；峰值提示字节下降 64.1%，累计提示字节下降 29.3%，完成全部 7 次调用的总 Token 仍低于基线未完成时的用量。该基准使用脚本模型替身，按与运行时估算相同的 3 字节≈1 Token 口径报告用量并计入输出，不代表真实服务端计费；真实模型的缓存命中、时延与质量影响留待有凭据的对照测试（见 §6）。

### 4.2 规划预算回归

`tests/test_context_management.py::test_detailed_constraints_do_not_trip_planning_budget_on_repair` 复现了详细数据库结构与开发约束下的修复轮：首轮返回 9,000 字符无效回复（结算 9,259 Token），修复提示约 24 KB。旧估算需要预留约 3.5 万 Token 而失败，新估算约 8.9K 输入 + 8,192 输出通过，最终候选生成成功。`test_build_prompt_with_detailed_constraints_stays_below_context_window` 同时锁定普通详细约束提示的折算结果。

### 4.3 契约切片

以 8,613 字节的定义为例：`scoped_contract` 对 `frontend` 输出 5,896 字节（−31.5%），对 `api` 输出 6,655 字节（−22.7%），对拥有大部分表与枚举的 `core` 输出 8,015 字节（−6.9%）；单元测试中的跨模块大契约在 API 视角下降至原定义的 60% 以下。真正的收益随表/接口分布在多个工作包而增大。

## 5. 测试闭环

- 新增 `tests/test_context_management.py`（12 项）：规划估算与修复轮预算、契约切片语义与体积、Python/JSON/HTML 大纲、较大源码的截断、六模块服务入口的预算内完成与老化结果、`read_outline`/`read_lines` 按需读取与非法参数恢复、契约切片提示与宿主违规拦截、旧工具结果只替换较早轮次、输入大纲过滤与总量上限。
- 调整并修复了 `tests/test_real_execution_runtime.py` 中因近期行为演进已过期的断言（可恢复的工具拒绝、上下文硬上限、修复预留、契约切片），以及 `tests/test_staged_planning.py` 的契约切片断言。
- 已运行：`tests/test_context_management.py`、`tests/test_real_execution_runtime.py`、`tests/test_staged_planning.py`、`tests/test_engineering_contract.py`、`backend/tests/test_execution_fixes.py`、`tests/pm_core`、`tests/test_prompt_telemetry.py` 等。`tests/test_engineering_plan_package.py::test_simple_todo_package_is_flat_and_compatible_with_execution_preparation` 仍为既有基线失败（旧 fixture 的 `target_path: null` 与当前 schema 不符），本轮未改动。
- 已知环境波动：本机 SQLite 在部分并发/全量用例中偶发 `attempt to write a readonly database`，复跑单测通过；与本次逻辑无关。

## 6. 残余风险与后续

1. 本轮基准测量的是请求字节和脚本报告用量，不是真实模型的缓存命中、时延与费用；`3 字节≈1 Token` 在英文/代码密集输入上略保守、在极端符号串上可能略乐观，建议用真实 DeepSeek 回执校准 `INPUT_BYTES_PER_TOKEN`。
2. 大纲是有损摘要，可能省略正文里的关键业务规则；实现上通过保留行号、`read_lines` 与最近一轮全文降低影响，但仍需真实模型对照验证修复率与一次通过率。
3. 老化会改写较早消息，可能使该位置之后的 KV 前缀缓存失效；由于裁剪成批发生且省下的输入 Token 远大于一次前缀重建成本，预计净收益为正，需用真实缓存命中字段复核。
4. 模型摘要压缩本轮未启用（保持零额外模型调用）；若后续节点轮次进一步增加，可在压缩兜底路径上再评估带冻结字段的摘要。
