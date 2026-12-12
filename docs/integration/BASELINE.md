# FlowStudio S0 源码与测试基线

审计日期：2026-12-03（Asia/Shanghai）。产品主工程为 muti-agent-discussion。审计文档交付到当前 `D:\Program01\TW\SE-Development-Process-Agent` 的 `docs/integration`，该仓库 origin 为 Anjin001/SE-Development-Process-Agent，起始 HEAD `94df722cd7d109b49869c3875d001094e166ee21`。既有未跟踪 `data/` 保留。本次只读核对三份用户本地仓库，在独立检出运行测试。

## 源码快照

| 源仓 | GitHub main 完整 SHA | 用户本地核对 |
|---|---|---|
| [muti-agent-discussion](https://github.com/cocoliler/muti-agent-discussion/tree/5f7181572b59c73ed36d97e7705e0bfaaa9af208) | `5f7181572b59c73ed36d97e7705e0bfaaa9af208` | `D:\Program01\TW2`，`codex/six-discussion-roles`，同 SHA；有未跟踪报告和截图，跟踪源码干净 |
| [SE-lib](https://github.com/cocoliler/SE-lib/tree/1ff5a3b4c5f37b8a52e8409a8b85b1fcc22fb551) | `1ff5a3b4c5f37b8a52e8409a8b85b1fcc22fb551` | `D:\Program01\TW1`，main `afa88c233afe54df50257f260f6870f18c075a9a`。两提交的 tree 均为 `7e3aaafd107d24bb1c91cb6df3cdc2466dfe0040`，中间一次引入概要规划、一次撤销。未提交的 3 个跟踪文件单独验证 |
| [wf-observability](https://github.com/wzz2006/wf-observability/tree/d2123ad1b9a08ccfdebfc6fc58e69b7ed9df77a3) | `d2123ad1b9a08ccfdebfc6fc58e69b7ed9df77a3` | `D:\Program01\TW3\wf-observability`，main，同 SHA，干净 |

TW1 本地改动涉及 `canvas-tools.ts`、`canvas.tsx`、`domain.test.mjs`，加入分层整理、连线避障和高亮，PNG 复用路径计算，附两项针对性断言。可见风险为拖动中仅重算连到拖动节点的边，作为障碍移动的中间节点不会同时改写其余边。纳入 S2 的拖动回归。另有未跟踪设计输入和临时文件，独立副本采用三份跟踪文件的本地内容。

## 依赖及环境

Windows，Git 2.55.0.windows.5、Python 3.14.6、Node 24.21.0、npm 11.19.0。前端显式使用已安装的 Node 24，默认 PATH 的 Node 16.19.1 低于两仓要求的 22.12。两套 npm lockfile v3 均解析 React/React DOM 19.3.1、TypeScript 5.9.3、Vite 7.3.8。A 另有 react-markdown 10.1.0、remark-gfm 4.0.1、remark-parse 11.0.0、unified 11.0.5。B 为 @xyflow/react 12.12.1。

| 仓库 | 声明与实测关键包 |
|---|---|
| A | Python 3.11+，区间声明见 backend/requirements.txt。FastAPI 0.165.1、Uvicorn 0.55.0、Pydantic 2.13.5、httpx 0.28.1、python-dotenv 1.2.4、jsonschema 4.26.0 |
| B | backend/requirements.txt 声明 FastAPI/Pydantic/SQLAlchemy/Alembic 等区间；requirements-pm.txt 锁 httpx 0.28.1，tech/pyproject.toml 锁 Pydantic 2.13.5、Python 3.11+。共用上述版本和 SQLAlchemy 2.1.9、Alembic 1.20.1 |
| C | pyproject.toml 声明 Python 3.11+、运行标准库、dev jsonschema >=4.22。实测 jsonschema 4.26.0。外部执行依赖 Git、按适配器需要的 Codex 或 Docker 和固定镜像。Docker CLI 未从本机 PATH 找到，本轮未配置在线模型 |

测试环境安装 pytest 8.4.2。Python 依赖的实际解析版本仅作为本次复现记录。

## 本机实测

| 范围 | 入口 | 结果 |
|---|---|---|
| A 后端 | `python -m pytest -q -rs tests backend/tests spec_handoff/tests` | **409 通过，8 跳过**，退出 0。4 个可选模拟 benchmark、2 个在线对比、2 个需要运行 SE 服务 |
| A 前端 | `npm ci`、`npm run build`、`node --experimental-strip-types --test tests/*.test.mjs` | 构建通过，**24 通过** |
| B 后端与 PM | 设 `PYTHONPATH=<checkout>/backend;<checkout>/tech`，`python -m pytest -o addopts= -q -rs backend/tests backend/tests_pm --basetemp <独立目录>` | **208 通过，1 跳过**，退出 0。真实 Provider opt-in 跳过；含模拟传输验收。最初把检出放进交付 Git 仓库内导致 9 失败，测试使用检出父目录作为证据位置，被其仓库外证据门禁拒绝。改在独立临时目录检出后通过 |
| B 固定基线前端 | `npm ci`、`npm run build`、`npm test`、`npm run test:browser` | 构建通过，**17 个域测试、1 个浏览器测试通过** |
| B 本地画布差异副本 | 基线 `afa88c2` 加上本地三个文件，运行相同前端命令 | 构建通过，**19 个域测试通过**；浏览器首轮在等待 PNG 下载时超时（退出 1），保持同一构建重跑通过（退出 0）。列为间歇性回归，原因未确定 |
| C 原型 | `python -B -m unittest discover -s prototype/tests -t . -q`、`node --check prototype/web/app.js` | **94 通过**，JS 语法检查退出 0。含 19 个 Agent 测试 |
| A → B 规格正文样例 | 从 TW2 import `spec_handoff.export.check_export/content_hash`；从 TW1 import `DesignSpecContent.model_validate` 与 `flowstudio_contracts.base.content_hash` | 2 个样例均无 A 校验 findings，B 严格解析成功，双方摘要一致。campus-meeting 为 `66912432ab4f35b338e6c06a582722bd920a796879974195206f3ceae60691`，meeting-discussion 为 `e24615b67591dd66f42c16abf1c1cc87dce2c0498411b936cbe92aa3fe6b4214` |

本机日志和测试副本在交付工作区的 `.s0-audit/`。日志包括 `discussion-tests.log`、`discussion-npm.log`、`planning-clean.log`、`planning-npm.log`、`planning-browser.log`、`planning-local*.log`、`contract-hashes.log` 和 `execution-tests.log`。保留首次失败日志供比较。C 出现 Python 3.14 路径 API 弃用警告，A/B 有 Starlette 测试客户端弃用警告。

## 源码证据和完成边界

- A 的 `DiscussionEngine` 和 `DiscussionService` 覆盖会话流转、角色质疑/回应、定向修订、独立评审和签收。 `EngineeringModule` 提供已实现的进程内接口，现有提交仍能走历史跨服务方式。签收的样例哈希验证覆盖正文兼容，部署中 A→B 持久化链路未跑。
- B 的 `PlanningCoordinator`、`prepare_plan` 和 orchestrator 覆盖生成、服务器图校验和保存；旧的 [REAL 报告](https://github.com/cocoliler/SE-lib/blob/1ff5a3b4c5f37b8a52e8409a8b85b1fcc22fb551/docs/testing/REAL_ACCEPTANCE_REPORT.md) 基于 `74cf212`，本轮真实 Provider 未复跑。
- C 的 `ExecutionService` 有正式 scheduler、SQLite journal、产物登记、人工动作和恢复。默认 `_code` 仍调用既有 `execute_coding` 适配器；新 `engineering_agent` 有独立 CLI 和真实 Git worktree/补丁路径。新增测试由可控模型和检查器替身驱动真实 Git 操作。 [Phase 1 报告](https://github.com/wzz2006/wf-observability/blob/d2123ad1b9a08ccfdebfc6fc58e69b7ed9df77a3/docs/ENGINEERING_AGENT_PHASE1.md) 记录真实模型与 Docker A/B/C 样例预检阻塞；本轮未复跑在线样例。原生 Agent 接入正式服务以及实际程序交付属于后续验收。
- 本阶段产物为 S0 文档、基线复测和本地差异核对。统一 AppShell、统一库与项目、真实签收规划运行闭环、全套视觉/性能基线和发布授权仍待完成。具体实施门禁见 [ROADMAP](ROADMAP.md) 与 [REGRESSION_PLAN](REGRESSION_PLAN.md)。
