# WorkFlow 全生命周期优化实施记录

> 依据：`workflow-execution-loop-optimization-proposal.md` 与 `workflow-full-lifecycle-issues-and-optimizations.md`
> 后续路线：`workflow-optimization-next-steps.md`
> 模板体系：`workflow-template-system-design.md`
> 实施日期：2026-12-30

## 1. 已落地能力

| 报告问题 | 实施结果 | 主要入口 |
| --- | --- | --- |
| 规格不可直接验证 | 新增可验证性门禁，识别空泛验收、缺单位时间值、缺边界向量、术语混用和无法映射验证方式的条款 | `GET /api/v1/projects/{project_id}/spec-revisions/{spec_id}/verifiability` |
| 任务 `description` 混合契约与修复历史 | 从冻结任务和签收规格编译结构化任务契约，包含工件格式、关键不变量、约束、禁用项、验证配置、规格摘要和独立 `repair_history` | `GET .../planning-drafts/{draft_id}/task-contracts`、`GET .../planning-plans/{plan_id}/task-contracts` |
| 规划器不能针对错误类型修复 | 图校验修复反馈增加合法需求 ID、可用任务 ID，以及 `UNKNOWN_REQUIREMENT`、`SELF_DEPENDENCY`、`DUPLICATE_ID`、`INPUT_NOT_DEPENDENCY` 的定向修复动作 | `backend/planning/pm/prompt.py` |
| 每个计划修订都复制整套 WorkFlow | IR 记录独立模板版本、父计划、变更任务与可复用任务；同模板且契约未变的任务可由内容寻址缓存直接继承 | `backend/execution/compiler.py`、`backend/execution/node_cache.py` |
| 跨计划修订重复执行 | 新增跨 Run 内容寻址节点缓存；缓存键覆盖任务契约、规格摘要、依赖工件、执行器、模板、验证配置和浏览器 Profile，且只接受已通过最终验证的成功 Run | `backend/execution/node_cache.py` |
| 多文件源码只能塞入单个 JSON | 新增有限多文件 `bundle/tar` 协议；提供 `begin_artifact`、`write_file`、`commit_artifact`，限制文件数、单文件与总大小，并拒绝越界路径和凭据 | `backend/execution/artifact_bundle.py`、`backend/execution/real_runtime.py` |
| 工件无法真实执行 | 节点/组装验证现执行 Python 编译与 unittest、`node --check`、`node --test`，并在存在 `index.html` 时运行宿主 Headless Chromium 门禁 | `backend/execution/assembly_verify.py`、`backend/execution/browser_gate.py` |
| 浏览器问题只能在平台外发现 | 浏览器门禁覆盖本地 HTTP 加载、控制台错误、外部请求、320px 横向溢出，以及宿主机冻结的点击、输入、键盘、视图与表达式步骤；不依赖固定 sleep | `backend/execution/browser_gate.mjs` |
| 执行成功不等于可验收 | `delivery` 返回值新增 `EXECUTION_SUCCEEDED -> ARTIFACTS_MATERIALIZED -> VERIFICATION_PASSED -> DELIVERED` 四阶段，同时保留旧状态字段兼容现有客户端 | `ExecutionService.delivery` |
| 节点超时后只能全链重跑 | 节点每次写入候选、bundle 文件或流式分块后保存有界原子检查点；`NODE_DEADLINE_EXCEEDED` 等可恢复错误允许原 Run 重试，新 attempt 恢复候选与未提交分块 | `backend/execution/node_checkpoint.py`、`ExecutionService._retry` |
| 长文档单次写入易截断/超时 | 文本类产物自动采用 `artifact/stream`，通过 `begin_stream`、`append_stream`、`finish_stream` 分块写入；文档节点获得 180 秒及额外调用/工具预算 | `backend/execution/real_runtime.py`、`backend/execution/compiler.py` |
| 模型同时编写实现和测试导致夹具漂移 | 新增宿主不可变 canonical vectors 注册表与绑定配置；当前提供 `snake-core-v1` 7 项固定状态向量，并在组装/冷复验中强制执行 | `backend/execution/canonical_vectors.py`、`GET .../canonical-vectors` |
| 文档节点看不到最终测试结果 | 文档节点启动前由宿主组装并运行当前代码验证，生成 `verification-manifest/v1` 输入；文档必须引用其中的真实统计，最终报告再次绑定 Release Manifest | `ExecutionService._documentation_verification_summary`、`ACCEPTANCE_REPORT.md` |
| 最终发布依赖人工拼装 | 新增正式 Release：只从已登记、已成功且验证通过的运行中选文件，生成不可变目录、ZIP、`RELEASE_MANIFEST.json`、`SHA256SUMS` 和来源 README | `POST/GET /api/v1/projects/{project_id}/execution-releases` |
| 自动产物与人工文件混淆 | Release 只读取执行证据和冻结组装包，不扫描 `manual_scratch`；每个文件标记 `source_kind=WORKFLOW` 与 `manual_modified=false` | `backend/execution/release_manifest.py` |
| 缺少质量视图 | 新增项目级质量聚合：规划修订、成功/失败 Run、错误码、Token、自动修复、缓存命中率、验证通过率、Release 与真实/替身标签 | `GET /api/v1/projects/{project_id}/execution-quality` |
| 可恢复错误消耗主预算 | `CANDIDATE_SIZE_INVALID`、`CANDIDATE_NO_PROGRESS` 和 bundle 校验错误使用独立小型恢复额度，并向模型返回限制与实际修复提示 | `backend/execution/real_runtime.py` |
| 文档预验证、最终主验证和冷复验重复启动宿主检查 | 新增内容寻址 primary 验证缓存；键覆盖代码/配置产物、验证 Profile、浏览器 Profile、Canonical metadata 与 Python/Node/浏览器运行时指纹，文档变化不使代码验证失效；损坏缓存自动删除并真实重跑，冷复验绝不复用缓存 | `backend/execution/verification_cache.py`、`AssemblyVerify.run` |
| 贪吃蛇浏览器验收依赖临时外部脚本 | 新增宿主内置 `snake-web-v1`：覆盖 DOM、HUD、开始/暂停/恢复/重开、键盘与 pointer 阈值、自然碰撞、最高分及静音持久化、Web Audio、控制台、外部请求和 320px 响应式；支持具名 Profile 与 HTML 入口绑定 | `backend/execution/browser_gate.py`、`GET .../browser-profiles` |
| 检查点正文以 Base64 重复保存 | 检查点升级为 `node-checkpoint/v2` CAS：候选、bundle 文件和流式片段写入内容寻址对象，`state.json` 只存 SHA、大小和引用，加载时逐对象校验摘要并兼容旧 v1 | `backend/execution/node_checkpoint.py` |
| 节点缓存只增不删 | 索引记录最近命中与次数；项目级 GC 清理失效和未最终验证条目、保护其他项目对象、按 LRU 与配额淘汰对象，并在 Run 成功后自动执行和写事件 | `backend/execution/node_cache.py`、`POST .../execution-cache/gc` |
| 失败 attempt 的模型预留持续占用重试预算 | 模型预留增加释放标记；确认结算的回执可在重试前回收，未知用量保留保守占用；质量视图显示回收量、释放调用数及未知预留 | `backend/execution/journal.py`、`ExecutionService._retry` |
| Release 文档数值与最终 Manifest 脱节 | 源文档保持不变，Release 阶段按 `release-render/v1` 渲染占位符；发布包使用渲染后字节，并记录源 SHA、渲染 SHA、Manifest SHA 和规则版本 | `backend/execution/document_render.py`、`backend/execution/release_manifest.py` |
| 节点预算只按静态产物数计算 | 真实模型节点读取同节点/同源任务的最近 20 条记录：可恢复失败增加调用/工具/Token/时间，连续稳定简单任务缩减预算并记录来源；工具和门禁节点不进入自适应 | `backend/execution/adaptive_budget.py`、`node.budget.adapted` |
| 节点累计 Token 过早硬失败 | 真实模型默认采用节点 Token 软预算：超限只写一次提示并继续，Run 级总 Token 仍是硬上限；绑定可选择 `soft`、`off`、`hard`，上下文窗口、单次输出、模型调用、工具调用和时长始终为硬限制 | `token_budget_mode`、`node.budget.soft_exceeded`、`journal.track_model_reservation` |
| 单 Run 宿主检查串行 | 每个组装的语法/测试、Canonical vectors 与浏览器检查进入最多 4 线程的宿主检查池；临时浏览器启动失败只在 DevTools endpoint 未建立时有限重试一次 | `backend/execution/assembly_verify.py`、`backend/execution/browser_gate.py` |
| 优化配置和来源主要藏在 API | 执行页可选择 Canonical/浏览器 Profile 与目标路径；运行页显示预算、缓存、GC 事件和语义摘要；任务检查器显示复用、重算、检查点与预算来源；交付页分栏主验证/冷复验、缓存容量并展示 Release 渲染来源和三类 SHA | `frontend/src/execution/ExecutionWorkspace.tsx`、`DeliveryWorkspace.tsx`、`TaskInspector.tsx` |

## 2. 节点续跑与长文档

真实 Agent 节点会在候选写入、bundle 文件写入和流式分块追加后原子保存检查点。`NODE_DEADLINE_EXCEEDED`、Token/调用预算和模型无工具进展等可恢复错误允许直接重试原 Run；新 attempt 会恢复候选 SHA、未提交 bundle 文件与流式缓冲，不需要新建计划版本。

文本类交付物（`.md`、`.txt`、`.rst`）自动选择 `artifact/stream`，协议为：

1. `begin_stream(deliverable_id, reset)`；
2. 多次 `append_stream(deliverable_id, chunk)`；
3. `finish_stream(deliverable_id, expected_sha256)`；
4. `submit()`。

单个流式文档上限 128 KiB。文档能力节点默认获得 180 秒、额外模型调用和工具预算。文档节点启动前，宿主先组装当前代码产物并执行真实测试、浏览器与 canonical vectors，生成 `verification-manifest/v1`；文档上下文与可读输入均包含该 Manifest，模型不得自行编造验证数字。

## 3. Release 组合方式

单运行发布：

```json
{
  "name": "release-name",
  "source_run_ids": ["<run-id>"]
}
```

跨修订显式组合：

```json
{
  "name": "release-name",
  "sources": [
    {"run_id": "<code-run-id>", "node_ids": ["T1", "T2", "T3", "T4"]},
    {"run_id": "<docs-run-id>", "node_ids": ["T5"]}
  ]
}
```

请求必须携带 UUID `Idempotency-Key`。同一路径出现不同内容时拒绝发布；相同字节来自多个修订时保留全部来源引用。压缩包下载再次核对文件摘要。

## 4. 宿主 Canonical Vectors

执行绑定可选择宿主登记且模型不可修改的验证 Profile，并指定它要验证的模型工件路径：

```json
{
  "canonical_vectors": [
    {"profile_id": "snake-core-v1", "target_path": "game-core.js"}
  ]
}
```

当前 `snake-core-v1` 固化 7 组状态序列，覆盖初始状态、进食增长、反向拦截、逐节拍转向、撞墙、自撞和重置。Profile 内容与摘要由宿主代码版本控制，绑定只保存 Profile ID 和目标路径；组装及冷复验都会执行。可用 Profile 通过 `GET /api/v1/projects/{project_id}/canonical-vectors` 查询。

## 5. 浏览器 Profile

绑定时可传入宿主机冻结的 `verification_profile`：

```json
{
  "profile_id": "static-web-smoke/v1",
  "viewport": {"width": 1280, "height": 720},
  "console_errors": true,
  "external_requests": true,
  "responsive": true,
  "steps": [
    {"action": "click", "selector": "#start"},
    {"action": "key", "key": "ArrowUp", "code": "ArrowUp"},
    {"action": "expect", "expression": "document.querySelector('#score').textContent", "expect": "1"}
  ]
}
```

支持的步骤为 `click`、`pointer`、`input`、`key`、`evaluate`、`expect`、`waitFor`、`viewport` 和 `reload`。`pointer` 通过 CDP 发送真实按下、移动和释放事件，用于滑动/指针边界检查。Profile 属于执行绑定配置，不来自模型产物，模型不能修改宿主断言。

本机默认探测 Edge/Chrome；非默认安装位置可通过 `FLOWSTUDIO_BROWSER_EXECUTABLE` 指定。缺少 Node.js 或兼容浏览器时，结果明确标记为 `NOT_RUN`，不会伪装成通过。

## 6. 验证

新增回归覆盖：

- `backend/tests/test_workflow_optimization.py`：规格门禁、结构化契约、多文件协议、Node 门禁、Headless 浏览器门禁、缓存失效与篡改、Release 幂等与溯源、API 路由。
- `tests/test_workflow_optimization_integration.py`：同一冻结计划连续运行两次，代码节点复用而文档节点重新读取最新验证 Manifest；JavaScript 核心通过宿主 canonical vectors；`NODE_DEADLINE_EXCEEDED` 后原 Run 重试恢复候选并继续提交。

前端生产构建、Python 静态编译及上述新增测试均通过。

## 7. 后续优化落地结果

本次继续完成综合能力优化，不包含版本化工程模板：

- primary 验证缓存把同项目、同代码字节和同运行时下的结果复用于文档预验证及最终主验证；冷复验始终在独立解包目录真实执行。
- `snake-web-v1` 由宿主冻结并在 API 中可发现，不会因模型改写测试而放宽。该 Profile 会拒绝缺失静音持久化和 `hidden` 展示语义的旧实现，因此它也是对原案例历史缺陷的可执行断言。
- 节点缓存版本升到 `node-cache/v2`，保留 `.js`、`.mjs`、`.cjs`、`.css` 等真实产物扩展名；旧 v1 条目因缓存材料版本变化自然失效。
- 自适应预算只作用于真实模型节点。策略没有改变静态授权的上界语义，而是在当前 attempt 中记录实际采用的预算和原因。
- 宿主检查并行限制在单 Run 内；没有把 SQLite 写事务包进子进程或改变全局 Run claim 并发，长检查期间只写短进度事件。

### 7.1 验证结果缓存与来源

`ExecutionService._primary_verification` 在相同项目内读写 `execution_verification_cache`。缓存 material 包含规范化产物路径、大小、摘要、角色、验证 Profile、浏览器与 Canonical metadata，以及 Python/Node/浏览器运行时指纹；Markdown、纯文本和最终渲染文档不会使代码验证失效。命中、未命中分别写 `verification.cache.hit` / `miss`，质量接口返回 entries、hits、misses 和 hit rate。

### 7.2 检查点与节点缓存回收

检查点 JSON 不再保存候选正文或 Base64。对象写入 `node-checkpoints/objects/<sha-prefix>/<sha>`，状态文件超过 256 KiB 或内容损坏会拒绝恢复。节点缓存对象共享内容地址，项目 GC 删除失效索引和无引用对象，但保留其他项目引用的对象；Run 成功后自动回收，也可由 API 或交付页手动触发。

### 7.3 最终文档渲染

Release Manifest 先生成 `manifest_hash`，再渲染文本类产物。渲染记录写入 `rendered_artifacts`，包含：

- `source_sha256`；
- `rendered_sha256`；
- `manifest_hash`；
- `render_rule_version=release-render/v1`；
- `source_kind=WORKFLOW_RENDERED`。

Manifest 完整性摘要排除 `manifest_hash` 和派生记录本身，下载 Release 时重新核对。执行产物中的源文档保持原样，只有不可变 Release 包含最终渲染字节。

### 7.4 节点 Token 预算策略

真实模型绑定默认使用 `token_budget_mode=soft`：

- 节点生成预算仍用于成本目标、自适应和界面解释；
- 本次预留将超过节点 Token 目标时只记录一次 `node.budget.soft_exceeded`，不阻断模型调用；
- 模型回报的实际用量超过本地预留估算时，以服务端返回的计费回执为准，避免低估值造成错误失败；
- Run 级模型调用与 Token 上限仍是硬限制，并在模型开始前和结算后各校验一次；
- `off` 只取消节点累计 Token 目标，不取消 Run 硬上限和其他硬限制；
- `hard` 保留旧行为，节点累计 Token 不足时立即返回 `TOKEN_BUDGET_EXCEEDED`。

上下文窗口、单次请求 `max_tokens`、模型调用次数、工具调用次数和节点时长不属于 soft 策略，仍然立即阻止越界调用。

## 8. 完整贪吃蛇基准

`scripts/benchmark_workflow_optimization.py` 在短临时目录中创建独立项目，使用离线脚本化模型提供方执行 T1–T4 代码和 T5 文档，同一冻结计划连续运行两次，再生成 Release。测试同时运行关闭节点复用和 primary 验证缓存的控制组，启用真实 Node、Canonical runner、Headless Chromium 与冷复验。

2026-12-30 的本机单次观察结果如下，完整表和历史边界说明见 [workflow-optimization-benchmark.md](workflow-optimization-benchmark.md)：

| 指标 | 关闭复用 | 完整优化 |
| --- | ---: | ---: |
| 总墙钟时间 | 55.347 秒 | 32.938 秒 |
| 第二次 Run 复用/重跑节点 | 0 / 5 | 4 / 1 |
| 模型调用 | 10 | 6 |
| 工具调用 | 26 | 18 |
| Node 校验启动 | 12 | 6 |
| Canonical runner 启动 | 6 | 3 |
| 浏览器进程启动 | 6 | 3 |
| primary 验证缓存命中/未命中 | 0 / 4 | 3 / 1 |
| 正式 Release | 未创建对照 | 5 文件、来源完整率 100%、`DELIVERED` |

模型提供方是离线脚本，Token 数只验证账本传播，不是在线费用；墙钟耗时受本机 Node/Chromium 启动影响，不代表真实 DeepSeek 任务时长。基准不注入节点失败，所以检查点恢复为 0，恢复能力由独立专项测试验证。

复现命令：

```powershell
.\.venv\Scripts\python.exe scripts\benchmark_workflow_optimization.py --repeat 1
```

进一步优化路线仍见 `workflow-optimization-next-steps.md`。本文记录的综合能力阶段当时没有包含模板；随后已单独实施模板核心加载、版本冻结与缓存/Release 复用机制，边界和入口见 [workflow-template-core-implementation.md](workflow-template-core-implementation.md)。宿主工程文件合并与模板 UI 仍留待后续。

版本化模板体系的详细设计见 `workflow-template-system-design.md`。
