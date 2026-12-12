# S3.2 PM Agent 与项目规划

日期：2026-12-04（Asia/Shanghai）。基线为 S3.1 `b5a5f1a`；源代码固定在 [SE-lib main @ 1ff5a3b4](https://github.com/cocoliler/SE-lib/tree/1ff5a3b4c5f37b8a52e8409a8b85b1fcc22fb551)。独立工作分支 `codex/s3-2-planning`。

## 实施与复用

| 模块 | 复用和适配 |
|---|---|
| PM 核心 | `backend/planning/pm/` 迁入 SE-lib planner、prompt、parser、budget、types、ports、real_validation 及 DeepSeek/Fixture Provider，调整本仓 import。保留原 JSON 契约、修复反馈、预算、诊断和 Provider HTTP 边界 |
| 图与规格 | 复用 SE-lib TaskProposal、Task、PlanningConfig 和确定性编排。通过 S3.1 的同进程 `SpecHandoffService.read` 获得同项目、已经签收并完成交接的不可变规格；保存版本 ID 与摘要，生成和应用时重新核验 |
| 规划服务 | 参考上游 PlanningCoordinator 的认领、事务外模型调用、结果校验和落库边界。保留原有界线程队列，SQLite 作为持久的待派发来源；单线程队列轮询去重。Windows 文件锁防止多个应用实例同时恢复同一库 |
| 配置和观测 | 使用 S2 统一配置与 `DEEPSEEK_API_KEY`，可用 `FLOWSTUDIO_PM_MODEL` 单独配置服务器 PM 模型。统一事件账本记录 queued、started、finished、applied，保存阶段、耗时、尝试码、结果与关联 ID |
| 计划审核 | 规划页在原 AppShell 中提供规格和模式选择、历史、候选展开、错误、取消、重试和显式确认。候选与冻结计划分表；应用前确认低影响假设并重算派生结果。计划应用采用同项目、同模式的版本 CAS，重复同参数应用返回同一版本 |
| SQLite 增量 | `planning_jobs`、`planning_frozen_revisions` 和版本记录属规划域，复用同库 `plan_revision_refs` 注册端口。冻结正文、引用和事件同事务提交。TEST 与 REAL 的版本头分开 |

原 TaskProposal 已覆盖任务 ID、名称、目标（`description`）、需求引用、前置依赖、建议角色、优先级、验收条件、产物与假设。保留上游字段与语义。关键假设和 blocking questions 阻止应用。服务额外拒绝缺少任一原需求引用的候选，包含 should/could，列出未覆盖 ID。整份规格进入现有预算估算，超预算显式失败。

## Windows 启动与验证命令

在 `frontend` 执行 `npm.cmd ci` 和 `npm.cmd run build`；回到仓库根目录，在正常 Python 环境中执行 `python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000`。进入同一项目的规划标签，选择已经正式交接的签收版本。固定样例需显式选择 TEST 及 fixture ID。真实模式只使用已配置的 Provider，失败时保留真实模式和失败原因。

| 检查 | 命令与本轮实测 |
|---|---|
| FlowStudio Python 全量 | `python -m pytest -q -rs tests backend/tests spec_handoff/tests`。**496 通过、9 跳过**，退出码 0 |
| 最终规划专项 | `python -m pytest -q -rs tests/test_planning_service.py tests/pm_core tests/test_planning_handoff.py tests/test_project_platform.py`。**87 通过、1 跳过**，退出码 0；含最终超时用例 |
| PM 核心 | 迁移并执行上游 PM 核心断言。显式联网验收项按默认关闭，MockTransport 覆盖 DeepSeek HTTP 协议与错误处理 |
| 前端 | `npm.cmd run build` 成功；`node --experimental-strip-types --test tests/*.test.mjs` 24 通过 |
| Chromium | 从同一项目选择学生选课规格和 TEST 样例，生成候选、展开审核并确认冻结 v2。Windows 单进程用临时数据库启动 |
| 在线模型 | 本次环境未配置真实密钥。验证了调用前 `MODEL_AUTH` 失败，以及复用 DeepSeek Provider 的离线传输协议。线上模型调用、实际计费和模型语义质量均未核验 |

### 双项目及失败用例

- 会议室预约使用上游 campus fixture，学生选课使用明确标记的本地 fixture。两套候选均通过原结构和图校验，分别覆盖 8 个与 2 个输入需求。DeepSeek MockTransport 还读取两份实际请求中的全部规格，并返回相应预设内容，以验证真实模式的输入路由。
- HTTP 测试替身先返回截断，再返回正确候选，运行成功并保留第一次截断诊断。持续无效任务 JSON 触发结构拒绝；遗漏 should 需求 `R2` 的候选触发 `REQUIREMENT_COVERAGE`；读取超时保留 `MODEL_TIMEOUT`。
- 测试验证同键重传、异体冲突、跨项目拒绝、未完成交接拒绝、待审核候选无法直接改写冻结计划、同版本 CAS 冲突、重复确认回读、运行中取消并中止 Provider、显式重试以及重启后排队续跑。
- 崩溃发生在 RUNNING 时标记 `PROCESS_INTERRUPTED`，由用户显式重试。历史任务和已冻结版本可读。取消阻止迟到候选发布，Provider 侧已经发生的调用费用无法回退。

## 剩余问题

- 配置凭据后，使用经授权的非敏感项目规格独立验收真实 DeepSeek 的任务相关性、完整性、耗时和用量。现有 `python -m backend.planning.pm.real_validation --help` 提供显式在线验收入口，证据写到仓库外。
- 当前单实例、单规划工作者。过长规格返回预算诊断，分段规划需独立验证跨段依赖、需求覆盖和总预算后接入。
- 画布编辑、持久化布局和工程执行接线后续接入。执行入口需要明确拒绝 TEST 冻结计划进入真实执行。
- 原 SE 文件树未发现根许可证，保留来源和迁移映射，公开分发前仍需确认复用许可。
