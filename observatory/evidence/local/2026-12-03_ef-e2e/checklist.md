# EF 验收清单 · 2026-12-03（MOCK 轮次，2026-12-04 回归复核）

> 本目录的产物由 `make_e2e_evidence.py` 一次生成，除标注「未验证」的条目外都可原样复跑。
> **全部证据来自 MOCK 模式 + Mock 上游（`prototype/fixtures/mock_upstream.py`）**，不是 A/B/D 真实服务。

| 文件 | 内容 |
|---|---|
| `input.json` | 启动请求、Mock 上游地址、审批决定、`/context` 快照 |
| `events.jsonl` | 完整事件账本（1 行 1 事件，49 条） |
| `run-snapshot.json` | 终态 `RunSnapshot 1.0` |
| `report.json` / `report.md` | 复盘报告 1.1 的 JSON 与 Markdown 两种导出 |
| `workspace.json` | 三阶段工作台响应（讨论/计划/运行） |
| `environment.json` | 提交号、Python/Node 版本、本轮 Run 摘要、截图状态 |
| `make-e2e.txt` | 生成过程输出 |

## 一、E 侧

| 项 | 判据 | 证据 | 结论 |
|---|---|---|---|
| E1-a `EventStore` 门面 | 原子写入、游标、`event_id` 去重、`STALE_SNAPSHOT`、`IDEMPOTENCY_CONFLICT`、重建一致 | `prototype/tests/test_event_store.py`（9 项） | 通过 |
| E1-b 列表摘要 `source`/`mode` | 演示与执行两类都能区分 | `f0-command-smoke.txt`「列表摘要带 source/mode」 | 通过 |
| E1-c 统一错误信封 | 400/404/409 都含 `code/message/retryable/path` | `test_http.py::test_error_envelope_always_carries_four_fields`；`f0-command-smoke.txt` 三条 409/400 断言 | 通过 |
| E1-d SSE 契约 | `after_seq`/`Last-Event-ID`/心跳/`INTERRUPTED` 不断流/`stream-end` 只在终态 | `test_http.py`（stream 三项） | 通过 |
| E2-b `/workspaces` | 三态 AVAILABLE/PENDING/UNAVAILABLE；超时 5s；请求体不能传 URL | `test_workspaces.py`（9 项）；`f1-workspace-smoke.txt` | 通过 |
| E2-c 报告扩展 | 两次复算一致；Mock Run 的 `decisions` 与事件一致 | `test_report.py`（9 项）；`report.json` | 通过 |
| E2-d `report?format=md` | 含 run_id、profile、decisions、blocks | `report.md`；`f2f3-flow-smoke.txt`「Markdown 导出」 | 通过 |
| E2-a 契约 PR | schema 1.1 + 样例，历史 1.0 样例仍可校验 | `contracts/postmortem-report.schema.json`、`test_report.py` 双版本校验 | 通过（**待主控 M2 签字**） |
| E2-e G-01 转发路由 | 未获批，未实现 | `ef-decision-requests.md` G-01 | 未实现（按裁决执行） |

## 二、F 侧

| 项 | 判据 | 证据 | 结论 |
|---|---|---|---|
| F0-a 错误信封解析 | 统一抛 `code/retryable/path` | `app.js::ApiError` + `api()`；`f0-command-smoke.txt` | 通过 |
| F0-b 命令信封 | 每次点击新 `Idempotency-Key` + `expected_seq`；重复提交不产生第二个 Run | `f0-command-smoke.txt`「同键同体重放不推进快照」「同键异体 409」 | 通过 |
| F0-c 模式徽标 | REAL/MOCK/演示 三种，列表与详情都显示 | `app.js::modeBadge/modeInfo`；`ef-visual/screenshots/04-real-executor-unavailable.png` | 通过 |
| F0-d 回放只读 | `at_seq` 下所有操作控件禁用 + 横幅 | `renderHeader`/`renderInspector`/`runCommand` 三重拦截 | 通过 |
| F0-e 时间线连续 | `seq > currentSeq + 1` 时 `/events?after_seq` 补齐 | `app.js::backfillGap` | 通过 |
| F1-a 项目页路由 | `#/workspace/:session_id` 三张阶段卡 + `view_url` 跳转 | `workspace.js`；`f1-workspace-smoke.txt` 全 15 项；`ef-visual/screenshots/06-workspace.png` | 通过 |
| F1-b 签收稿交接 | 表单 + 版本冲突呈现；写路由待 G-01 | `workspace.js::wsHandoffForm/wsPreviewHandoff` | 表单可用、提交禁用（依赖 G-01） |
| F1-c 计划图 | 按 `parallel_batches` 分层；PENDING 显示未选择 | `f1-workspace-smoke.txt`「计划 AVAILABLE 且带分层批次」 | 通过 |
| F1-d 启动 Run | `mode/plan_revision_id/binding_id`；一次提交一个 Key；成功跳转 | `workspace.js::wsLaunchRun` | 通过 |
| F2-a 操作驱动 | 只按 `allowed_actions`/`task_actions`；点击前重取快照；`STALE_SNAPSHOT` 只刷新不重发 | `f2f3-flow-smoke.txt` 三条；`app.js::runCommand` | 通过 |
| F2-b 审批面板 | `approval_id` + 测试证据；理由必填；驳回展示阻断 | `f2f3-flow-smoke.txt`（通过/驳回/复盘记录驳回理由） | 通过 |
| F2-c Attempt 列表 | `status/duration_ms/error/checks[]`/产物链接 | `app.js::attemptCard`；`checks` 取自尝试终止事件 | 通过（真实 `checks[]` 见第五节；「两次尝试并存」已在 MOCK 通路真实点过） |
| F2-d INTERRUPTED | 提示重启、只给 resume/cancel | `f2f3-flow-smoke.txt`「服务重启后变 INTERRUPTED」 | 通过 |
| F2-e 暂停可见性 | 已完成任务保留、后继不推进 | `f2f3-flow-smoke.txt`「暂停时已完成任务保留」 | 通过 |
| F2-f 连接状态 | 实时/重连中/已结束；断线后游标连续 | `setStreamState`、`backfillGap` | 通过 |
| F3-a 复盘跳转 | 失败/耗时/审批可点回任务、Attempt、事件高亮 | `app.js::jumpToTask/highlightEvents`；`ef-visual/screenshots/03-mock-postmortem.png` | 通过 |
| F3-b 交付清单复算 | 只列 VALID；下载后复算 SHA-256 比对 | `f2f3-flow-smoke.txt` 两条 | 通过 |
| F3-c 产物→任务/测试记录 | 交付物点回生产任务与 `test_report_artifact_id` | `app.js::deliveryList/testRecordFor` | 通过 |
| F3-d 双 Run 对比 | profile/execution/metrics/decisions/blocks 并列 | `f2f3-flow-smoke.txt`「两条 Run 的复盘可并列」 | 通过 |
| F3-e 导出 | JSON + Markdown | `report.json` / `report.md` | 通过 |

## 三、仍未验证（依赖其他角色或真机）

| 项 | 原因 | 何时补 |
|---|---|---|
| REAL 的真实交付执行器（`delivery.*` 接 D 的实现） | 缺 `cases/desktop-todo/`；本轮的 REAL 轮次用的是注册位 + 桩执行器，只验到「编码任务因 codex 未安装而失败」这一跳 | 主控给出 D 的提交号与执行器实现后 |
| 真实 Codex 编码链路（`coding.codex`） | 本机未安装 codex CLI，REAL 轮次停在 `EXECUTOR_UNAVAILABLE` | 安装 codex 后按 `f2_real_coding.md` 的步骤补一轮 |
| `EXECUTOR_UNAVAILABLE` 之外的执行器错误（如 `CHECK_SANDBOX_UNAVAILABLE`） | 需要真实 codex 沙箱环境 | 同上 |

## 五、本轮补充（可视化走查，2026-12-03 晚）

用 `evidence/local/2026-12-03_ef-visual/visual_runs.py` 一次跑完「真失败 → 点重试 → 成功 → 审批 → 终态」与「REAL 缺执行器 → 额度耗尽 → 阻断」，再用最小的 CDP 客户端（`cdp_shot.py`）抓图，共 **18 项断言 + 6 张截图**：

| 证据 | 内容 |
|---|---|
| `screenshots/01-mock-retryable-failed.png` | 首次尝试真实失败（exit 2）、`TEST_FAILED` 可重试、检查项 `todo.storage-tests exit 2 172ms`、服务端给出的 `retry` 动作渲染成按钮 |
| `screenshots/02-mock-two-attempts.png` | 点击重试后 Attempt 1 失败 / Attempt 2 成功并存，Run 走到「已完成」 |
| `screenshots/03-mock-postmortem.png` | 同一 Run 的复盘：`retried=1`、T01 `attempt_count=2` |
| `screenshots/04-real-executor-unavailable.png` | REAL 徽标 + `EXECUTOR_UNAVAILABLE`（codex 未安装）+ 诊断区 |
| `screenshots/05-real-blocked-postmortem.png` | REAL 复盘的「阻断与失败」：`EXECUTOR_UNAVAILABLE` / `BUDGET_EXCEEDED`，任务 T01 两次尝试 |
| `screenshots/06-workspace.png` | 项目页三阶段：讨论 AVAILABLE、计划 AVAILABLE（5 个并行批次）、运行记录两条（REAL 失败 + MOCK 完成） |
| `visual-manifest.json` | 两个 Run 的 id、状态、`checks[]`、阻断代码，以及每张截图的 URL |

**这轮走查发现并修掉的两个真缺陷**（此前 DOM 契约冒烟测不出来）：

1. `workspace.js::wsShow()` 读的是 `wsElements.page`，而缓存键是 `workspacePage` —— 项目页**从未显示过**（`wsShow` 一直提前返回）。已改为 `wsPageElement()` 统一取值。
2. `app.js::syncLocation()` 用 `replaceState` 丢掉 `location.hash` —— 打开 `#/workspace/...` 会被运行视图顶回首页。已在重写 URL 时保留 hash，并让运行视图在项目页路由上不抢选 Run。
3. 附带修掉：`attemptDetail()` 只认 `attempt.finished`，失败尝试的事件是 `attempt.failed`，导致「失败那次尝试」的 `exit_code/checks/usage` 永远不显示。


## 四、复跑命令

```bat
:: 全量单测（2026-12-04 复核：118 通过 / 0 跳过）
D:\Python312\python.exe -B -m unittest discover -s prototype/tests -t .

:: 前端语法
node --check prototype/web/app.js
node --check prototype/web/workspace.js

:: 三个冒烟（仓库根目录）
D:\Python312\python.exe -B evidence/local/2026-12-03_ef-baseline/f0_command_smoke.py
D:\Python312\python.exe -B evidence/local/2026-12-03_ef-baseline/f1_workspace_smoke.py
D:\Python312\python.exe -B evidence/local/2026-12-03_ef-baseline/f2f3_flow_smoke.py

:: 归档（会覆盖本目录的 events/snapshot/report）
D:\Python312\python.exe -B evidence/local/2026-12-03_ef-e2e/make_e2e_evidence.py

:: 归档后校验 F3 渲染契约（E 产物字段 ↔ F 读取字段）
D:\Python312\python.exe -B evidence/local/2026-12-03_ef-e2e/f3_report_contract.py

:: 可视化走查：真失败→重试→成功、REAL 缺执行器、6 张截图（需本机 Edge）
D:\Python312\python.exe -B evidence/local/2026-12-03_ef-visual/visual_runs.py
:: 只要断言不要截图
D:\Python312\python.exe -B evidence/local/2026-12-03_ef-visual/visual_runs.py --no-shots
```

## 六、2026-12-04 补充回归

- Python 3.12.10：全量 **118 项通过 / 0 跳过**。
- FlowStudio 观测 API：`python -m pytest tests/test_observation_api.py -q`，**10 项通过**，含真实本地 E HTTP 联调。
- F0、F1、F2/F3 冒烟：**48 项断言通过**；F3 报告契约：**20 项断言通过**。
- `node --check prototype/web/app.js`、`node --check prototype/web/workspace.js` 和 FlowStudio 前端 `npm run build` 均通过。
