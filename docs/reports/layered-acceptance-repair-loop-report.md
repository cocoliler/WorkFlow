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

- 新增 `tests/test_layered_acceptance_loop.py`（8 项）：
  - 五层映射、适用层判断、失败层/失败模块报告、浏览器 `SKIPPED`、缺测试判定；
  - L2 真实导入与运行期签名不匹配/导入失败拦截；
  - L4 服务启动、健康检查、契约 API 500 拦截与归属模块定位，修复后转 PASS；
  - `python-web/v1` 的真实 HTTP 冻结用例执行正反用例；
  - 组装验收端到端覆盖 L1–L4 并在 API 失败后定位到 `api` 模块与节点、修复后通过；
  - 缺测试时生成 `L3_TESTS_MISSING` 证据与修复任务；
  - `_execute` 闭环：失败 → 生成修复任务 → 下一轮仅重跑受影响节点及下游 → 全量回归通过 → Run `SUCCEEDED`、任务 `RESOLVED`；
  - 返工耗尽/失败时 Run `FAILED`（`ACCEPTANCE_FAILED`）且验收报告、失败任务落库。
- 相关回归：`tests/test_layered_acceptance_loop.py`、`tests/test_frontend_engineering.py`、
  `tests/test_verification_rework_targeting.py`、`backend/tests/test_execution_rework.py`、
  `backend/tests/test_assembly_verify.py` 共 53 项通过；前端 `tsc --noEmit` 与 `vite build` 通过。
- 已知环境问题：Windows 下后台工作线程访问 SQLite 偶发 `attempt to write a readonly database`
  （在干净 HEAD worktree 同样复现，属基线环境问题，非本次改动引入）。

## 四、主要文件

- 新增：`backend/execution/acceptance.py`、`interface_check.py`、`service_probe.py`、`repair.py`、
  `tests/test_layered_acceptance_loop.py`
- 修改：`backend/execution/service.py`、`web_entry.py`、`delivery_build.py`、`delivery_profile.py`、
  `delivery_process.py`、`delivery_manifest.py`、`journal.py`、`schema.sql`；
  `frontend/src/execution/{RunActivity,runEvents,DeliveryWorkspace}.*`；`docs/usage.md`
