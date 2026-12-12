# EF 交接包（P4-5）

| 项 | 值 |
|---|---|
| 分支 | `ef/integration` |
| 基线 | `main@c24bf83` |
| 提交链 | `561679c` P0 → `800da72` E1 → `613f462` E2-a → `59984d4` E2-b → `677f3b0` E2-c → `3a00052` F0 → `db2fa90` F1 → `dd557e5` F3 → `d31ebc8` F3 清理 → `804ecfd`/`5ae10ab` P4 → 本轮「可视化走查」提交 |
| 验证环境 | Python 3.12.10（`D:\Python312\python.exe`）、`jsonschema 4.26.0`、Node 22、Edge 158（截图用 CDP，**未装 playwright**） |
| 证据目录 | `evidence/local/2026-12-03_ef-baseline/`（冒烟原文）、`evidence/local/2026-12-03_ef-e2e/`（归档包，含 `checklist.md`）、`evidence/local/2026-12-03_ef-visual/`（真失败/重试/REAL 分支 + 6 张截图） |
| 模式说明 | 主体证据是 MOCK；`ef-visual` 补了两轮：MOCK（桩执行器，真实子进程）与 **REAL**（真实 git 仓库、codex 未安装 → `EXECUTOR_UNAVAILABLE`） |

## 一、逐模块交接

| # | 模块 | 提交 | 主要文件 | 输出样例 | 通过命令 |
|---|---|---|---|---|---|
| 1 | P0 环境、Mock 上游、裁决单 | `561679c` | `prototype/fixtures/mock_upstream.py`、`docs/main-control/drafts/ef-decision-requests.md` | `evidence/.../mock-smoke.txt`（49 事件、7 产物） | `python -B evidence/local/2026-12-03_ef-baseline/mock_smoke.py` |
| 2 | E1 事件与快照收口 | `800da72` | `wf_observe/event_store.py`、`server.py`、`tests/test_event_store.py` | `f0-command-smoke.txt` 的列表/信封段 | `python -m unittest prototype.tests.test_event_store` |
| 3 | E2-a 契约 PR（报告 1.1） | `613f462` | `contracts/postmortem-report.schema.json`、`contracts/examples/*` | `contracts/examples/postmortem-report.v1.1.json` | `python -m unittest prototype.tests.test_report` |
| 4 | E2-b `/workspaces` | `59984d4` | `wf_observe/workspaces.py`、`tests/test_workspaces.py` | `evidence/.../f1-workspace-smoke.txt`、`workspace.json` | `python -m unittest prototype.tests.test_workspaces` |
| 5 | E2-c/d 报告扩展 + Markdown | `677f3b0` | `wf_observe/runtime.py`、`server.py` | `report.json`、`report.md` | `python -B evidence/local/2026-12-03_ef-e2e/make_e2e_evidence.py` |
| 6 | F0 客户端基础层 | `3a00052` | `web/app.js`、`web/index.html`、`web/styles.css` | `f0-command-smoke.txt`（19 项断言） | `python -B evidence/local/2026-12-03_ef-baseline/f0_command_smoke.py` |
| 7 | F1 三阶段项目页 | `db2fa90` | `web/workspace.js`、`web/index.html`、`web/styles.css` | `f1-workspace-smoke.txt`（15 项断言） | `python -B evidence/local/2026-12-03_ef-baseline/f1_workspace_smoke.py` |
| 8 | F2/F3 复盘与交付 | `dd557e5` | `web/app.js`、`web/styles.css` | `f2f3-flow-smoke.txt`（14 项断言） | `python -B evidence/local/2026-12-03_ef-baseline/f2f3_flow_smoke.py` |
| 9 | 可视化走查 + 三处前端缺陷修复 | 本轮 | `web/workspace.js`、`web/app.js`、`evidence/local/2026-12-03_ef-visual/` | `visual-manifest.json` + `screenshots/01..06`（18 项断言） | `python -B evidence/local/2026-12-03_ef-visual/visual_runs.py` |

第 9 项怎么做的（评审可复跑）：

- **桩执行器**：`visual_runs.py::make_handler` 通过 `ExecutionService(mock_handler=…)` 注入，每个交付动作都起真实子进程（`stage_stub.py`），检查命令用 `python -c "sys.exit(2)"` 产生**真实退出码**；因此 `attempt.failed.payload` 里的 `exit_code=2`、`checks[].duration_ms` 都是实测值。
- **失败重试**：首次尝试返回 `TEST_FAILED(retryable=True)`，UI 点「重新创建 Attempt」（`POST /tasks/T01/actions` 带 `expected_seq` + 新幂等键），第二次成功 → Attempt 1 失败 / Attempt 2 成功并存。
- **REAL 分支**：真实 `git init` 的仓库 + 未安装 codex → `coding.codex` 报 `EXECUTOR_UNAVAILABLE(retryable)`；重试一次后全局 Agent 启动额度（3）用尽 → `BUDGET_EXCEEDED` 收口，复盘「阻断与失败」逐条留痕。
- **未登记执行器**：另一台只挂 `execution_config` 的实例上，`POST /execution-runs` 直接 **422 `EXECUTOR_UNAVAILABLE`**（`_check_handlers`），这是 D 必须先注册交付执行器的地方。
- **上游被篡改**：改「上游返回的绑定正文」但不动它自报的 `binding_hash` → **422 `SOURCE_MISMATCH`，`path=/binding/binding_hash`**。
- **截图**：`cdp_shot.py` 是最小 CDP 客户端（标准库实现 WebSocket）。`msedge --screenshot` 会被页面的 SSE 长连接 + 轮询定时器挂住不退出，所以改成「导航 → 等指定选择器 → 抓图」。

全量回归（2026-12-04，Python 3.12.10）：`python -B -m unittest discover -s prototype/tests -t .` → **118 通过 / 0 跳过**；
前端：`node --check prototype/web/app.js && node --check prototype/web/workspace.js`。

## 二、可复现的失败样例（评审可直接照着做）

| 场景 | 操作 | 期望 | 出处 |
|---|---|---|---|
| 过期点击 | `POST /api/v1/runs/{id}/actions` 带 `expected_seq = 当前序号 - 1` | `409 STALE_SNAPSHOT`，四字段信封，`retryable=false`（同一请求体重发仍过期） | `f0_command_smoke.py` 第 7 步 |
| 同键异体 | 同一 `Idempotency-Key` 换 `action` 再发 | `409 IDEMPOTENCY_CONFLICT` | 第 6 步 |
| 缺幂等键 | 不带 `Idempotency-Key` 发命令 | `400 INVALID_REQUEST` | 第 8 步 |
| 空理由审批 | `action=approve` 但 `reason="  "` | `400 INVALID_REQUEST` | 第 10 步 |
| 上游不可读 | 把 `WorkspaceReader.fetch` 替换成抛 `OSError` | `GET /workspaces` 仍 **200**，`availability=UNAVAILABLE` | `f1_workspace_smoke.py` 第 6 步 |
| 非法标识 | `GET /api/v1/workspaces/bad%20id` | `400 INVALID_REQUEST`（不在前端拼路径） | `f1_workspace_smoke.py` 第 4 步 |
| 审批驳回 | 对 PENDING 审批发 `action=reject` + 理由 | Run 变 `FAILED`，`attempt.failed` 为 `APPROVAL_REJECTED`，报告 `blocks` 与 `decisions[].reason` 都留痕 | `f2f3_flow_smoke.py` Run B |
| 产物被篡改 | 替换数据目录里某产物文件后下载 | `409 ARTIFACT_INVALID`（服务端核对实发字节）；前端行内标红 | `service.artifact()` + `app.js::downloadArtifact` |
| 服务重启 | `pause` 后关闭再打开执行服务 | Run 变 `INTERRUPTED`，`allowed_actions` 只含 `resume/cancel` | `f2f3_flow_smoke.py` 第 4 步 |

## 三、给主控的合并注意事项

1. **不要改动 `RunSnapshot 1.0` 结构**：F 需要的审批证据（`source_commit` / `test_report_artifact_id`）取自 `approval.requested` 事件负载，`task_actions` 取自 `/context`，都没有扩快照字段。
2. `contracts/postmortem-report.schema.json` 的 `schema_version` 从 `const "1.0"` 改为 `enum ["1.0","1.1"]`，属不兼容演进（N-02），需 M2 明确。
3. `prototype/wf_observe/execution/**`、`cases/desktop-todo/**`、`docs/SOLUTION.md` 等 C/D/主控文件本轮**零改动**（`git diff main --stat` 可核）。
4. 新增 `prototype/web/workspace.js`（R-06）：`index.html` 仍是唯一入口，脚本顺序 `app.js → workspace.js`。
5. `evidence/local/**` 被 `.gitignore` 忽略，证据只在本机留存；需要入库请主控决定存放位置。
6. **两个前端行为变化**（第 9 项带来的，评审请留意）：①`syncLocation()` 现在保留 `location.hash`，且运行视图在 `#/workspace/...` 上不抢选 Run；②新增 `?task=T01` 深链（只做选中，不参与任何状态判断），便于复盘/工单直接引用证据页。
7. `N-05`（失败重试无法验证）已关闭，不再是待办；`N-02`（报告 1.1）仍需 M2 签字，`G-01`（签收稿转发路由）仍未获批、F1 的提交按钮保持禁用。

## 四、E 观测能力补充（2026-12-04）

按 `OBSERVATION_MODEL.md` §9–§10 与 `SOLUTION.md` §6.5 补齐文档已约定、实现尚缺的部分。**不改 `RunSnapshot 1.0` 与复盘报告 1.1 的结构**，避免再引入一次不兼容演进（见 N-02）。

| 文档要求 | 落点 | 说明 |
| --- | --- | --- |
| §9 `GET /api/v1/runs/{id}/export`「导出事件、报告和清单」 | `server.py` + `evidence.py::archive_bundle` | JSON 证据包，`?format=zip` 得 `events.jsonl`/`run-snapshot.json`/`report.json`/`report.md`/`evidence.json`/`manifest.json`；`at_seq` 可导出历史位置 |
| §10.1 `artifact_validation_failures` | `evidence.summary.artifacts` | 与 created/validated 计数同源，由 `artifact.rejected` 事件统计 |
| §6.5 关键路径与瓶颈 | `evidence.bottlenecks` | 最长等待、最长执行、最多重试、最高 Token、最长审批等待，附逐任务明细 |
| §6.5 失败树 | `evidence.failure_tree` | 根因 Attempt 与事件、上游依赖、错误类别、最终处置；`task.blocked` 的错误只存在于事件，故从事件补 |
| §6.5 产物谱系 | `evidence.artifact_lineage` | 摘要、校验状态、生产者 Attempt、冻结计划声明的消费者 |
| 成功标准 1「状态可由账本重建」 | `evidence.summary.replay_matches_snapshot` | 在线用同一批事件重放并与已提交快照比较 |

- 新增测试：`prototype/tests/test_evidence.py`（7 项）+ `test_http.py` 的导出用例；最新全量 **118 项通过 / 0 跳过**。
- FlowStudio 侧 `python -m pytest tests/test_observation_api.py -q`：**10 项通过**，含真实本地 E HTTP 服务的快照、事件分页、复盘与证据联调。
- F0/F1/F2-F3 冒烟：**48 项断言通过**；F3 报告契约：**20 项断言通过**；前端 `npm run build` 与原型 JS 语法检查通过。
- 复盘页新增「导出证据包」按钮（`app.js`），与既有 JSON/Markdown 导出并列，不改变任何既有交互。
- 未改 `execution/**`、`runtime.report_events`、契约 schema；`/report` 的响应与 1.1 schema 保持逐字段一致。

