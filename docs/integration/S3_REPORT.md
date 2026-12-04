# FlowStudio S3.3 规划闭环验收

验收日期 2026-12-04。变更位于 `codex/s3-3-workflow`。基线 `5da846d`（S3.2），向前核对了 S3.1 `b5a5f1a`、S2 `bdcbf16`、S1 `77e6485`、S0 `1baa3f4` 的代码、测试及交付文档。

| 核对的本地源树 | 分支与 SHA | 代码证据 |
| --- | --- | --- |
| muti-agent-discussion | `main` / `5f7181572b59c73ed36d97e7705e0bfaaa9af208` | Workbench、讨论规格、初稿和独立评审，浏览器对照基线 |
| SE-lib | `main` / `1ff5a3b4c5f37b8a52e8409a8b85b1fcc22fb551` | PM 契约与队列、确定性 engine/graph/rules/issues、PlanService、计划和编排 API、持久化、画布、表单、布局与测试 |
| wf-observability | `main` / `d2123ad1b9a08ccfdebfc6fc58e69b7ed9df77a3` | Engineering Agent runtime/AgentRequest、ExecutionService、SourceResolver、运行契约与主控文档。字段映射见 [S4 执行准备契约](EXECUTION_PREPARATION.md) |

## 实施结果

- **讨论到规划**。已签收成果卡可打开同项目规划并定位签收规格。正式使用前仍经原工程交接检查。任务检查器中的需求引用可打开同项目原讨论规格。工程 JSON 仍可导出。保留同一项目侧栏、Composer、规格检查器和主题。
- **规划与图审核**。沿用 PM Agent 和确定性编排；规划活动展示规格、状态、候选、错误、尝试、用量和结构化 JSON。用户可补充约束后完整重规划，也可人工增删任务、编辑依赖。每次写入由同一应用服务重算图与覆盖结果。原模型响应文本未落库，详情显示结构化候选与脱敏诊断。
- **工作流画布与任务列表**。迁入 SE-lib 画布交互，提供拖动、连线、平移、缩放、自动布局、注释、任务定位、并行批次及 PNG 导出。画布和列表共用计划与选中任务，右侧检查器从原 AppShell 插槽接入。冻结计划允许另存视图布局；历史任务正文、图与摘要保持不可变。
- **版本与需求变更**。草稿和画布分别使用服务端 CAS。冻结时确认同项目当前已签收规格、图合法性、全部需求覆盖、假设及模式版本，保留版本历史与签收凭证。变更比较需求 ID 和内容，并沿下游依赖传播。全局规格变化触发保守影响范围，可选择最新签收规格重新规划。
- **执行准备与事件**。使用现有 S2 账本记录 `spec.handed_off`、`planning.queued/started/finished`、`planning.candidate_opened`、`planning.tasks_changed/validated`、`planning.applied/frozen/stale/execution_prepared`。准备包包含规格与计划版本、验收、依赖和证明来源，重复登记去重。冻结 TEST、过期或被替代计划只能预览。

## 修改位置与原因

| 位置 | 内容 |
| --- | --- |
| `backend/planning/review.py`、`review_api.py` | 服务端草稿审核、布局、冻结、影响与准备应用服务。沿用 FastAPI 错误信封和项目作用域 |
| `backend/planning/repository.py`、`schema_v2.sql`、`api.py`、`service.py` | SQLite 修订、候选来源和计划头验证，S3.2 API 兼容，补充约束随规划请求；PM 核心与图算法沿用既有实现 |
| `backend/main.py`、`backend/discussions/repository.py`、`backend/platform/services.py` | 注册模块、同进程调用及签收/交接事件。新签收标记旧计划过期 |
| `frontend/src/PlanningWorkspace.tsx`、`frontend/src/planning/`、`frontend/package*.json` | 活动、审核列表、按需加载 XYFlow 12.12.1、图布局和检查器内容 |
| `frontend/src/{AppShell,Workbench,WorkspaceContent,DiscussionCards,InspectorPanel}.tsx` | 薄接线。连接签收卡片与来源引用；保留讨论视图、Composer、规格检查器与滚动位置 |
| `tests/orchestration_core/`、`tests/test_workflow_review.py`、`tests/test_engineering_handoff.py` | 复用 53 条 SE-lib 编排用例，增加两个项目完整链路和签收变化回归 |
| `tech/artifacts/schema/execution-preparation.schema.json`、`tech/artifacts/examples/execution-preparation.test.json` | S4 准备契约及真实接口生成的合成数据样例 |

完整复用与适配落点见 [迁移矩阵](MIGRATION_MATRIX.md)。

## Windows 启动与数据库升级

从仓库根目录运行。默认数据库位于 `backend/.data`，可以用 `DISCUSSION_DB` 指向本地已有数据库。按需在本地配置 PM Provider 密钥，测试使用临时数据库和显式 TEST 模式。

```powershell
python -m pip install -r backend/requirements.txt
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

升级前按 S2 指南运行 `python -m backend.platform.backup <数据库> <备份>`。启动时规划迁移 v2 单事务保存既有冻结记录、新建审核草稿和布局表，并由版本表避免重复执行。浏览器使用真实 S3.2 测试库副本验证升级和继续冻结。回退使用升级前的应用与数据库备份，保留升级后数据库副本以供核对。已有多个派生版本共用一次规划运行时，其数据超出 S3.2 唯一性模型。

## 测试

| 检查 | 命令与结果 |
| --- | --- |
| Python 全量 | `python -m pytest -q -rs tests backend/tests spec_handoff/tests --basetemp .tmp/s33-release`，551 通过、9 跳过。跳过项含在线 PM、在线改稿、独立 SE-lib 联调和默认关闭的基准 |
| 编排与规划闭环 | `python -m pytest -q -rs tests/orchestration_core tests/test_workflow_review.py`，55 通过。覆盖串行、并行、菱形、循环、非法依赖、需求缺失、修改重算、版本保护、CAS、跨项目拒绝、事件去重和重启恢复 |
| 双项目端到端 | 离线记账与离线待办。分别以独立 Project 创建、模拟多 Agent、签收和正式交接、固定候选、改任务、冻结、准备，并验证后续签收将旧计划标记过期。覆盖的是统一应用实际路径，模型输出使用可重复 fixture |
| 前端 | `npm.cmd --prefix frontend run build`，TypeScript 和 Vite 通过；在 frontend 中运行 `node --experimental-strip-types --test tests/*.test.mjs`，24 通过。Vite 报告现有入口大块阈值及 XYFlow 模块指令提醒 |
| Chromium 讨论回归 | `node scripts/check_app_shell_browser.mjs <Chrome> <截图目录> <S3 URL> <讨论基线 URL>`，通过。覆盖签收、从成果卡进入同项目规划、多会话、未发送文本和滚动、检查器、主题、侧栏和移动端。 `node scripts/check_spec_evolution_browser.mjs after <应用端口> <调试端口> <截图目录>`，通过。覆盖 390 到 1920 像素、补丁复审、历史规格 |
| Chromium 规划回归 | 从 S3.2 测试库副本启动，在学生选课项目选择 TEST、打开候选、编辑任务、切画布、自动布局与注释、实际导出 PNG、保存视图、冻结 v2、生成准备信息并刷新。验证新版本与注释恢复、阶段切换不重复提交、跨项目切换不串用数据 |
| 模型 | 当前没有真实模型密钥。PM 核心与 DeepSeek 离线协议测试已执行，在线语义质量、用量和延迟未核验 |

## 截图

| 场景 | 证据 |
| --- | --- |
| 讨论深色对照 | [讨论源基线](s3-screenshots/01-discussion-before-dark.png) · [融合后](s3-screenshots/02-discussion-after-dark.png) |
| 讨论浅色 | [融合后](s3-screenshots/03-discussion-after-light.png) |
| 规划旧版与新版 | [S3.2 规划结果](s3-screenshots/04-planning-before.png) · [任务审核和检查器](s3-screenshots/05-task-review-dark.png) |
| 画布与执行准备 | [浅色工作流画布](s3-screenshots/06-canvas-light.png) · [冻结 v2 与 TEST 预览](s3-screenshots/07-frozen-preparation.png) |

## 剩余问题与 S4 条件

S4 可以开始接入同进程来源解析与执行绑定。正式运行仍需真实 PM 模型验收、执行器与工作区授权、文件并行冲突控制、运行恢复和执行日志验收。当前准备接口没有创建实际执行 Run，也没有向 Engineering Agent 授权。新签收规格的影响按可追溯 ID 和依赖保守推断，模型生成局部变更尚未实现。过长规格继续采用原预算门禁；工作流存储仍采用本地单部署 SQLite。公开分发前需确认源仓库复用许可。
