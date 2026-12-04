# S3.1 SE-lib 迁移审计与设计规格内部交接

日期：2026-12-04（Asia/Shanghai）。实施起点为干净的 `codex/s2-project` 工作树，HEAD `bdcbf16da0591acae403e6b93230a5b681240620`。核对 S1 `77e6485` 的统一壳层、S2 的服务端 Project、规格表、FastAPI 注册、已保存的测试日志及签收入口。S2 后端历史实测 411 通过、8 跳过。S2 的本地工程适配器已能回读摘要与版本，本阶段补足 SE 运行时校验、项目限定的规划读取和可查来源。

## SE-lib 固定基线

远端 `main` 为 [1ff5a3b4c5f37b8a52e8409a8b85b1fcc22fb551](https://github.com/cocoliler/SE-lib/tree/1ff5a3b4c5f37b8a52e8409a8b85b1fcc22fb551)。TW1 本地 `main` HEAD 为 `afa88c233afe54df50257f260f6870f18c075a9a`。两者跟踪树均为 `7e3aaafd107d24bb1c91cb6df3cdc2466dfe0040`。TW1 的 `canvas.tsx`、`canvas-tools.ts` 和 `domain.test.mjs` 有未提交改动，继续作为候选审查，未混入固定代码。本轮只读核对源工作区，在 Git 检出目录之外建立临时父目录复测 SE 后端。

逐文件的迁移路径、决策、依赖与回归见 [SE_LIB_MIGRATION_MATRIX](SE_LIB_MIGRATION_MATRIX.md)。

| 接口 | 源码证据与兼容决策 |
|---|---|
| PM 与编排 | `flowstudio_pm/planner.py` 调用 provider 和确定性 graph 校验，管理预算与重试；`flowstudio_orchestration/engine.py` 计算覆盖、边、拓扑批次和诊断。核心可复用，S3.1 仅引入前置规格解析 |
| 应用服务 | `planning.py` 从 QUEUED 认领任务，事务外调用模型；`queue.py` 为有界单消费者，提交数据库后再入队。S3.2 需对齐队列满和写入后入队失败，以及恢复时的中断证据 |
| 保存计划 | `plan_service.py:prepare_plan` 校验来源 run、同一规格、policy、已确认假设、图和 layout。继续沿用规则，服务端重算计划摘要；布局单独管理 |
| SQLite | SE `app/persistence` 使用 SQLAlchemy 2 与 Alembic，另建 projects/specs/spec_revisions。S2 使用 sqlite3 与现有项目及签收表。禁止把 SE 初始迁移执行到产品数据库，后续仅增规划表与版本变更 |
| API | SE 接受规格正文 POST、`SpecRevision.spec_id`、全局按 revision ID 读取，分页信封与 S2 不同。产品规格以已签收 S2 revision 为权威。规划 DTO 后续映射到同一个 project_id，错误与幂等沿用统一入口 |
| Python import | SE 用 `PYTHONPATH=backend;tech` 和顶层 `app`、`flowstudio_contracts`、`flowstudio_orchestration`。S3.1 三个规格依赖文件原样置于 `backend.planning.se_contracts`，生产启动无需另装 SE、改 PYTHONPATH 或引用 TW1 |
| 依赖 | SE 契约包锁 Pydantic 2.13.5，PM 锁 httpx 0.28.1；SE 后端还声明 SQLAlchemy ≥2、Alembic ≥1.13。本机 Python 3.14.6 实测 Pydantic 2.13.5、httpx 0.28.1、SQLAlchemy 2.1.9、Alembic 1.20.1。产品 S3.1 沿用现有 Python 依赖区间；未引入 ORM 或新增 npm 依赖 |
| 前端 | 两仓锁文件的 React 19.3.1、Vite 7.3.8、TypeScript 5.9.3 一致；SE 独有 @xyflow/react 12.12.1。canvas 与 panels 可重用；`plan.ts` 本地即时反馈保留，完整发布校验由后端负责。单独 App、全局 CSS 与浏览器项目身份不进入统一壳层 |

## 交接实现

1. 沿用讨论签收命令。S2 在原事务中保存 `project_spec_revisions`，原生 DesignSpecContent、签收快照和 SHA-256 延续既有契约。
2. 沿用规格检查器中的开发就绪检查和「确认正式交接」。同项目的内部适配器在接受前使用 SE 原版 Pydantic 模型解析原正文，校验规范化后的摘要与签收摘要相等，核对冻结工程包的项目、会话、草稿、评审、时间、需求来源及 context hash。
3. 原表的冻结包与交接回执是可读取依据。保留 `requirement_sources`、manifest、engineering_context 以及签收凭证，其字段在规格正文之外。重传复用原成功回执和同一规格 ID，无新增规格表或重复记录。
4. S3.2 在 Python 内部调用 `app.state.spec_handoff.read(project_id, revision_id)`。同应用的只读接口为 `GET /api/v1/projects/{project_id}/spec-revisions/{revision_id}/planning-input`。已签收但未交接的规格返回 409，异项目返回 404。原 JSON 下载与独立契约测试适配器保留。

两仓 `tech/artifacts/schema/design-spec.schema.json` 的文件 SHA-256 均为 `19139d1f9019e842334fdd102f33ec5ff559d5bc1226243779b54c1d0c03aed8`。SE 运行时模型在 Schema 之外执行字符串 trim、控制字符和需求 ID 唯一性检查。诊断包含 JSON Pointer。若 trim 改变已经签收的值，交接返回字段诊断，原文和摘要保持不变。

## 验收

| 检查 | 本轮实际结果 |
|---|---|
| 固定 SE-lib 后端与 PM | **208 通过、1 跳过**，退出 0。唯一跳过项为真实 Provider opt-in。命令 `python -m pytest -o addopts= -q -rs backend/tests backend/tests_pm` |
| FlowStudio 后端全量 | **416 通过、8 跳过**，退出 0。命令 `python -m pytest -q -rs tests backend/tests spec_handoff/tests`。最后收紧的跨项目前置校验包含在下述专项复测 |
| 最终交接与签收专项 | **20 通过、1 跳过**，退出 0。覆盖 3 个原始契约样例、字段级不兼容、摘要变化、真实签收与工程门禁、未签收拒绝、重复回执、错误项目、同会话 v1/v2 独立、重启读取。跳过独立 SE-lib HTTP 联调 |
| FlowStudio 前端 | TypeScript 与 Vite 构建通过，**24 项通过**。本阶段前端源码保持原状 |
| Windows CLI | 临时库下使用 `uvicorn backend.main:app` 启动，根页面和 Project API 均返回 HTTP 200 |

运行方式沿用仓库根目录 Windows 命令行。在 `frontend` 用 Node ≥22.12 执行 `npm.cmd ci`、`npm.cmd run build`，回到根目录后用现有虚拟环境执行 `python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000`。同一进程提供 API 和已构建前端。

## S3.2 前置条件与保留项

- 以同项目的已交接规格 ID、原摘要及 provenance 作为 PlanningRun 输入。采用 fixture PM 建立可复现的规划闭环，再在单一生命周期下启用协调器、队列、确定性编排和计划 CAS。
- 确定 PlanningRun/Attempt、PlanRevision、Layout 新表的迁移编号和事务协议，测试跨项目引用、并发版本、入队失败、重启和重试。完成 spec_id 与项目版本的兼容映射。
- TW1 未提交画布变体仍需专项比较，特别是 S0 记录的 PNG 等待超时。完整规划前端、真实 Provider、桌面封装及执行迁移仍待后续。
- 固定 SE 文件树未发现根许可证。保留源路径与 SHA，正式发布或分发前仍需确认源码复用权限。
