# 本机运行监测记录

监测开始：2026-12-24 09:53:36 +08:00  
监测范围：本机 `127.0.0.1:8000` 后端进程、`backend/.data/discussions.sqlite3` 中的自适应初稿检查点、角色执行尝试及讨论会话状态。

## 运行基线

- 后端已于 2026-12-24 09:43:02 +08:00 重启，进程 PID `70396`（工作进程 PID `63188`）。
- 讨论会话：`0dd4ba3b-6aa2-455f-a8b3-dae0455ae7b1`。
- 输入版本 `v1` 的初始初稿在恢复后于 09:44:20 完成；原先跨章节重复 ID 的阻塞已通过新逻辑修复。
- 输入版本 `v2` 的增量初稿于 09:49:36 完成，修复记录包含一次 `scope` 的来源引用补全。

## 错误记录

### 2026-12-24 09:49:58 +08:00｜architect 输出连续两次校验失败

- 会话：`0dd4ba3b-6aa2-455f-a8b3-dae0455ae7b1`
- 轮次：第 2 轮，输入版本 `v2`
- 逻辑任务：`0dd4ba3b-6aa2-455f-a8b3-dae0455ae7b1:r2:statements:architect:5`
- 角色/任务：`architect` / `statement`
- 第 1 次尝试（09:49:37–09:49:50）：
  - 错误码：`invalid_output`
  - 诊断：`extra_forbidden at objections/1`
- 第 2 次尝试（09:49:50–09:49:58）：
  - 错误码：`invalid_output`
  - 诊断：`objection owner_role outside the topic's allowed_roles`
- 当前任务允许角色：`product`、`architect`、`designer`。
- 影响：architect 未产出本轮发言，会话保持 `discussing` / `waiting_for=role_results`，待处理任务仍为上述 architect statement，等待用户点击重试或后续处理。
- 恢复：用户重试后，architect 第 3 次尝试于 09:54:13–09:54:25 成功，发言已写入消息 `seq=12`；系统随后自动派发 challenger 任务。

### 2026-12-24 09:56:15 +08:00｜v3 challenger 输出缺少关闭条件

- 会话：`0dd4ba3b-6aa2-455f-a8b3-dae0455ae7b1`
- 轮次：第 3 轮，输入版本 `v3`
- 逻辑任务：`0dd4ba3b-6aa2-455f-a8b3-dae0455ae7b1:r3:challenge:challenger:10`
- 角色/任务：`challenger` / `challenge`
- 第 1 次尝试（09:56:07–09:56:15）：
  - 错误码：`invalid_output`
  - 诊断：`missing at objections/3/verification`
- 恢复：系统自动重试，第 2 次尝试于 09:56:15–09:56:22 成功；任务继续进入后续 host scoring 和 stance 阶段。

### 2026-12-24 09:57:11 +08:00｜v3 host integration 连续两次校验失败（当前待处理）

- 会话：`0dd4ba3b-6aa2-455f-a8b3-dae0455ae7b1`
- 轮次：第 3 轮，输入版本 `v3`
- 逻辑任务：`0dd4ba3b-6aa2-455f-a8b3-dae0455ae7b1:r3:integration:host:15`
- 角色/任务：`host` / `integration`
- 第 1 次尝试（09:56:44–09:56:56）：
  - 错误码：`invalid_output`
  - 诊断：`extra_forbidden at draft_decisions/0`
- 第 2 次尝试（09:56:56–09:57:11）：
  - 错误码：`invalid_output`
  - 诊断：`draft decision must reference an available suggestion from the current revision`
- 影响：两次尝试均已用尽。会话停在 `discussing / waiting_for=role_results`，participant `host` 标记为 `failed`，pending integration 任务仍未完成，需要用户重试后再继续。
- 恢复：用户于 09:57:44 重试，host integration 第 3 次尝试于 09:57:44–09:57:54 成功；系统随后进入 host draft 生成任务。

## 运行进展

- 09:54:25：`v2` architect 重试成功。
- 09:54:33：`v2` challenger 成功。
- 09:54:34：会话提出澄清问题（消息 `seq=14`），进入等待用户输入。
- 09:55:48：用户提交澄清回答，输入版本更新为 `v3`。
- 09:55:58–09:56:06：`v3` product、designer、architect 三条 statement 均一次成功。
- 09:56:22：`v3` challenger 重试成功。
- 09:56:28：`v3` architect response 成功；09:56:37 host scoring 成功。
- 09:56:37–09:56:44：`v3` architect/designer stance 均一次成功。
- 09:57:44–09:57:54：`v3` host integration 第 3 次尝试成功。
- 09:57:55–09:58:13：`v3` host draft 一次成功。
- 09:58:14–09:58:17：`v3` reviewer 一次成功，会话进入待确认。
- 09:58:34：用户确认当前草稿；09:58:36 会话进入 `completed`，当前无失败任务和 pending 任务。

## 本次运行问题汇总（截至 2026-12-24 10:25 +08:00）

### 1. 已修复：分层初稿章节间复用同一目标 ID

- 首次生成初稿时，`scope` 章节的 `boundaries` 生成了 `bd_acceptance_pending`、`bd_no_planned_assumptions`。
- 后续 `verification` 章节的 `suggestions`、`assumptions` 又复用了这两个 ID，最终整稿校验报 `ambiguous working draft target`。
- 旧逻辑没有识别出冲突所属章节，把异常归到 `plan: final/routing`，并把最终失败误显示为“模型返回的初稿计划格式不正确”。
- 修复：分章生成时检查全局目标 ID；旧检查点恢复时只重试冲突章节；前端补充重复 ID 提示。
- 结果：后端重启后 `v1` 初稿恢复完成，后续会话最终成功签收。
- 代价：`v1` 初稿共调用 20 次、发生 14 次恢复，其中 `plan` 尝试 10 次、`foundation` 3 次、`flows` 2 次、`verification` 2 次，说明模型输出稳定性仍有改进空间。

### 2. 已重试恢复：角色输出校验失败

- `v2` architect 连续 2 次输出校验失败：
  - `extra_forbidden at objections/1`
  - `objection owner_role outside the topic's allowed_roles`
  - 用户手动重试后第 3 次成功。
- `v3` challenger 第 1 次缺少 `objections/3/verification`，系统自动重试后成功。
- `v3` host integration 连续 2 次失败：
  - `extra_forbidden at draft_decisions/0`
  - `draft decision must reference an available suggestion from the current revision`
  - 用户手动重试后第 3 次成功。
- `v3` host initial_outline 曾出现一次 45 秒超时，第 2 次尝试成功。
- 这些失败均已恢复，最终 `v3` 草稿生成、独立评审、用户签收全部成功。

### 3. 当前阻断：已签收规格未通过工程交接门禁

- 当前签收版本：`0dd4ba3b-6aa2-455f-a8b3-dae0455ae7b1-v1`。
- `signed=true`、`review_accepted=true`，但 `handoff_ready=false`、`bundle_ready=false`。
- 两个阻断项：
  - `engineering.platform`：目标运行平台待确认。
  - `engineering.artifact`：软件交付形式待确认。
- 因而正式交接和正式规划被拒绝，错误为：`ENGINEERING_NOT_READY：规格需要通过现有工程门禁并生成交接包`。目前只能做试验性规划。

### 4. 修订流程问题：已签收稿补充交付条件时反复卡在影响分析

- 对已签收 `v1` 发起补充“Web、可部署 Web 应用、离线单机浏览器访问、本地持久化”等条件后，共产生 8 份影响报告：
  - 1 次模型输出无效：`invalid_impact_output`。
  - 7 次为 `needs_clarification`，反复停在“待确认问题”。
  - 最后一次修订提案已于 10:24:40 撤回，当前没有生效中的修订提案。
- 原因一：补充文本包含“后续”“未定”“只有”“不需要”等词时，上下文启发式会把回答判为仍含条件或不确定信息，回退到泛化问题“请确认当前版本要执行的变更、适用范围和前提条件”。
- 原因二：模型多次把旧的受保护技术约束列为“直接替换对象”。当前从已签收候选稿重开的修订来源是 `candidate_revision`，不提供“授权替换受保护硬约束”的确认路径，导致分析继续停留在 `needs_clarification`。
- 原因三：修订说明、旧交付要求、旧技术约束和新补充之间存在语义重叠，模型连续追加了持久化范围、离线边界、交付包形式、目标对象等问题，用户难以判断哪些必须现在决定。
- 改进方向：
  - 对澄清回答中的引用词做豁免，避免“未定”“后续”等旧约束原文再次触发澄清。
  - 为候选稿重开修订提供明确的受保护约束替换授权路径，或直接规定仅更新 `delivery_requirements`、旧约束保持原样。
  - 将影响分析问题按“必须决定”和“可交给工程规划”分层展示，并提供一次性结构化回答表单。

### 5. 非阻断但需要在后续规划前补齐的规格缺口

- 库存查询：查询条件、数据来源、返回字段、展示正确性和无结果处理。
- 借用校验：校验规则、通过/不通过判定依据、失败处理和异常路径。
- 常规归还：状态定义、变更前后取值和流转规则。
- 重复归还：识别依据、反馈呈现顺序与位置、是否形成独立记录。
- 用户与权限：操作者角色名称、职责边界、数据归属与读写权限。
- 若平台无法在同一反馈单元内区分主次文案，需要重新确认重复归还的呈现方式。


