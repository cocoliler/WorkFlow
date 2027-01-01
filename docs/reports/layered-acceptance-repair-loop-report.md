# 五层验收与自动集成修复闭环报告

日期：2027-01-01

## 背景

此前执行收尾只依赖编译、单元测试与脚本入口等静态/单点检查，执行状态始终记为 `SUCCEEDED`；
生成的 `server.py` 即使存在重复建表、未复用业务模块、接口 500 或前端流程不可用，也会被平台当作成功。
同时跨模块失败后的自动修复只依据少量回溯文本定位，缺少"启动服务 → 执行真实测试 → 定位责任模块 →
生成修复任务 → 重跑相关节点 → 全量回归"的完整闭环。

## 一、五层验收（问题三）

新增 `backend/execution/acceptance.py`，把验收判定统一为五层并输出 `acceptance-report/v1`：

| 层级 | 验收内容 | 宿主实现 |
| --- | --- | --- |
| L1 | 文件存在、语法正确 | 组装摘要校验、`compileall`、JSON/静态校验 |
| L2 | 模块可以导入、接口匹配 | `interface_check.py` 在独立子进程中真实导入模块，并按冻结工程契约核对运行期导出符号唯一性、kind 与函数参数名/顺序；`contract_verify` 生成契约测试 |
| L3 | 单元测试通过 | 递归发现所有 `*test*.py` 并运行 `unittest`；有软件交付面却没有单元测试时 L3 失败（`L3_TESTS_MISSING`） |
| L4 | 系统启动、API 集成测试通过 | `service_probe.py` 识别 Python HTTP 服务入口并在临时副本中真实启动，通过 HTTP 轮询 `/`、`/health` 与契约 `api_endpoints`（404 未实现、5xx 或不可达均失败）；`python-web/v1` 交付检查新增 `--http-check` 真实 HTTP 模式重跑全部冻结用例（`verify` 记录 `transport: http`） |
| L5 | 浏览器真实用户流程通过 | 复用无头浏览器探针与 E2E 场景；环境不可用时明确记 `SKIPPED` 并写入原因，不伪装通过 |

关键判定变化：

- 执行是否成功由五层验收共同决定。L1–L4 任一适用层失败（含缺失测试/缺失服务验证）时，Run 以
  `ACCEPTANCE_FAILED` 状态结束，而不是 `SUCCEEDED`。
- 验收报告持久化到 `execution_acceptance`，并在 Run 快照、交付记录与事件 `acceptance.completed` 中返回
  `layers`、`failed_layer`、`failed_layers`、`failed_modules`、`failed_nodes`。
- 交付检查节点生成的 `verification.json` 写入 `acceptance` 与 `http_cases`；构建节点与交付清单同时校验
  `acceptance.status == PASSED` 且 L4 为 PASS，否则拒绝生成交付包（`DELIVERY_ACCEPTANCE_INCOMPLETE`）。
- 纯数据/离线 fixture 产物只适用 L1，不因缺少服务或测试被误伤。

## 二、自动集成与修复闭环（问题四）

1. **生成代码 → 组装项目**：保持既有零 LLM 确定性组装，按 `target_path` 物化并校验摘要。
2. **启动服务 → 执行真实测试**：L2 真实导入、L4 真实启动 HTTP 服务并探测契约端点、L5 浏览器流程全部由宿主执行。
3. **发现错误 → 定位责任模块**：新增 `backend/execution/repair.py`，把失败检查按：显式 `node_ids`、
   输出中的文件路径、`模块/工作包 X` 文本、契约 `api_endpoints` owner_package、构建包属性解析为责任节点与模块。
4. **自动生成修复任务**：每次返工生成结构化修复任务（`task_id`、`attempt`、`layer`、`node_id`、`module`、
   `code`、`reason`、失败证据），写入 `execution_repair_tasks` 并发布 `repair.diagnosed`、
   `repair.task.created` 事件；任务状态随执行流转为 `OPEN → RUNNING → RESOLVED/FAILED`。
5. **重新执行相关节点**：沿用并加固定向返工范围——失败节点及其全部下游节点撤回证据后重跑，其余已验证节点保留。
6. **全量回归测试**：返工后每一轮都重新组装并在完整交付集上重跑 L1–L5 全部层级，不再只跑失败子集；
   发布 `regression.started` / `regression.completed`（`full: true`）事件并更新验收报告。
7. **收敛与熔断**：保持同失败签名熔断与尝试次数上限；最终仍失败时 Run 标记 `FAILED`，保留验收报告与修复任务供定位。

## 三、测试与验证

- 新增 `tests/test_layered_acceptance_loop.py`（13 项）：
  - 五层映射、适用层判断、失败层/失败模块报告、浏览器 `SKIPPED`、缺测试判定；
  - L2 真实导入与运行期签名不匹配/导入失败拦截；
  - L4 服务启动、健康检查、契约 API 500 拦截与归属模块定位，修复后转 PASS；
  - `python-web/v1` 的真实 HTTP 冻结用例执行正反用例；
  - 组装验收端到端覆盖 L1–L4 并在 API 失败后定位到 `api` 模块与节点、修复后通过；
  - 缺测试时生成 `L3_TESTS_MISSING` 证据与修复任务；
  - `_execute` 闭环：失败 → 生成修复任务 → 下一轮仅重跑受影响节点及下游 → 全量回归通过 → Run `SUCCEEDED`、任务 `RESOLVED`；
  - 返工耗尽/失败时 Run `FAILED`（`ACCEPTANCE_FAILED`）且验收报告、失败任务落库；
  - 组装阶段复跑工程契约约束（重复建表/重复符号）、冷复验覆盖 `tests/` 子目录测试；
  - 密码明文安全基线（L2）、高风险验收条件自动启用独立验证代理、
  - 显式工作流/交付流程检查节点失败后的自动定位、修复任务与重跑回归。
- 相关回归：`tests/test_layered_acceptance_loop.py`、`tests/test_frontend_engineering.py`、
  `tests/test_verification_rework_targeting.py`、`backend/tests/test_execution_rework.py`、
  `backend/tests/test_assembly_verify.py` 共 64 项通过；前端 `tsc --noEmit` 与 `vite build` 通过。
- 已知环境问题：Windows 下后台工作线程访问 SQLite 偶发 `attempt to write a readonly database`
  （在干净 HEAD worktree 同样复现，属基线环境问题，非本次改动引入）。

## 四、收尾修复（第二轮检查发现问题）

1. **显式工作流/交付流程检查节点自动返工**：`service._execute` 捕获检查节点可修复失败（契约/安全/功能/HTTP/浏览器/验收），由 `_workflow_repair_targets` 根据交付源映射与错误证据定位产出源码的 Agent 节点/模块，写入 `execution_repair_tasks`，收尾失败节点尝试状态并按返工范围重跑相关节点及下游；第二轮重新执行完整验收与全量回归，成功后将任务置 `RESOLVED`。
2. **L3 语义验证增强**：新增 `security_check.py` 作为 L2 安全基线，拦截未使用哈希/恒定时间比较的密码明文存储与比较；`verification_agent.enabled` 在未显式设置开关时对高风险验收条件（密码、权限、角色、支付、退款、金额、订单、并发等）自动启用独立验证代理，并用 `FLOWSTUDIO_ENABLE_VERIFICATION_AGENT=0/1` 强制关闭或开启。
3. **浏览器不可用策略收紧**：前端存在但浏览器不可用时 L5 默认判为失败（`L5_BROWSER_UNAVAILABLE`），不再默认放行；仅 `FLOWSTUDIO_ALLOW_BROWSER_SKIP=1` 时记为 `SKIPPED`。
4. **Windows SQLite 只读抖动修复**：根因为 Windows 下 WAL 共享内存文件并发访问触发 `SQLITE_READONLY`；`SQLiteStore` 在 Windows 使用回滚日志模式（非 Windows 保持 WAL），并在连接时把历史 WAL 数据库迁回 DELETE 模式。`test_native_execution` 与 `test_native_delivery` 复跑稳定通过。

## 五、P1-04 / P1-05 修复（预算耗尽恢复与空返工范围）

1. **硬失败写入返工台账**：`_execute` 在节点抛出任意外失败（含 `MODEL_CALL_BUDGET_EXCEEDED`、工具/模型硬失败、取消）时先记录失败节点列表、错误码与失败证据，再终止本轮；重试/下一轮读取到非空范围，失败节点作为 `rework_target` 强制重新执行并绕过跨 Run 产物缓存，失败证据作为 `previous_failures` 传入节点。
2. **修复空范围返工**：`_prepare_attempt` 对历史空 `nodes_json` 提供未完成节点回退推导；仍无法确定范围时以 `REWORK_SCOPE_EMPTY` 失败，不再发出 `nodes=0` 的 `rework.started`。
3. **执行成功判定收紧**：只有实际通过验收/交付的分支才标记 `SUCCEEDED`；重试后无可用返工轮次（终态台账）、轮次耗尽或循环未实际执行时保持 `FAILED`（`REWORK_EXHAUSTED`），修复此前“最终重试直接成功”的误判。
4. **回归测试**：新增预算耗尽重试真实重跑失败节点、重试仍失败保持 FAILED、终态无可用轮次保持 FAILED、历史空范围回退等用例；验收主测试 17 项通过。

## 六、P0-03 / P0-04 修复（运行成功完整性门禁与验收结论一致性）

1. **成功前完整性门禁**：`service._completion_issues` 在写入 `SUCCEEDED` 前检查：必须执行节点完成、DAG 结束节点完成、无残留 RUNNING 尝试、必需交付物齐全且归属当前成功节点、组装状态 PASSED、最终五层验收 PASSED 且轮次与最新尝试一致、无未解决修复任务。缺项时以 `EXECUTION_INCOMPLETE`/`ACCEPTANCE_FAILED` 结束并发布 `run.completeness_failed`；成功路径在通过校验后统一解决历史修复任务（`repair.resolved`）。
2. **验收结论与运行结果一致**：交付流程缺少有效验收报告时以 `ACCEPTANCE_REPORT_MISSING` 失败，不再伪造 PASS；验收失败不会把运行标为成功；清单生成/验收异常时同步写入 FAILED 验收记录并结算返工台账；重试通过后新报告覆盖旧记录并暴露 `acceptance.attempt`；验收失败且返工耗尽后的重试保持 `FAILED`/`REWORK_EXHAUSTED`。
3. **回归测试**：新增节点/结束节点不完整时阻止成功、交付验收失败与重试报告同步、验收耗尽重试不能翻转成功等用例；`tests/test_layered_acceptance_loop.py` 共 20 项通过，执行控制/返工/native execution/native delivery 共 153 项通过。

## 七、P0-02 修复（重试机制与自动返工机制协调）

1. **重试周期模型**：新增 `execution_retry_cycles` 表与 `execution_rework.cycle` 列（含存量库迁移）。首次执行属于周期 1；每次显式 retry 在 `_retry` 中登记新周期。`_next_attempt` 只依据当前周期判断自动返工是否终结，新周期无记录时从全局最大 attempt 继续递增；`_attempt_round` 给出当前周期内轮次用于预算与熔断；`_previous_signature` 仅比较同周期上一轮；显式工作流检查失败自动修复同样按周期内轮次决策。
2. **消除空转与伪成功路径**：返工耗尽后的显式 retry 不再被 `TERMINAL` 记录短路跳过执行循环，而是真实进入新一轮执行；同一周期内轮次超过上限时先写入 `EXHAUSTED` 记录并明确以 `REWORK_EXHAUSTED` 失败，不进入成功分支；成功判定仍统一经过完整性门禁。
3. **附带修复**：编译器为缺省交付物推断 `target_path` 时加入任务编号前缀，避免多个任务同名交付物（如 `patch`）在组装阶段产生 `ASSEMBLY_PATH_DUPLICATE`。
4. **回归测试**：新增“返工耗尽后显式重试开启新周期并真实执行”“重试后仍失败保持 FAILED”“轮次超上限明确失败不进入成功分支”等用例；`tests/test_layered_acceptance_loop.py` 22 项通过，执行控制 11 项、backend/验收组合 120 项、native execution/delivery 15 项全部通过。

## 六、主要文件

- 新增：`backend/execution/acceptance.py`、`interface_check.py`、`service_probe.py`、`repair.py`、
  `tests/test_layered_acceptance_loop.py`
- 新增：`backend/execution/security_check.py`
- 新增：`backend/execution/security_check.py`
- 修改：`backend/execution/service.py`、`backend/execution/runtime.py`、`backend/execution/verification_agent.py`、`backend/platform/storage.py`、`backend/execution/runtime.py`、`backend/execution/verification_agent.py`、`backend/platform/storage.py`、`web_entry.py`、`delivery_build.py`、`delivery_profile.py`、
  `delivery_process.py`、`delivery_manifest.py`、`journal.py`、`schema.sql`；
  `frontend/src/execution/{RunActivity,runEvents,DeliveryWorkspace}.*`；`docs/usage.md`

## 五、前端页面补完与客观评分（后续补完）

### 1. 补完内容

- **交付页两条渲染路径统一展示验收结果**：此前「五层验收」「自动修复任务」只出现在计划派生运行（`NOT_DELIVERED` + 产物列表）分支，带 `python-web/v1` 交付清单的页面（`manifest` 分支）看不到验收层级与修复任务。现已抽取共享渲染块 `acceptanceSections`，在计划派生交付页与清单交付页（交付阶段状态之后、交付文件之前）同时展示。
- **可测试的展示逻辑抽离**：新增 `frontend/src/execution/acceptanceView.ts`（`acceptanceHeadline`、`acceptanceTone`、`layerStatusText`、`layerTone`、`layerFailureText`、`repairTaskTarget`、`repairTaskTone`），验收通过时附带跳过层提示（如 `L5 已跳过：环境不可用`），失败时显示失败层级；修复任务按「模块 → 节点 → 全局」回退显示归因目标与状态色调。
- **前端单元测试**：新增 `frontend/tests/acceptanceView.test.mjs` 4 项，覆盖验收标题/色调/跳过与失败展示、层级状态与失败码文本、修复任务归因回退、新验收/修复事件到运行阶段文案的映射。
- **验证**：`node --test tests/acceptanceView.test.mjs` 4/4 通过；前端全部脚本测试 98 项通过（新增后全量复核通过）；`tsc --noEmit` 与 `vite build` 通过。

### 2. 客观评分

| 维度 | 评分 | 依据 | 主要扣分点 |
| --- | --- | --- | --- |
| 五层验收（L1–L5） | 8.0/10 | 编译/真实导入/单元测试/真实启动 HTTP 服务与契约端点探测/浏览器流程分层判定；缺测试、缺服务验证不会伪装通过；报告持久化并进入 Run 快照、事件与交付清单门禁，有 8 项端到端测试 | 浏览器不可用时只能记 SKIPPED，真实项目覆盖取决于执行机环境；未在真实 LLM 全流程生成任务上长跑验证；SQLite 偶发只读抖动仍影响整套稳定性 |
| 接口检查（L2） | 7.5/10 | 独立子进程真实 import，按冻结契约核对导出符号唯一性、kind 与运行期函数参数名/顺序，跨模块坏导入与签名错配可定位到模块 | 只比较参数名前缀顺序，不校验类型注解/返回值运行时形状；服务探测以 Python HTTP 入口启发式识别，不覆盖多进程/数据库/外部依赖 |
| 自动集成修复闭环 | 7.5/10 | 失败归因层/模块/节点，结构化修复任务落库+事件+UI，定向重跑失败节点及下游并做全量 L1–L5 回归，收敛与熔断沿用，测试覆盖闭环与耗尽路径 | 模块归因依赖路径/文本/契约 owner 的启发式匹配，复杂失败可能回退全量；修复任务仍是给模型的重跑指导，不是独立自动打补丁验证；受 3 次尝试与同签名熔断限制 |
| 前端页面 | 7.5/10 | 计划派生交付页与清单交付页统一展示五层验收/修复任务；事件文案覆盖导入检查、服务探测、诊断、修复、回归；展示逻辑抽为纯函数并有 4 项单元测试，tsc/build 通过 | 运行中仅通过阶段文案提示验收进展，无独立的逐层实时面板；无组件级渲染测试基建（jsdom/RTL 未引入）；修复任务失败证据未在页面内展开日志尾部 |
| 本增量总体 | **7.7/10** | 验收、接口检查、自动修复闭环与前端展示形成可验证的闭环，有单元/集成测试与构建验证 | 距 8.5+ 仍差：真实 LLM 端到端长跑、更细的接口/返回形状校验、更丰富的故障归因、逐层实时面板与前端组件测试基建 |

### 3. 遗留与下一步

1. 为交付页与运行页增加组件渲染测试（引入轻量 DOM 环境或对展示纯函数保持单测 + 关键分支 story/snapshot）。
2. 修复任务详情在 UI 内展开失败检查项与日志尾部，支持直接跳转对应节点/产物。
3. 运行中逐层实时面板：消费 `acceptance.completed` 事件载荷（已包含 `layers` 摘要）按层展示 L1–L5 进度与失败码。
4. L2 增加返回字段运行时形状与类型校验；契约补齐显式 HTTP action 声明以消除前后端命名约定依赖。
