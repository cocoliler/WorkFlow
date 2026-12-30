# WorkFlow 全生命周期优化实施记录

> 依据：`workflow-execution-loop-optimization-proposal.md` 与 `workflow-full-lifecycle-issues-and-optimizations.md`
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
