# P1-1 动态预算与上下文管理 + P1-2 增量执行与产物复用 补强报告

日期：2027-01-01　范围：针对优先级核查中两项「部分完成」的差距逐条补强。

## 一、P1-1 动态预算与上下文管理（65% → 约 80%）

原差距：① 静态系数估算（12000 tokens/调用、3 bytes/token），无真实 tokenizer/按模型校准；② 压缩为确定性截断而非摘要；③ 无在线耗时自适应与成本面板。

### 实现

1. **内容感知 token 估算与在线校准**（`backend/execution/token_meter.py`）
   - `estimate_text_tokens`：按字符类别估算（CJK ≈1 token/字、英文词 ≈4 字符/token、数字 ≈3 字符/token、空白按 4 字符/token），不再把提示词字节统一除以 3；`estimate_prompt_tokens` 覆盖消息、`tool_calls` 参数与工具 schema，并乘上按模型学习的校准系数（限制在 0.4–3.0）。
   - `update_calibration`：每次真实模型回执后用 `实际输入 token / 估算 token` 做 EWMA（0.65/0.35）更新。
   - `Budget`（`delegation.py`）新增 `model_name`、`latency_ms`、`calibration`、`calibration_samples` 与 `observe_model_call()`；子会话 `reserve()` 继承父会话的模型名、校准系数与延迟基线。
2. **在线耗时自适应**
   - `Budget.time_pressure()`：按观测平均耗时 × 剩余模型调用次数 与 剩余期限（毫秒）之比计算时间压力（已修正 ms/秒单位混用）；`adaptive_output_cap(cap)` 在压力 >1 时按比例收缩单次输出上限（下限 256 token，避免输出被压死）。
   - `real_runtime._run_model`：输出上限改由估算 token 余额推导，并在时间压力 >1 时收缩；压力 >1 时上下文压缩阈值提前到 80%，降低单次调用耗时与超时风险；`model.started` 载荷新增 `estimated_context_tokens`、`context_calibration`、`time_pressure`。
3. **压缩改为确定性历史摘要**
   - `_summarize_history(messages)`：压缩时把被丢弃的历史工具调用整理为结构化 `earlier_actions`（tool / target（deliverable_id 等）/ status / detail（sha256 前缀、问题码或消息））与 `earlier_action_count`，保留最多 30 条；冻结的两条系统/用户消息、最近工具结果、验证失败、家长提示与工作区状态均保留。
   - 触发条件同时参考字节口径与内容估算口径（时间压力大时按 80% 阈值提前压缩）；`agent.context.compacted` 事件新增 `estimated_tokens_before/after`、`summarized_actions`、`time_pressure`。
4. **用量与成本面板**
   - 费率可配置：默认内置 deepseek-chat/deepseek-reasoner 参考费率与兜底费率，可用 `FLOWSTUDIO_MODEL_RATES`（JSON）或 `FLOWSTUDIO_PRICE_INPUT_PER_MILLION` / `FLOWSTUDIO_PRICE_OUTPUT_PER_MILLION` 覆盖；`estimate_cost_usd` 对缓存命中的输入按更低价计费。
   - `model.completed` 载荷新增 `estimated_cost_usd`；`journal.usage_summary` 汇总该 Run 全部 `model.completed` 回执（调用次数、输入/输出/总 token、估算成本、按模型分组），`journal.snapshot` 增加 `usage` 字段。
   - 前端 `RunActivity`：运行头部显示「N 次模型调用 · 输入/输出 token · 估算成本 $」，单条模型活动显示该次估算成本；`runEvents.ts` 新增 `formatUsd`/`usageSummaryText`/`modelUsageCost`（新增 `frontend/tests/usageView.test.mjs`）。

### 仍存在的差距

- 校准为**运行内在线学习**（随会话结束丢失），尚未按模型跨 Run 持久化；估算仍是启发式而非真实 tokenizer。
- 压缩为确定性抽取式摘要，不是模型生成的语义摘要；摘要条目与详情长度有上限。
- 耗时自适应作用于输出上限与压缩阈值，未做全局调度/并发自适应；成本为按配置费率的估算，未接入账单对账，前端只有汇总面板无历史趋势图。

## 二、P1-2 增量执行与产物复用（60% → 约 78%）

原差距：① 无跨 Run 内容寻址产物缓存（同任务再跑仍重新调模型）；② 下游按依赖重跑；③ 复用主要是运行内断点恢复。

### 实现

1. **确定性指纹**（`backend/execution/artifact_cache.py`）
   - `fingerprint()` 只纳入影响输出的稳定输入：项目 ID、节点（node_id/source_task_id/objective/acceptance_criteria/引用需求内容/output_ports/完整 task_context 含冻结契约与设计上下文）、静态检查配置、输入产物（port、node_id、deliverable_id、sha256，排序后）、冻结来源版本（spec/plan/package/workflow hash）、绑定模型 `model_ref` 与执行 profile、前端资产版本。
   - 显式排除随机 artifact id、候选路径、输入顺序与未被引用的需求，避免「同任务因随机 ID 变化而缓存失效」。
2. **文件系统内容寻址缓存**
   - 目录 `<root>/artifact-cache/<fp[:2]>/<fp>/index.json + artifacts/<sha256>`；写入原子替换，`lookup` 每次校验索引结构、文件大小与 SHA-256，损坏/缺失一律按 miss 处理；条目数超过 256 按最旧裁剪。
3. **服务集成：跨 Run 复用与返工策略**（`service.py`）
   - 真实模型 profile（含委派）节点在执行前计算指纹并查缓存：命中则把已验证产物写入当前节点工作区（沿用候选命名、再次校验摘要），发出 `artifact.cache.hit` 事件，**不调用模型**；提交/契约等静态验收与五层验收仍会照常执行以确保产物当前仍成立。
   - 节点成功后把最终产物写入缓存并发出 `artifact.cache.stored`；`FLOWSTUDIO_DISABLE_ARTIFACT_CACHE=1/true` 可整体关闭；fixture profile 与 Git 基线修改模式不缓存。
   - 返工目标标记：`_prepare_attempt` 为返工作用域内节点写入 `rework_target`（是否为本轮失败的定向节点）。**被定位为失败的节点强制重跑模型**（避免命中旧失败产物），**下游节点若输入未变则允许命中缓存**，实现增量下游复用而不是每次全部重新调用模型。
   - 缓存写入失败不影响执行结果；缓存命中仍保留产物摘要校验与现有证据/审计链。

### 仍存在的差距

- 缓存粒度为**节点级最终产物**，不缓存节点内部工具轮的中间工作；复用需要节点 `node_id`、冻结版本等完全一致（重命名任务或跨项目不会命中）。
- 节点一旦成功即写入缓存（在最终五层验收之前），若产物后续被验收否决，新一轮会先复用再由返工目标绕过规则修正；尚无「验收通过后才提升缓存」或手工失效接口。
- 下游复用依赖指纹命中，未做图级的依赖失效传播可视化和缓存命中率统计面板。

## 三、测试与验证

新增/扩展测试：

- `tests/test_token_meter.py`：CJK/ASCII/数字估算；消息+工具估算与校准系数上下限；EWMA 校准学习；Budget 延迟/压力/输出上限收缩/已过期压力/子会话继承；费率、缓存命中费率与环境变量覆盖；用量汇总（忽略失败/不合法回执、按模型分组）；确定性压缩摘要（`earlier_actions`、`earlier_action_count`、事件指标、重复压缩确定性）；`journal.usage_summary` 读取持久化 `model.completed` 事件。
- `tests/test_artifact_cache.py`：指纹稳定/失效矩阵；存储-读取-覆盖往返与摘要不匹配拒绝；篡改正文/索引后 miss、非法指纹拒绝；服务缓存辅助方法（策略、返工标记、物化候选命名、重复物化保护、损坏条目不落半成品）。
- `tests/test_artifact_cache_integration.py`：真实服务 + 离线模型替身端到端——首轮运行调用模型 1 次并写入 `usage`（token/成本与模型分组）；**第二轮相同运行命中缓存、模型调用次数不增、产物摘要一致、`artifact.cache.hit` 事件与 `usage.model_calls == 0`**；设置 `FLOWSTUDIO_DISABLE_ARTIFACT_CACHE=1` 后第三轮重新调用模型。
- `frontend/tests/usageView.test.mjs`：成本字段校验、金额格式化、用量摘要文本。
- 既有测试 `tests/test_real_execution_api.py` 的取消场景在缓存默认开启后需显式禁用缓存以进入模型传输（已加注释与设置），复跑通过。

验证结果：

- 新增测试 `test_token_meter.py`、`test_artifact_cache.py`、`test_artifact_cache_integration.py`：**12 passed**（含端到端缓存复用）。
- 回归：`tests/test_layered_acceptance_loop.py`、`tests/test_real_execution_api.py`、`backend/tests/test_execution_fixes.py` 与新增测试合计 **86 passed**（独立 `--basetemp`）；`tests/test_native_delivery.py` 两个含返工修复的用例通过（证明缓存不会阻止失败节点修复）；`tests/test_real_execution_runtime.py` 保持既有的 26 passed / 8 基线失败，无新增失败。
- 前端：`node --test tests/usageView.test.mjs tests/executionEvents.test.mjs` 17 passed；`tsc --noEmit` 与 `vite build` 通过。

## 四、客观评分更新

| 维度 | 补强前 | 补强后 | 依据与扣分 |
| --- | --- | --- | --- |
| P1-1 动态预算与上下文管理 | 65% | **约 80%** | 内容感知估算 + 在线校准 + 时间压力自适应输出上限/压缩阈值 + 确定性历史摘要 + 运行用量成本面板与可配置费率；扣分：校准不跨 Run 持久化、非真实 tokenizer、摘要为抽取式、成本为估算且无历史趋势/账单对账、无全局调度自适应。 |
| P1-2 增量执行与产物复用 | 60% | **约 78%** | 跨 Run 内容寻址产物缓存（指纹稳定/完整性校验/可关闭）+ 返工目标强制重跑与下游未变输入缓存复用 + 端到端测试证明第二条相同运行 0 次模型调用；扣分：节点级粒度不含工具轮中间复用、依赖 node_id/冻结版本一致、缓存早于最终验收写入且无手工失效/命中率面板。 |
| 总体（核查表加权） | 7.7/10 | **约 8.1/10** | 两项部分完成项补齐核心差距后，整体评估进入 8 分区间；P0 与前端/浏览器项维持既有边界（TS/构建隔离、完整 axe 等仍待补）。 |
