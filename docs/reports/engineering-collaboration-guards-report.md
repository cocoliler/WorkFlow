# 工程协同问题修复报告（P1-06 ~ P1-11）

本次针对评审报告「四、本次还暴露出的工程协同问题」逐项加固宿主门禁、上下文传递与修复闭环。全部约束均为通用机制，不绑定影院/海报等具体行业。

## 问题 → 方案 → 落点

| 编号 | 问题 | 宿主机制 | 主要落点 |
| --- | --- | --- | --- |
| P1-06 | 跨模块接口约束不足（前端提交图片数组，后端接收文件名映射） | 静态比对 `FS_API.call` 载荷字面量类型与契约 `export_contracts` 参数类型；客户端运行期同口径校验；契约/执行提示要求数组与对象映射显式标注类型并保持前后端一致 | `backend/execution/frontend_project.py`（`payload_type_issues`、`contract_usage_issue`）、`frontend_contract.py`（`typeErrors`）、`real_runtime.py`（`CONTRACT_GUIDANCE`）、`backend/planning/pm/staged.py` |
| P1-07 | 宿主项目上下文传递不足（生成的权限校验与影院原角色系统不一致） | Git 基线快照冻结时提取限量的宿主只读上下文（角色/权限/认证/模型/枚举/README 等）写入 `snapshot.context`；执行节点把 `host_project` 注入 `task_context`（进入任务数据 `engineering_context.host_project`）并追加宿主上下文系统提示，要求复用宿主角色/权限体系 | `backend/execution/git_base.py`（`_context_candidates`、`_host_context`、`Baseline.context`）、`service.py`（`_execute_node`）、`real_runtime.py`（`HOST_CONTEXT_GUIDANCE`） |
| P1-08 | 数据库事务约束执行不足（海报模块调用 `executescript` 导致外层事务提前提交） | 契约静态检查在 AST 层拦截 `executescript`（`CONTRACT_TRANSACTION_SCRIPT`），在节点提交、组装、交付构建三处生效；提示词明确事务边界归数据表归属模块，禁止 executescript | `backend/execution/contract_check.py`、`real_runtime.py`、`staged.py` |
| P1-09 | 测试与业务实现不一致（测试使用「影片名」，实现解析要求「片名」） | 组装验收新增 L3 `tests:consistency`：收集实现与测试源码中作为键使用的字符串字面量（下标/字典键/get/pop/setdefault），测试键不存在于实现且与某个实现键高度相似（编辑距离 ≤1 或中文包含关系）时以 `TEST_IMPLEMENTATION_KEY_MISMATCH` 失败并归因到测试与实现节点 | 新增 `backend/execution/test_consistency.py`，`service.py` 组装验收接入，规划/执行提示同步 |
| P1-10 | 前端组件集成能力不足（单片海报编辑生成独立弹窗，宿主需要表单片段） | 签收原文识别宿主嵌入需求 `ui_design.host_integration`；规划与前端设计指导要求暴露 `window.FS_COMPONENT = { mount(container, options), unmount() }` 就地挂载接口；提交/组装静态检查缺少该接口时以 `FRONTEND_EMBED_API_MISSING` 拒绝，独立弹窗页不再能作为唯一入口 | `backend/planning/ui_requirements.py`、`backend/execution/frontend_design.py`、`frontend_project.py`（`embed_contract_issue`）、`real_runtime.py`、`service.py`（`html_check`）、`prompt.py`/`staged.py` |
| P1-11 | 自动修复闭环不完整（返工结束后仍然存在验收失败） | 交付验收失败时从报告的失败模块/失败节点推导定向返工节点写入返工台账，并落库 FAILED 修复任务与 `repair.diagnosed`/`repair.task.created` 事件；失败终态统一把 OPEN/RUNNING 修复任务收口为 FAILED，并为最终失败轮补齐可追溯修复任务 | `backend/execution/service.py`（`_repair_targets_from_report`、`_record_unresolved_tasks`、`_close_unresolved_repairs`、交付分支与终态收口） |

## 兼容与边界

- 宿主上下文只读、限量（最多 12 个文件、单文件 2000 字符、总量 16000 字符、单 blob ≤200KB），跳过隐藏/构建目录、敏感凭据与二进制内容，且不进入节点可写输入与证据；无匹配文件时不产生额外字段，原有 Git 基线用例保持一致。
- `executescript` 拦截位于 `contract_check`，凡是带冻结契约的工程在执行提交、组装与交付阶段都会被拦截；不依赖契约的简单任务不在该检查范围内。
- `tests:consistency` 只比较非通用键的字符串字面量，并对复数/下划线写法差异做归一化豁免，避免把正常英文复数误报为不一致；没有测试或实现文件时不产生检查项。
- `host_integration` 只在签收原文出现嵌入/挂载/宿主页面/作为片段集成等表述时启用，独立页面项目不受影响。
- P1-11 未改变既有交付失败判定与重试语义：验收失败仍以 `ACCEPTANCE_FAILED` 结束，只补齐返工节点、修复任务与终态收口的一致性。

## 验证

- 新增 `tests/test_engineering_collaboration.py`（9 项）与 `tests/test_git_base_execution.py::test_host_project_context_reaches_model_task_and_prompt`（1 项），共 10 项全部通过。
- 回归：`tests/test_layered_acceptance_loop.py` 等验收/契约/前端 7 个文件 57 passed；`tests/test_git_base_execution.py` 28 passed；`tests/test_real_execution_api.py` + 产物缓存集成 + 执行反馈 5 passed。
- 全量测试中的 Windows 临时目录清理报错与既有的 `test_workflow_execution_api[model]` 失败经确认属于沙箱/基线环境问题（前者单测单跑通过，后者在干净 HEAD 副本同样失败）。
