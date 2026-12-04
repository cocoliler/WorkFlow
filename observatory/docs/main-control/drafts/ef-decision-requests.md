# EF 裁决单（R-01 ~ R-07 / G-01 ~ G-03）

| 项 | 值 |
|---|---|
| 提交人 | E + F 负责人 |
| 提交时间 | 2026-12-03 |
| 核对基线 | `wf-observability@c24bf83`（`main`）、`muti-agent-discussion@b4d2b33`、`SE-lib@1ff5a3b` |
| 用途 | 请主控在 M2 范围内答复；本文是**草案**，不改动 `03-contracts.md` 等主控文件 |
| 说明 | 每项都附「裁决前默认做法」，因此答复前不会阻塞开发 |

## 一、归属类裁决（R）

| 编号 | 事项 | 现状与冲突 | 建议 | 裁决前默认做法 |
|---|---|---|---|---|
| R-01 | 存储入口归属 | `ExecutionJournal` 落在 C 的 `execution/journal.py`（事务、`event_id` 去重、`STALE_SNAPSHOT`、`IDEMPOTENCY_CONFLICT` 已实现）；`05-work-packages.md` 把 `event_store.py` 划给 E，`03-contracts.md` §6 又写「C 与 E 共用存储入口，E 是持久事件写入口」 | 二选一：①C 发起纯移动 PR，`journal.py` → `wf_observe/event_store.py`，`service.py` 改 import；②维持现状，修订 05 的落点描述 | E 新建 `event_store.py` 作**门面**（`EventStore` 包装 `ExecutionJournal` 的公开方法并补只读投影），不改 `execution/` 任何文件 |
| R-02 | `runtime.py` 归属 | 任务书未指定；文件含 `RunStore`、`SimulationManager`、`report_events`，是 E2 复盘扩展的落点；C 依赖其中 `RunNotFound`/`RunStore`/`summarize_run`/`now_iso`/`report_events` | 登记 `prototype/wf_observe/runtime.py` 为 E 维护，C 依赖的符号签名不变 | E 在分支上扩展 `report_events`，不改函数名与签名 |
| R-03 | 契约缺口 G-01/G-02/G-03 是否受理 | 见第二节 | 主控在 03 补充接口 | F 用响应样例开发；E 不实现未登记的写路由 |
| R-04 | `prototype/README.md` 旧表述 | 开头仍写「执行、事件、Run API、SSE 和观测界面在 `SE-lib-main` 内实现」，与 v0.2 三仓职责冲突 | 主控修订 README | E/F 不改 |
| R-05 | 本地端口约定 | README 示例执行服务 `8010`；A `8003`、B `8002`；演示 `8000`；EF Mock 上游用 `18003`/`18002` | 写入 D3 的一键联调说明 | 按此执行 |
| R-06 | F 能否在 `prototype/web/` 新增文件 | 任务书只点名 `index.html`/`app.js`/`styles.css` | 允许新增（如 `workspace.js`），`index.html` 保持唯一入口，PR 说明 | 已在分支新增 `workspace.js` |
| R-07 | Mock 上游夹具归属 | `prototype/README.md` 声明本目录存放「联调夹具」，但 05 未指定负责人 | E 认领 `prototype/fixtures/mock_upstream.py` | 已实现并用于 E/F 单测与浏览器联调 |

## 二、契约缺口（G，需在 03 补充）

| 编号 | 缺口 | 影响 | 建议 |
|---|---|---|---|
| G-01 | 工作台发起「签收稿交接」时，浏览器不能直连 A（03 §2 要求上游地址只来自可信配置、启动请求只传业务标识），但 03 未定义作业三侧的转发入口 | F1 的「签收稿交接」无法落地 | 新增 `POST /api/v1/workspaces/{session_id}/handoffs/{draft_id}/submit`，E 透传到 A 同名接口并带 `Idempotency-Key` |
| G-02 | 未定义「列出某规格下可选计划版本」的 B 接口 | F1 的「选择计划」无数据源 | B 补 `GET /api/v1/spec-revisions/{id}/plan-revisions`；在那之前 F1 让用户填 `plan_revision_id` |
| G-03 | 未定义「列出某计划的执行绑定」的 B 接口，只有按 `binding_id` 读取 | F1 的「选择执行绑定」无数据源 | 同上；或 `/workspaces` 增加可选 `binding_id` 参数并回显 `plan.binding` |

## 三、随本次提交一并报备的偏差

| 编号 | 事项 | 说明 |
|---|---|---|
| N-01 | 分支粒度 | EF 方案 §8.1 要求「每个任务一个短分支」。本轮为单人顺序交付，改为单分支 `ef/integration` + 每个任务卡一个提交，PR 时可按 commit 拆分 |
| N-02 | 复盘报告版本号 | `postmortem-report.schema.json` 根对象 `additionalProperties:false` 且 `schema_version` 为 `const "1.0"`。新增字段属**不兼容**扩展（旧 schema 无法校验新文档），因此 `schema_version` 升为 `1.1`，schema 用 `enum ["1.0","1.1"]` 同时接受历史样例。若主控要求保持 1.0，请答复后回退 |
| N-03 | `06-acceptance.md` 测试数 | 已区分 v0.1 原始基线与集成版本；集成版本测试数和当前结果记在主仓库 `docs/integration/WF_OBSERVE.md` |
| N-04 | 关键路径并列 | 全部 Attempt `duration_ms=0` 时 `report_events` 的 `critical_path` 只返回一个任务（`['T01']`），因 `max()` 取首个最大值。E 在 E2-c 改为等权时按路径长度决胜，属 E 领地内修复 |
| N-05 | F0 退出条件中的「失败重试」 | **已关闭（2026-12-03 晚）**。原判断「MOCK 恒 SUCCEEDED，产不出可重试 FAILED」成立，但 `ExecutionService(mock_handler=...)` 是公开构造参数：本轮用桩执行器启动真实子进程（检查命令 `exit 2`），跑出 `TEST_FAILED` + `exit_code=2` + 真实 `checks[]`，UI 真实点过「重试」，形成 Attempt 1 失败 / Attempt 2 成功并存，Run 走到 SUCCEEDED。未改 `execution/**`，也未污染默认 MOCK 语义（桩只在证据脚本里注入）。证据：`evidence/local/2026-12-03_ef-visual/`（18 项断言 + 6 张截图） |
| N-06 | `STALE_SNAPSHOT` 的 `retryable` | 附录 A 把过期点击归为「重取快照、要求用户重新操作（不自动重发）」，因此 C 抛出的 `ExecutionError("STALE_SNAPSHOT", status=409)` 保持 `retryable=False` 是符合语义的：同一请求体重发仍然过期。F 按 `code` 分支处理，不依赖 `retryable` |
| N-07 | 页面级缺陷（已自行修复） | 可视化走查发现三处前端真缺陷，均在 F 领地内修复：①`wsShow()` 读 `wsElements.page` 而缓存键是 `workspacePage`，**项目页从未显示过**；②`syncLocation()` 的 `replaceState` 丢掉 `location.hash`，打开项目页会被顶回运行视图；③`attemptDetail()` 只认 `attempt.finished`，失败尝试的 `exit_code/checks/usage` 从不显示。冒烟只验 DOM 契约与字符串，测不出这类问题——建议各角色都补一轮真浏览器走查 |

## 四、转交其他角色（不属 E/F，记录后不等待）

| 对象 | 事项 | 证据 |
|---|---|---|
| C | Windows 保留设备名检查曾调用 Python 3.15 已移除的 `PureWindowsPath.is_reserved()` | 已在集成版本改为跨版本检查；新增路径安全用例在 Python 3.12 和 3.15 均通过 |
| C | `summarize_run` 未透出 `mode`，E 将在列表摘要层补 `source`/`mode`，不触碰 `service.py` | 本轮 E1-b |
| C | `POST …/actions` 的响应快照是 `append_events` 之后、`_advance()` 之前的状态，`allowed_actions` 可能比真实状态早一步（实测：暂停响应里仍带 `approve/reject`，随后 `/context` 已为空）。F 因此每次命令后都重取快照，不把 POST 响应当终态；若 C 希望响应即终态，需在 `_advance` 后重新取快照返回 | `evidence/local/2026-12-03_ef-baseline/f2f3-flow-smoke.txt` 第 2–3 行 |
| D | `cases/desktop-todo/` 与 `prototype/wf_observe/delivery/` 均未创建，C2/D1 无法真跑 | `git ls-tree` 无该目录 |
