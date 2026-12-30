# WorkFlow 全生命周期执行闭环优化方案

> 基于“霓虹贪吃蛇 · WorkFlow 全流程案例”从项目创建到最终交付的完整复盘  
> 日期：2026-12-29  
> 状态：建议稿 / 待评审  
> 最终合格工件：`workflow-deliverables/neon-snake-pure-workflow`

## 1. 摘要

“霓虹贪吃蛇”案例最终交付了可运行、可测试、可验收的网页游戏：

- 最终 8 个文件全部来自 WorkFlow 工件，没有手工修改成品源码、测试或文档。
- 最终代码使用已验证的 v31 T1–T4 工件，最终文档使用 v32 T5 工件。
- 3 个 JavaScript 文件通过语法检查，Node 测试 24/24 通过。
- Edge 159 Headless CDP 的 16 项浏览器检查全部通过，控制台错误 0、外部请求 0。
- `acceptance-report.json` 为 `verified`，FR-01 至 FR-10 全部 `passed`。

但如果从项目最开始复盘到最终发布，结论不是“只是后半段迭代多”，而是：

> **WorkFlow 的生成质量与证据账本已经可用，但从需求、规划、工作流派生、执行修复、真实验收到最终交付，尚未形成低成本的自动闭环。**

完整案例跨度约 11 小时，共发生：

| 项目对象 | 数量/结果 |
| --- | --- |
| 项目创建到最终归档 | 2026-12-29 12:38:26 — 23:50:37 |
| 讨论会话 | 7 次 |
| 规格修订 | 2 个版本 |
| 规划 Run | 9 次，含失败与重试 |
| 手工规划草案 | 26 个，每个均经历候选打开、任务修改、验证 |
| 冻结计划修订 | 32 个 |
| WorkFlow 草案/版本 | 32 套 |
| 执行 Run | 37 次：26 SUCCEEDED，11 FAILED |
| Run 失败分布 | Token 预算 4、模型调用预算 3、节点超时 2、候选无进展 2 |
| delivery 状态 | 37/37 均为 `NOT_DELIVERED` |
| 真实成功 Run 的自动验证 | `compile: PASS`；`unittest: NOT_RUN`；`entry: NOT_RUN` |
| 最终人工/操作层汇总 | v31 代码工件 + v32 文档工件，再执行外部 Node/CDP 验收与打包 |

最需要正视的两点是：

1. **“内容纯 WorkFlow”成立，但“端到端由 WorkFlow 自动交付”不成立。** 成品字节均来自 WorkFlow，但 26 次修复性规划编辑、外部测试、浏览器验收、跨 Run 组合和最终打包仍由操作层完成。
2. **大量迭代不是模型能力问题，而是平台缺少可执行验收、跨修订复用、结构化契约、工件协议和发布溯源。**

## 2. 全生命周期事实复盘

### 2.1 需求讨论与规格阶段

项目创建于 12:38:26。随后发生 7 次讨论会话，直到 13:22:37 才完成第 2 个规格修订：

- 12:49:22：规格 v1 由第 1 次讨论签收，包含 10 条需求、42 条验收条款。
- 12:54—13:18：继续出现 6 次讨论会话。
- 13:22:37：规格 v2 签收，仍为 10 条需求、42 条验收条款，但补充了队列、滑动阈值、节拍语义和约束。

这一步暴露的问题：

- 规格在首次签收后仍需继续澄清，说明规格签收缺少“可规划性/可验证性”门禁。
- 42 条验收条款高度集中在自然语言中，后续规划器和模型需要自行转换成测试夹具；单位、状态比较基准和边界值很容易理解不一致。
- 讨论会话跨度较大，但没有自动生成“相对 v1 的精简契约差异”，后续规划上下文仍主要依赖完整规格。

### 2.2 规划阶段

13:31—14:02 共发生 9 次规划 Run。早期出现三类典型失败：

- 模型引用了规格中不存在的 `R1/R2/R3`，而真实规格 ID 是 `FR-01` 等，触发 `UNKNOWN_REQUIREMENT`。
- 某轮规划产生 T4 自依赖和多个重复假设 ID。
- 模型预算、上下文窗口、重试状态与活动事件不一致，`planning.finished` 中仍可见失败记录。

更关键的是后续修复方式：

- 冻结计划从 v1 推进到 v32。
- v7—v32 共 26 个候选/冻结修订，均为操作层先创建草案、修改完整 `proposal`、再冻结，而不是规划器根据真实验证结果自动修复。
- 同一 5 任务结构从 v5 保持到 v31，变化几乎全部是把失败报告追加到任务 `description`。
- T1 描述一度接近 4000 字字段上限；最后只能删除旧历史说明，压缩后再追加新修正。

这说明规划阶段当前承担了三种职责：初始拆分、执行契约、历史修复日志。三者混在自由文本里，导致上下文膨胀和契约漂移。

### 2.3 工作流派生与绑定阶段

32 个计划修订对应 32 套 WorkFlow 草案及版本，平均每个计划修订都重新创建和冻结一套结构高度相近的工作流。

问题包括：

- 只有文档或测试夹具变化时，工作流仍整体重建并全链执行。
- 5 个任务的依赖、角色、交付物和验证方式基本不变，却没有可继承的 WorkFlow 模板版本。
- 每次修订都重新绑定执行器和计算新包哈希，没有“同一逻辑版本下仅替换一个任务契约”的轻量修订路径。
- 32 个冻结计划/工作流让观测界面和人工审计难以区分“真正改变了什么”。

### 2.4 执行阶段

37 次执行 Run 中，26 次状态为 `SUCCEEDED`，11 次 `FAILED`。

#### 失败分布

| 错误码 | 次数 | 典型场景 |
| --- | ---: | --- |
| `TOKEN_BUDGET_EXCEEDED` | 4 | JSON 工件超限重试、文档输出过长、T1 描述与输出超预算 |
| `MODEL_CALL_BUDGET_EXCEEDED` | 3 | 多轮工具调用后剩余预算不足以完成下一轮 |
| `NODE_DEADLINE_EXCEEDED` | 2 | 早期 T4 超时、v31 T5 文档任务超时 |
| `CANDIDATE_NO_PROGRESS` | 2 | 模型重复写入相同候选，节点直接失败 |

#### 成功不等于可交付

- v1 与 v3 的某次成功 Run 没有真实模型 Agent，产物是约 1.5–2KB 的 fixture/占位工件；状态显示 `SUCCEEDED`，但不代表真实软件已生成。
- 真实构建从 v2/v3 开始后，多个 Run 虽然执行状态为 `SUCCEEDED`，其产物仍在外部 Node 测试或浏览器检查中失败。
- 后半段纯 WorkFlow 迭代中，v21—v30 共 10 个 `SUCCEEDED` 代码 Run 仍先后暴露：默认导出测试错误、`dt=Infinity` 误解、70ms 封顶夹具错误、`random()` 调用次数错误、调度单位把毫秒写成秒、可选 DOM 空指针、CSS 覆盖 `[hidden]`、HUD 不刷新、新纪录回调遗漏等。

#### 重复回归

由于每个计划修订都全链重跑：

- 只修文档仍重写 T1–T4。
- 只修一个测试断言仍重新生成核心、输入、UI 和控制器。
- 已修好的能力会再次随机丢失，例如 `pickFood` 从正确实现退化为 `e.includes`，或初版成功的遮罩逻辑在新样式下失效。

### 2.5 验证与交付阶段

这是整个案例最需要补强的“最后一公里”。

#### WorkFlow 内交付验证

对全部 37 个 Run 查询 delivery 后得到：

- 37/37：`NOT_DELIVERED`。
- 26 个执行成功 Run 的 `compile` 检查通过。
- 其中 25 个 `unittest` 为 `NOT_RUN`，1 个 fixture Run 为 `FAIL`。
- 所有 Run 的 `entry` 均为 `NOT_RUN`。

原因是主要交付物是一个 JSON 字符串包，并未在工作区内组装成可执行目录。WorkFlow 的交付验证器看不到 `src/core.js`、`index.html`、`tests/game-core.test.mjs`，因此无法执行真实测试和入口检查。

#### WorkFlow 外验收

最终质量由外部操作补齐：

1. 下载每个工件的 JSON bundle。
2. 机械解包成目录。
3. 执行 `node --check` 与 `node --test`。
4. 启动静态服务器，用 Edge Headless CDP 执行 16 项交互与响应式检查。
5. 把失败反馈手工写回下一轮计划描述。
6. 最终将 v31 代码工件和 v32 文档工件按 SHA 组合成发布目录。
7. 生成 ZIP，并将早期手工修过的 `neon-snake` 目录重命名为备份。

#### 来源治理

早期曾存在工作区手工修复的 `workflow-deliverables/neon-snake`，后续用户追问“这些是 WorkFlow 做的还是人工做的”后，才重新确立“100% 纯 WorkFlow 内容产出”的约束。

最终所有文件字节确实来自 WorkFlow，但平台没有原生机制阻止手工修改目录被误当作自动产物，也没有原生 Release Manifest 表达“v31 代码 + v32 文档”的正式组合关系。

## 3. 全生命周期问题归纳

### 3.1 规格阶段：缺少可规划性与可验证性门禁

- 10 条需求、42 条验收条款仍不足以直接形成稳定的模型测试夹具。
- 签名只代表文本确认，不代表不存在单位、比较基准或状态转换歧义。
- 没有把自然语言验收条款映射成机器可执行的 canonical vectors。

### 3.2 规划阶段：自由文本补丁替代结构化修复

- 26/32 个计划修订由操作层手工修改草案，规划器没有形成自动 repair loop。
- 任务 `description` 同时承担规格、接口、测试夹具和故障历史。
- 4000 字上限本可作为上下文控制手段，却迫使文档删除历史而非结构化拆分契约。

### 3.3 工作流阶段：缺少模板继承和增量修订

- 32 套几乎相同的 WorkFlow 重复创建。
- 无内容寻址节点缓存，无可复用工件，无“仅重跑变更任务”的能力。
- 现有 R2 运行内 checkpoint 无法解决跨计划修订的复用问题。

### 3.4 执行阶段：工件协议与错误恢复不匹配模型行为

- 多文件代码被转义进单个 JSON，空间利用率低且无法直接执行。
- 16KB 工件上限、8192 输出上限、节点总 Token 预算和 90 秒时限共同造成“可恢复错误反复试到主预算耗尽”。
- `CANDIDATE_NO_PROGRESS` 等可由一次提示恢复的状态错误被按节点失败处理。
- 单节点失败或超时后不能从该节点继续，只能新建计划并全链重跑。

### 3.5 验证阶段：状态成功与真实合格分离

- 静态 check 只能确认 JSON 形状和导出名，无法确认逻辑、DOM、CSS、输入、音效和响应式。
- WorkFlow 内 `unittest`/`entry` 未执行，真实验收全在平台外。
- fixture 成功和真实模型成功在状态层面不够醒目，容易误判为完成。
- 模型生成公开测试，但没有宿主侧不可变测试向量，测试夹具错误会导致多轮错误修复。

### 3.6 交付阶段：没有发布级来源与验收闭环

- 37 个 Run 全部未进入 `DELIVERED`。
- 文档中的最终结果只能靠外部验收后再修订生成。
- 最终包由两个 Run 的工件跨版本组合，但平台没有正式 release 对象。
- 手工备份目录和大量版本目录并存，缺少“当前推荐发布物”的统一入口。

### 3.7 观测阶段：有事件账本，缺少质量视图

- 能看到 Run 状态、节点和 Token，但看不到“哪个成功 Run 真正通过产品验收”。
- 无法直观看到本次修订复用了哪些节点、哪些回归由重跑引入。
- 计划修订、草案编辑、工作流版本、执行 Run、外部验收之间缺少可查询的发布关联链。

## 4. 优化目标与原则

### 4.1 目标

1. **可规划**：规格签收前即可判断是否存在未定义术语、单位歧义和不可测试验收。
2. **可验证**：每个节点和最终发布都由宿主侧可执行门禁验证。
3. **增量**：只重跑契约、依赖或验证 Profile 发生变化的节点。
4. **可恢复**：尺寸、重复写入、格式、单节点超时等错误按类型恢复或续跑。
5. **可追溯**：最终发布中每个文件绑定契约、Run、节点、证据摘要和验证结果。
6. **可区分**：fixture、真实模型、验证通过、验证失败、已交付在状态和 UI 中明确区分。

### 4.2 边界

- 保留现有冻结计划、SQLite 账本、尝试隔离、审批、取消和证据核验。
- 不以缓存为由复用过期证据、失败尝试或来源失效工件。
- 不允许实现节点修改宿主验收断言来制造通过。
- 浏览器验证必须确定性执行，不依赖固定 sleep 或人工试听。

## 5. 目标架构

```mermaid
flowchart LR
    S[规格与可验证性门禁] --> P[冻结计划与结构化契约]
    P --> C[任务上下文编译器]
    C --> K{跨修订内容寻址缓存}
    K -->|命中且证据有效| A[工件仓库]
    K -->|未命中| N[节点执行器]
    N --> W[隔离工作区 / 多文件工件]
    W --> G[可执行验证门禁]
    G -->|通过并登记证明| A
    G -->|结构化失败| R[自动修复协调器]
    R -->|局部修订/重试| N
    A --> D[下游依赖解析]
    D --> C
    A --> M[Release Manifest]
    M --> Pkg[目录 / ZIP / README / 验收报告]
    N <--> J[(现有 Journal 与事件)]
    M --> O[发布来源与质量观测]
```

新增能力应围绕现有 Journal/Evidence/Checkpoint 扩展，而不是另建第二套执行账本。

## 6. 分阶段修改方案

### 6.1 规格与规划阶段

#### A. 规格可验证性门禁

在规格签收前增加自动检查：

- 所有时间、距离、分数、长度必须带明确单位。
- 同一概念必须有唯一术语，例如“帧回调”和“移动节拍”不得混用。
- 每条验收标准必须能映射到以下至少一种验证类型：
  - 纯函数样例；
  - 状态序列；
  - DOM 状态；
  - 浏览器交互；
  - 网络/日志；
  - 可访问性/响应式。
- 对同一需求中的反例必须给出边界值，如 `dt=159/160`、滑动 `(24,16)/(24,17)`。

#### B. 结构化任务契约

保留 `description` 供人阅读，新增 `contract`：

```json
{
  "task_id": "T1",
  "contract_version": "1.0",
  "artifacts": {"formats": ["bundle/tar"], "max_total_bytes": 65536},
  "api": {
    "exports": ["createGame", "queueDirection", "stepGame"],
    "constants": {"GRID_SIZE": 20, "BASE_INTERVAL_MS": 160, "MIN_INTERVAL_MS": 70}
  },
  "invariants": [
    "dt 与 intervalMs 单位均为毫秒",
    "非 running 时 queueDirection 返回 ignored 且不修改 queue",
    "非增长时允许进入本步移走的尾格"
  ],
  "fixtures": [
    {
      "name": "wall_with_queued_turn",
      "snake": [[19, 0], [18, 0], [17, 0]],
      "direction": "right",
      "queue": ["up"],
      "expect": {"status": "over", "gameOver": true}
    }
  ],
  "forbidden": ["Number.isFinite(random) 检查函数本身", "对 game 调用 includes"],
  "verification": {
    "profile": "node-test-v1",
    "command": "node --test tests/game-core.test.mjs",
    "min_tests": 20
  }
}
```

任务上下文只注入当前有效契约、相关规格引用和直接依赖摘要。历次失败说明进入 `repair_history`，不进入主 Prompt。

#### C. 自动规划修复器

当规划验证失败时，按结构化错误自动重试：

- `UNKNOWN_REQUIREMENT`：注入合法 ID 集合，要求只替换引用 ID。
- `SELF_DEPENDENCY`：删除非法边或指出可用上游任务。
- `DUPLICATE_ID`：按任务前缀重命名并同步引用。
- 上下文超限：自动裁剪无关历史与长描述，优先保留契约和未覆盖需求。

每次修复保留 `planning_repair_attempt` 事件，不再由操作层创建 26 个手工草案。

### 6.2 工作流派生阶段

#### A. WorkFlow 模板继承

将任务图、角色、依赖和验证 Profile 提取为 `workflow_template_version`：

```json
{
  "template_id": "software-development/static-web-v1",
  "plan_revision_id": "...",
  "overrides": {
    "T5": {"contract_hash": "..."}
  }
}
```

计划只修订契约差异时，WorkFlow 派生对象记录 `parent_workflow_id` 和 `changed_tasks`，不再复制一套视觉上完全相同的新 WorkFlow。

#### B. 冻结计划轻量化

计划修订至少区分：

- `spec_changed`
- `contract_changed`
- `verification_changed`
- `template_changed`
- `documentation_only`

仅改变文档时，将影响范围限制在 T5。

### 6.3 执行阶段

#### A. 跨修订内容寻址复用

在现有运行内 checkpoint 之上增加：

```text
cache_key = hash(
  task_contract
  + spec_refs_digest
  + dependency_artifact_hashes
  + executor_profile
  + template_version
  + verification_profile_version
)
```

规则：

- 命中且验证证明有效：写入 `task.reused`，不再调用模型。
- 契约、依赖、模板或验证 Profile 任一变化：缓存失效。
- 过期来源、失败尝试、未确认副作用：禁止复用。
- 每次复用显式显示来源 Run 与工件摘要。

#### B. 多文件与流式工件

新增兼容工件协议：

| 协议 | 适用场景 |
| --- | --- |
| `bundle/json` | 兼容现有 JSON 输出 |
| `bundle/tar` | 多文件源码与测试 |
| `workspace/patch` | 增量修改现有工作区 |
| `artifact/stream` | 大文档或单文件分块写入 |

工具接口：

- `begin_artifact(deliverable_id, format)`。
- `write_file(path, content)`，每次返回剩余配额。
- `commit_artifact()`，生成摘要清单并触发验证。
- 路径必须经过白名单、`..` 禁止、敏感信息检测和单文件/总大小校验。

#### C. 错误分类与恢复

| 错误 | 现状 | 修改方案 |
| --- | --- | --- |
| `CANDIDATE_SIZE_INVALID` | 返回后重试，仍消耗主预算 | 独立修复预算，返回当前大小、上限与压缩建议 |
| `CANDIDATE_NO_PROGRESS` | 节点失败 | 返回“直接 submit 或修改内容”提示，允许一次恢复 |
| `NODE_DEADLINE_EXCEEDED` | 整节点失败 | 按 checkpoint 续跑或拆分任务 |
| `TOKEN_BUDGET_EXCEEDED` | 调用后耗尽 | 调用前最低预算准入，预留收尾与修复 Token |
| `VALIDATION_FAILED` | 可能只返回 `/body/2` | 返回字段路径、约束、实际值和修复示例 |

#### D. 节点预算与超时

- 文档任务与大代码任务允许独立预算，而不是固定 90 秒。
- T5 可拆成 `README`、`acceptance-report` 两个交付节点，或使用流式写入。
- 模型工具调用前显示剩余 Token、剩余工件配额和最少所需收尾预算。
- 尺寸/无进展/格式错误使用单独计数器，不重复占用同一重试上限。

### 6.4 验证与修复阶段

#### A. 节点内可执行验证

新增 `VerificationProfile`：

```json
{
  "profile_id": "static-web-v1",
  "steps": [
    {"kind": "command", "cmd": "node --check src/core.js", "timeout_s": 10},
    {"kind": "node-test", "cmd": "node --test tests/game-core.test.mjs", "timeout_s": 30},
    {"kind": "http-browser", "root": ".", "suite": "snake-smoke-v1", "timeout_s": 60}
  ],
  "on_failure": {
    "return_to_node": true,
    "max_repair_attempts": 2,
    "preserve_evidence": true
  }
}
```

执行顺序：

1. 路径、大小、摘要和结构检查。
2. 在隔离目录物化真实文件。
3. 运行宿主侧 Node/命令检查。
4. 启动静态服务器执行浏览器检查。
5. 失败则以结构化证据回灌当前节点。
6. 通过后登记 `VERIFIED`，下游才可消费。

#### B. 浏览器门禁覆盖范围

以贪吃蛇案例沉淀为通用套件：

- DOM 计算样式：overlay `display`、hidden 属性与类同步。
- 核心交互：开始、移动、暂停、恢复、重开、自然撞墙。
- 输入：键盘、触控按钮、pointer 滑动。
- 状态：进食后的 score/length/speed/interval 与 HUD。
- 持久化：最高分、静音、aria-pressed、刷新恢复。
- 响应式：320px 无横向溢出。
- 质量：console errors = 0、external requests = 0。
- 可访问性：语义按钮、focus-visible、reduced-motion。
- 音效：用 Web Audio 桩验证触发与静音阻断。

#### C. 宿主测试与公开测试分离

- 源码测试文件是交付物，允许模型生成。
- 发布门禁使用宿主侧 `canonical-vectors`，模型无权修改。
- 对队列、时间、滑动阈值等核心规则使用固定状态序列。
- 测试夹具错误时只修测试，不得通过放宽核心语义“迁就测试”。

### 6.5 交付与发布阶段

#### A. Release Manifest

```json
{
  "release_id": "neon-snake-20261229",
  "artifacts": [
    {
      "path": "src/core.js",
      "sha256": "203bdebb...",
      "source_run_id": "8799c54a...",
      "source_node_id": "T1",
      "task_contract_hash": "8f1c...",
      "verification_refs": ["syntax", "node-test", "browser-smoke"]
    }
  ],
  "tests": {"command": "node --test tests/game-core.test.mjs", "passed": 24, "failed": 0},
  "browser": {"suite": "snake-smoke-v1", "passed": 16, "console_errors": 0},
  "manifest_hash": "..."
}
```

#### B. 正式交付状态

将当前“Run 完成但 delivery 仍 `NOT_DELIVERED`”拆成明确阶段：

1. `EXECUTION_SUCCEEDED`
2. `ARTIFACTS_MATERIALIZED`
3. `VERIFICATION_PASSED`
4. `DELIVERED`

任何一步未完成，都不得显示为可发布。

#### C. 文档绑定与跨修订组合

- 文档任务不复制手写数字，而是读取 Release Manifest 或验证证据摘要。
- README 与 acceptance-report 绑定 `manifest_hash`。
- 显式提供 `compose_release`：选择通过验证的代码清单和文档清单，生成新 release。
- 任一文件 SHA 变化会使旧文档验证失效。
- 最终发布自动生成目录、ZIP、校验和与来源报告。

#### D. 纯自动产物隔离

- 工作区区分 `generated_release/` 与 `manual_scratch/`。
- 手工修改过的目录自动打 `MANUAL_MODIFIED` 标记，不能进入纯 WorkFlow 发布区。
- 最终展示只指向当前激活的不可变 Release，不暴露大量中间 v1—v32 目录作为候选交付。

### 6.6 观测与运营阶段

新增“发布质量”视图：

- 每个 Release 的计划修订数、执行 Run 数、复用节点数。
- 首次提交验证通过率、自动修复次数、错误码分布。
- 每节点 Token、耗时、缓存命中率和预算浪费。
- fixture / 真实模型 / 已验证 / 已交付四个独立标签。
- 每个文件的来源链：Spec → Contract → Plan → Workflow → Run → Attempt → Artifact → Verification → Release。
- 修订对比：哪些任务复用、哪些重跑、哪些回归由重跑引入。

## 7. 分阶段路线图

| 阶段 | 优先级 | 范围 | 交付内容 | 退出条件 |
| --- | --- | --- | --- | --- |
| Phase 0 止血 | P0 | 执行/文档 | 结构化错误、预算准入、字段路径、修复预算、文档拆分 | 尺寸/无进展/超时不再轻易耗尽整链 |
| Phase 1 可验证 | P0 | 规格/规划/执行 | 规格门禁、结构化契约、多文件工件、Node/命令验证 | 节点未通过真实测试不得进入下游 |
| Phase 2 增量 | P1 | 规划/WorkFlow/执行 | 工作流模板继承、跨修订缓存、局部重跑 | 仅改 T5 时复用 T1–T4 |
| Phase 3 发布 | P1 | 验证/交付 | 浏览器 Profile、Release Manifest、delivery 四阶段、一键打包 | 发布包 100% 自动可追溯 |
| Phase 4 运营 | P2 | 观测/生态 | 质量看板、模板库、canonical vectors、案例基准 | 贪吃蛇案例少量修订稳定复现 |

## 8. 量化验收指标

以本次完整贪吃蛇案例为基线：

| 指标 | 本次基线 | 目标 |
| --- | --- | --- |
| 冻结计划修订 | 32 | 标准案例 ≤ 3 |
| 规划 Run | 9，且仍失败 | 自动修复后 ≤ 2 |
| 手工规划草案 | 26 | 0 |
| WorkFlow 草案/版本 | 32 套 | 1 套模板 + 局部修订 |
| 执行 Run | 37 | ≤ 5 |
| 执行失败 | 11 | 可恢复错误自动恢复率 ≥ 90% |
| 文档-only 修订 | 重跑 5 节点 | 仅重跑 T5 |
| 执行成功但外部验收失败 | 多次出现 | WorkFlow 内门禁提前发现 ≥ 95% |
| 真实成功 Run 的 `unittest` | 25 个 `NOT_RUN` | 100% 自动执行 |
| 真实成功 Run 的 `entry` | 26 个 `NOT_RUN` | 100% 自动执行 |
| `DELIVERED` 状态 | 0/37 | 最终发布 1/1 |
| 文件来源可追溯率 | 人工按 SHA 汇总 | 100% Release Manifest |
| 浏览器问题发现位置 | WorkFlow 外 | WorkFlow 内 browser gate |
| 安全边界 | 冻结、账本、证据有效 | 100% 保留 |

## 9. 风险与控制

- **规格门禁误报**：只对明确歧义和高风险可测试性做阻断，其余给 warning。
- **缓存陈旧**：缓存键包含契约、规格、依赖、模板和验证版本；任一变化自动失效。
- **浏览器门禁不稳定**：使用条件等待、状态断言、trace 与受控重试，禁止固定 sleep。
- **模型规避宿主验收**：宿主断言与模型公开测试隔离，模型无权修改宿主套件。
- **多文件工件安全**：沿用路径白名单、凭据检测、大小限制和摘要校验。
- **兼容性**：保留 `bundle/json` 和现有执行 API；新协议按能力启用。
- **重复建设**：复用 R2 checkpoint/Journal/Evidence，不创建平行状态机。
- **fixture 混淆**：状态、视觉和导出文件必须明确标记 fixture，不得进入发布区。

## 10. 用本案例验证改造是否成功

方案落地后，用同一贪吃蛇需求重放，必须满足：

1. 规格 v1 若存在单位或语义歧义，在签收前被标出，不再产生后续 6 次补救讨论。
2. 规划器能自动修复需求 ID、自依赖和重复 ID，不再产生 26 个手工草案。
3. 修改 T5 时，T1–T4 因内容寻址命中而直接复用。
4. T1 的真实 `node --test` 在节点内执行，错误夹具不会进入下一任务。
5. T4 的调度单位、DOM 空指针、overlay 计算样式和 HUD 同步由浏览器门禁直接拦住。
6. 文档任务读取验证 Manifest，自动写入 24/24、16 项浏览器检查和零错误结果。
7. 最终 Release 状态为 `DELIVERED`，8 个文件均有 SHA、来源 Run、节点和验证证明。
8. 不再需要外部手工组合代码/文档、复制中间目录或维护手工修复备份。

## 11. 结论

本次项目并非单纯“模型迭代次数偏多”。从规格到交付的每个阶段都存在可定位的平台缺口：

- 规格缺少可验证性门禁；
- 规划缺少结构化契约与自动修复；
- 工作流缺少模板继承与跨修订复用；
- 执行缺少合适工件协议、预算恢复和续跑；
- 验证缺少节点内真实测试与浏览器门禁；
- 交付缺少最终物化、Release Manifest 和纯自动来源隔离；
- 观测缺少“成功”与“真实验收/已交付”的质量视图。

应优先实施 Phase 0–2：先让每个节点能被真实执行验证，再让只变更的任务局部重跑，最后用 Release Manifest 把代码、文档、验收结果和最终压缩包绑定为一次正式交付。
