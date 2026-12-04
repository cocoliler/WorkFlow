# S3.1 SE-lib 逐文件迁移矩阵

源树为 [SE-lib main @ 1ff5a3b4](https://github.com/cocoliler/SE-lib/tree/1ff5a3b4c5f37b8a52e8409a8b85b1fcc22fb551)。目标路径相对于 WorkFlow。标注 S3.2 和后续的路径为接入方案。

| SE-lib 源文件 | FlowStudio 目标 | 决策 | 职责、适配边界与回归 |
|---|---|---|---|
| `tech/flowstudio_contracts/base.py` | `backend/planning/se_contracts/base.py` | 直接复用 · S3.1 | 严格字符串、标识、时间、规范化摘要；依赖 Pydantic 2 |
| `tech/flowstudio_contracts/constants.py` | `backend/planning/se_contracts/constants.py` | 直接复用 · S3.1 | 保留上游限制原值，与现有 Schema 核对 |
| `tech/flowstudio_contracts/spec.py` | `backend/planning/se_contracts/spec.py` | 直接复用 · S3.1 | DesignSpecContent、需求 ID 唯一性、严格枚举和字段 |
| `tech/artifacts/schema/design-spec.schema.json` | `tech/artifacts/schema/design-spec.schema.json` | 复用现有文件 · S3.1 | 两仓固定内容逐字节一致 |
| `tech/artifacts/examples/design-spec.json` | `tests/fixtures/se-lib-design-spec.json` | 直接复用 · S3.1 | 保留上游契约样例，与两个主工程样例交叉验证 |
| `backend/app/application/planning.py` | `backend/planning/application/planning.py` | 适配 · S3.2 | PlanningCoordinator 从 sessionmaker/repository 改为项目限定读口、任务状态存储及工作者事务 |
| `backend/app/application/plan_service.py` | `backend/planning/application/plan_service.py` | 适配 · S3.2 | 复用 prepare_plan、来源/policy/假设/图校验与 plan_hash；替换规格仓储及 CAS 写入 |
| `backend/app/application/queue.py` | `backend/planning/application/queue.py` | 局部重构 · S3.2 | 复用队列和 inline 测试；补持久化已提交但入队失败、并发容量竞态与重启语义 |
| `backend/app/domain/spec_validation.py` | `backend/planning/spec_handoff.py` | 复用规则 · S3.1 | SE validate_spec 是已解析模型的散列报告；直接用原契约模型及散列，统一诊断和来源校验 |
| `backend/app/persistence/db.py` | `backend/platform/storage.py` | 无需迁移启动与连接 | 共享文件、WAL 与 foreign_keys；后续 ORM 局部接入需指向同一文件且避免双写事务 |
| `backend/app/persistence/lock.py` | `backend/main.py` | 适配 · 后续 | 实例锁需与应用生命周期协调，防止两个恢复写者 |
| `backend/app/persistence/recovery.py` | `backend/planning/persistence/recovery.py` | 适配 · S3.2 | 仅处理 PlanningRun 的 queued/running；沿用单独中断状态 |
| `backend/app/persistence/repos.py` | `backend/planning/persistence/repos.py` | 局部拆分 · S3.2 | 迁移规划/计划/布局读写；项目、签收规格和命令幂等均接现有 S2 边界 |
| `backend/app/persistence/schema.py` | `backend/platform/services.py` | 无需迁移独立升级器 | 现有库增量迁移；禁止把独立 Alembic 脚本直接作用于产品库 |
| `backend/app/persistence/tables.py` | `backend/planning/persistence/tables.py` | 局部重构 · S3.2 | 引入 PlanningRun/Attempt、Plan/Revision、任务图与 Layout；避开 projects、specs、命令表命名 |
| `backend/migrations/versions/505d7395507e_initial_schema.py` | `backend/platform/schema.sql` | 无需迁移原迁移 | 保留作来源结构参考；新增规划 migration 编号与复合项目引用 |
| `backend/app/api/specs.py` | `backend/platform/api.py` | 适配 · S3.1 | 现有只读签收规格与 planning-input；原 POST 任意正文与全局读 ID 路由不接入产品 |
| `backend/app/api/planning.py` | `backend/planning/api/planning.py` | 适配 · S3.2 | 保留 202/poll/tasks 语义，带 projectId 校验 spec/run，接公用错误与幂等 |
| `backend/app/api/plans.py` | `backend/planning/api/plans.py` | 适配 · S3.2 | 保存、追加、布局、单版本读取与导出；计划和规格引用都由项目约束 |
| `backend/app/api/projects.py` | `backend/platform/api.py` | 无需迁移 | S2 Project UUID、幂等和访问界面作为唯一来源 |
| `backend/app/api/idempotency.py` | `backend/platform/services.py` | 适配 · 后续 | 保留同键同体及异体冲突语义；scope 需包含项目与资源 |
| `backend/app/api/orchestrations.py` | `backend/planning/api/orchestrations.py` | 适配 · S3.2 | 纯引擎调用外加项目规格和服务端派生边界 |
| `backend/app/main.py` | `backend/main.py` | 无需迁移独立入口 | 只挂领域路由与统一 lifespan；复用项目/错误/监控设置 |
| `backend/app/config.py` | `backend/platform/config.py` | 适配 · S3.2 | 规划模型 allowlist、队列容量、fixture 路径映射至同一配置 |
| `frontend/src/canvas.tsx` | `frontend/src/planning/canvas.tsx` | 适配 · 后续 | 复用 WorkflowCanvas，替换项目状态和 layout 持久化，局部加载 XYFlow CSS |
| `frontend/src/canvas-tools.ts` | `frontend/src/planning/canvas-tools.ts` | 直接复用候选 · 后续 | 固定树布局/PNG；TW1 未提交避障、拖动与导出变体独立验收 |
| `frontend/src/plan.ts` | `frontend/src/planning/plan.ts` | 适配 · 后续 | 生成 DTO、保留编辑/快速提示；发布约束与派生结果服务端重算 |
| `frontend/src/workspace-panels.tsx` | `frontend/src/planning/workspace-panels.tsx` | 直接复用组件 · 后续 | 导入预览、批次、任务定位；接同项目签收和主题 |
| `frontend/src/storage.ts` | `frontend/src/ProjectContext.tsx` | 局部拆分 · 后续 | 仅保留布局草稿和显式离线导入；本地 Project 与快照不能当权威 |
| `frontend/src/main.tsx` | `frontend/src/WorkspaceContent.tsx` | 无需迁移独立壳 | 现有 AppShell 保持为唯一入口，规划在阶段插槽中接入 |
| `frontend/src/style.css` | `frontend/src/appShell.css` | 适配 · 后续 | 隔离规划样式，删除独立 :root/body 选择器，使用现有主题变量 |
| `backend/flowstudio_pm/__init__.py` | `backend/planning/pm/__init__.py` | 直接复用候选 · S3.2 | 按契约命名空间接线；保留预算、修复、fixture 与输出校验 |
| `backend/flowstudio_pm/budget.py` | `backend/planning/pm/budget.py` | 直接复用候选 · S3.2 | 按契约命名空间接线；保留预算、修复、fixture 与输出校验 |
| `backend/flowstudio_pm/parser.py` | `backend/planning/pm/parser.py` | 直接复用候选 · S3.2 | 按契约命名空间接线；保留预算、修复、fixture 与输出校验 |
| `backend/flowstudio_pm/planner.py` | `backend/planning/pm/planner.py` | 直接复用候选 · S3.2 | 按契约命名空间接线；保留预算、修复、fixture 与输出校验 |
| `backend/flowstudio_pm/ports.py` | `backend/planning/pm/ports.py` | 直接复用候选 · S3.2 | 按契约命名空间接线；保留预算、修复、fixture 与输出校验 |
| `backend/flowstudio_pm/prompt.py` | `backend/planning/pm/prompt.py` | 直接复用候选 · S3.2 | 按契约命名空间接线；保留预算、修复、fixture 与输出校验 |
| `backend/flowstudio_pm/types.py` | `backend/planning/pm/types.py` | 直接复用候选 · S3.2 | 按契约命名空间接线；保留预算、修复、fixture 与输出校验 |
| `backend/flowstudio_pm/providers/__init__.py` | `backend/planning/pm/providers/__init__.py` | 直接复用候选 · S3.2 | 按契约命名空间接线；保留预算、修复、fixture 与输出校验 |
| `backend/flowstudio_pm/providers/fixture.py` | `backend/planning/pm/providers/fixture.py` | 直接复用候选 · S3.2 | 按契约命名空间接线；保留预算、修复、fixture 与输出校验 |
| `backend/flowstudio_pm/providers/deepseek.py` | `backend/planning/pm/providers/deepseek.py` | 适配 · 后续 | 统一 provider 凭据、模型选择和访问日志；真实证据目录位于 checkout 之外 |
| `backend/flowstudio_pm/real_validation.py` | `backend/planning/pm/real_validation.py` | 适配 · 后续 | 统一 provider 凭据、模型选择和访问日志；真实证据目录位于 checkout 之外 |
| `backend/flowstudio_orchestration/__init__.py` | `backend/planning/orchestration/__init__.py` | 直接复用候选 · S3.2 | 只改 import 和配置接线；保持拓扑批次、must 覆盖、规则 ID 和输入摘要 |
| `backend/flowstudio_orchestration/engine.py` | `backend/planning/orchestration/engine.py` | 直接复用候选 · S3.2 | 只改 import 和配置接线；保持拓扑批次、must 覆盖、规则 ID 和输入摘要 |
| `backend/flowstudio_orchestration/graph.py` | `backend/planning/orchestration/graph.py` | 直接复用候选 · S3.2 | 只改 import 和配置接线；保持拓扑批次、must 覆盖、规则 ID 和输入摘要 |
| `backend/flowstudio_orchestration/issues.py` | `backend/planning/orchestration/issues.py` | 直接复用候选 · S3.2 | 只改 import 和配置接线；保持拓扑批次、must 覆盖、规则 ID 和输入摘要 |
| `backend/flowstudio_orchestration/rules.py` | `backend/planning/orchestration/rules.py` | 直接复用候选 · S3.2 | 只改 import 和配置接线；保持拓扑批次、must 覆盖、规则 ID 和输入摘要 |
| `tech/flowstudio_contracts/__init__.py` | `backend/planning/se_contracts/__init__.py` | 适配 · S3.2 | 仅迁移所需 DTO；其中 SpecRevision.spec_id 需适配现有 Project/SignedSpecRevision，避免第二项目身份 |
| `tech/flowstudio_contracts/api.py` | `backend/planning/se_contracts/api.py` | 适配 · S3.2 | 仅迁移所需 DTO；其中 SpecRevision.spec_id 需适配现有 Project/SignedSpecRevision，避免第二项目身份 |
| `tech/flowstudio_contracts/codes.py` | `backend/planning/se_contracts/codes.py` | 适配 · S3.2 | 仅迁移所需 DTO；其中 SpecRevision.spec_id 需适配现有 Project/SignedSpecRevision，避免第二项目身份 |
| `tech/flowstudio_contracts/export.py` | `backend/planning/se_contracts/export.py` | 适配 · S3.2 | 仅迁移所需 DTO；其中 SpecRevision.spec_id 需适配现有 Project/SignedSpecRevision，避免第二项目身份 |
| `tech/flowstudio_contracts/planning.py` | `backend/planning/se_contracts/planning.py` | 适配 · S3.2 | 仅迁移所需 DTO；其中 SpecRevision.spec_id 需适配现有 Project/SignedSpecRevision，避免第二项目身份 |
| `tech/flowstudio_contracts/registry.py` | `backend/planning/se_contracts/registry.py` | 适配 · S3.2 | 仅迁移所需 DTO；其中 SpecRevision.spec_id 需适配现有 Project/SignedSpecRevision，避免第二项目身份 |
| `tech/flowstudio_contracts/samples.py` | `backend/planning/se_contracts/samples.py` | 适配 · S3.2 | 仅迁移所需 DTO；其中 SpecRevision.spec_id 需适配现有 Project/SignedSpecRevision，避免第二项目身份 |
| `tech/flowstudio_contracts/tasks.py` | `backend/planning/se_contracts/tasks.py` | 适配 · S3.2 | 仅迁移所需 DTO；其中 SpecRevision.spec_id 需适配现有 Project/SignedSpecRevision，避免第二项目身份 |
| `tech/flowstudio_contracts/validation.py` | `backend/planning/se_contracts/validation.py` | 适配 · S3.2 | 仅迁移所需 DTO；其中 SpecRevision.spec_id 需适配现有 Project/SignedSpecRevision，避免第二项目身份 |
| `tech/flowstudio_contracts/workflow.py` | `backend/planning/se_contracts/workflow.py` | 适配 · S3.2 | 仅迁移所需 DTO；其中 SpecRevision.spec_id 需适配现有 Project/SignedSpecRevision，避免第二项目身份 |
| `backend/tests/support.py` | `tests/planning/support.py` | 复用测试 · S3.2 | 改包路径，保持规则/顺序断言 |
| `backend/tests/test_engine.py` | `tests/planning/test_engine.py` | 复用测试 · S3.2 | 改包路径，保持规则/顺序断言 |
| `backend/tests/test_graph.py` | `tests/planning/test_graph.py` | 复用测试 · S3.2 | 改包路径，保持规则/顺序断言 |
| `backend/tests/test_rules.py` | `tests/planning/test_rules.py` | 复用测试 · S3.2 | 改包路径，保持规则/顺序断言 |
| `backend/tests_pm/pm_support.py` | `tests/planning/pm/pm_support.py` | 适配测试 · S3.2 | 保留 fixture、拒绝和错误/预算路径；在线验收仍 opt-in |
| `backend/tests_pm/test_planner.py` | `tests/planning/pm/test_planner.py` | 适配测试 · S3.2 | 保留 fixture、拒绝和错误/预算路径；在线验收仍 opt-in |
| `backend/tests_pm/test_proposal.py` | `tests/planning/pm/test_proposal.py` | 适配测试 · S3.2 | 保留 fixture、拒绝和错误/预算路径；在线验收仍 opt-in |
| `backend/tests_pm/test_provider.py` | `tests/planning/pm/test_provider.py` | 适配测试 · S3.2 | 保留 fixture、拒绝和错误/预算路径；在线验收仍 opt-in |
| `backend/tests_pm/test_real_provider.py` | `tests/planning/pm/test_real_provider.py` | 适配测试 · S3.2 | 保留 fixture、拒绝和错误/预算路径；在线验收仍 opt-in |
| `backend/tests_pm/test_validated_planner.py` | `tests/planning/pm/test_validated_planner.py` | 适配测试 · S3.2 | 保留 fixture、拒绝和错误/预算路径；在线验收仍 opt-in |
| `backend/tests/api/api_support.py` | `tests/planning/api/api_support.py` | 适配测试 · S3.2 | 用统一 FastAPI 与 SQLite fixture，覆盖现有路由冲突、scope、版本、恢复和迁移；替换独立项目测试入口 |
| `backend/tests/api/conftest.py` | `tests/planning/api/conftest.py` | 适配测试 · S3.2 | 用统一 FastAPI 与 SQLite fixture，覆盖现有路由冲突、scope、版本、恢复和迁移；替换独立项目测试入口 |
| `backend/tests/api/test_campus_fixture.py` | `tests/planning/api/test_campus_fixture.py` | 适配测试 · S3.2 | 用统一 FastAPI 与 SQLite fixture，覆盖现有路由冲突、scope、版本、恢复和迁移；替换独立项目测试入口 |
| `backend/tests/api/integration/test_alembic_startup.py` | `tests/planning/api/integration/test_alembic_startup.py` | 适配测试 · S3.2 | 用统一 FastAPI 与 SQLite fixture，覆盖现有路由冲突、scope、版本、恢复和迁移；替换独立项目测试入口 |
| `backend/tests/api/integration/test_error_envelope.py` | `tests/planning/api/integration/test_error_envelope.py` | 适配测试 · S3.2 | 用统一 FastAPI 与 SQLite fixture，覆盖现有路由冲突、scope、版本、恢复和迁移；替换独立项目测试入口 |
| `backend/tests/api/integration/test_fixture_assumptions.py` | `tests/planning/api/integration/test_fixture_assumptions.py` | 适配测试 · S3.2 | 用统一 FastAPI 与 SQLite fixture，覆盖现有路由冲突、scope、版本、恢复和迁移；替换独立项目测试入口 |
| `backend/tests/api/integration/test_layout_export.py` | `tests/planning/api/integration/test_layout_export.py` | 适配测试 · S3.2 | 用统一 FastAPI 与 SQLite fixture，覆盖现有路由冲突、scope、版本、恢复和迁移；替换独立项目测试入口 |
| `backend/tests/api/integration/test_openapi_drift.py` | `tests/planning/api/integration/test_openapi_drift.py` | 适配测试 · S3.2 | 用统一 FastAPI 与 SQLite fixture，覆盖现有路由冲突、scope、版本、恢复和迁移；替换独立项目测试入口 |
| `backend/tests/api/integration/test_orchestration_api.py` | `tests/planning/api/integration/test_orchestration_api.py` | 适配测试 · S3.2 | 用统一 FastAPI 与 SQLite fixture，覆盖现有路由冲突、scope、版本、恢复和迁移；替换独立项目测试入口 |
| `backend/tests/api/integration/test_planning.py` | `tests/planning/api/integration/test_planning.py` | 适配测试 · S3.2 | 用统一 FastAPI 与 SQLite fixture，覆盖现有路由冲突、scope、版本、恢复和迁移；替换独立项目测试入口 |
| `backend/tests/api/integration/test_plans.py` | `tests/planning/api/integration/test_plans.py` | 适配测试 · S3.2 | 用统一 FastAPI 与 SQLite fixture，覆盖现有路由冲突、scope、版本、恢复和迁移；替换独立项目测试入口 |
| `backend/tests/api/integration/test_projects.py` | `tests/planning/api/integration/test_projects.py` | 适配测试 · S3.2 | 用统一 FastAPI 与 SQLite fixture，覆盖现有路由冲突、scope、版本、恢复和迁移；替换独立项目测试入口 |
| `backend/tests/api/integration/test_security_recovery.py` | `tests/planning/api/integration/test_security_recovery.py` | 适配测试 · S3.2 | 用统一 FastAPI 与 SQLite fixture，覆盖现有路由冲突、scope、版本、恢复和迁移；替换独立项目测试入口 |
| `backend/tests/api/integration/test_specs.py` | `tests/planning/api/integration/test_specs.py` | 适配测试 · S3.2 | 用统一 FastAPI 与 SQLite fixture，覆盖现有路由冲突、scope、版本、恢复和迁移；替换独立项目测试入口 |


## S3.2 实施记录

PM 核心、确定性编排及基本规划工作区已按单体应用接入，详见 [S3.2 实施报告](S3_2_REPORT.md)。完整任务画布、布局编辑与工程执行仍在后续阶段。
