# WorkFlow 后续优化路线

> 前置文档：`workflow-optimization-implementation.md`、`why-snake-case-took-many-revisions.md`  
> 模板专题：`workflow-template-system-design.md`
> 日期：2026-12-30  
> 状态：建议稿

## 1. 当前基线

全生命周期闭环已经具备：

- 规格可验证性门禁与结构化任务契约；
- 跨 Run 内容寻址节点复用；
- 节点检查点续跑与流式长文档；
- 多文件 `bundle/tar` 工件；
- Python、Node、Headless 浏览器和宿主 canonical vectors 验证；
- `verification-manifest/v1` 与 Release Manifest；
- 正式 `DELIVERED` Release 和项目级质量视图。

后续优化重点不再是补齐主链路，而是降低重复验证成本、扩大宿主验收覆盖、减少存储开销，并用完整贪吃蛇案例取得真实对照数据。

## 2. 综合能力与案例特化边界

后续优化必须先区分“平台综合能力”和“贪吃蛇案例能力”，避免把一次案例的规则写死到平台核心。

| 层级 | 内容 | 归属 |
| --- | --- | --- |
| 平台通用层 | Profile Schema、向量执行器、浏览器门禁、加载/版本/摘要校验、缓存和 Release 机制 | WorkFlow 核心 |
| 能力包层 | `snake-core-v1`、`snake-web-v1` 等由宿主提供、模型不可修改的业务向量 | 独立 Profile Pack |
| 案例基准层 | 贪吃蛇需求、验收脚本、32 版对照数据和性能指标 | `benchmarks/snake/` |

目标结构：

```text
backend/execution/
├── canonical_vectors.py          # 只负责 Schema、加载、执行和摘要
├── profile_pack.py               # 发现、校验和冻结 Profile Pack
└── profiles/
    └── snake/
        ├── snake-core-v1.json
        └── snake-web-v1.json

tests/benchmarks/
└── snake/
    ├── acceptance.py
    ├── metrics.json
    └── comparison-report.md
```

边界规则：

- 平台核心只认识 Profile Schema，不认识“蛇头”“得分”“开始遮罩”等领域概念。
- 贪吃蛇规则以版本化数据包交付，模型无权修改；平台只保存 Pack 名、版本和摘要。
- 删除贪吃蛇 Pack 后，通用规划、执行、缓存、Release 和浏览器门禁仍可正常工作。
- 贪吃蛇端到端测试归入案例基准，不再作为平台通用回归的硬依赖。
- 浏览器 Profile 执行器保持通用；具体选择器、状态和预期值归入案例 Pack。

当前技术债：

- `snake-core-v1` 目前直接位于 `backend/execution/canonical_vectors.py` 的 `BUILTIN_PROFILES` 中。
- 集成测试会读取 `snake-game/` 目录。
- `snake-web-v1` 还没有独立 Pack 边界。

这些特化目前只有显式绑定时才生效，不影响其他项目执行，但代码归属不够清晰，应纳入后续重构。

## 3. 优化优先级

| 优先级 | 优化项 | 当前缺口 | 预期收益 |
| --- | --- | --- | --- |
| P0 | 验证结果缓存 | 文档节点预验证、最终组装和冷复验会重复运行同一批 Node、浏览器和 canonical vector 检查 | 预计端到端时间下降约 20%–35% |
| P0 | Profile Pack 机制 | Profile 仍硬编码在平台模块，缺少独立的发现、加载、冻结和摘要校验边界 | 通用能力与案例规则解耦 |
| P0 | 完整案例基准重放 | 新版耗时和版本数目前是测试驱动的预测，尚无完整 32 版基线对照 | 获得可复现的时间、Run、Token、复用率数据 |
| P1 | 迁移 `snake-core-v1` | 贪吃蛇核心向量目前位于平台核心模块 | 平台核心去除案例领域概念 |
| P1 | `snake-web-v1` 案例包 | DOM、CSS、HUD、持久化、音效和响应式断言仍依赖临时绑定 Profile | 作为基准案例减少 UI 回归 |
| P1 | 检查点内容寻址 | 检查点 JSON 以 Base64 重复保存候选内容，节点工作区也保留原文件 | 降低磁盘占用和重试恢复 I/O |
| P1 | 节点缓存回收 | 内容寻址对象只增不删，缺少配额与垃圾回收 | 控制长期运行磁盘增长 |
| P1 | 重试预算回收 | 原 Run 重试仍保留失败 attempt 的模型调用预留，可能压缩重试额度 | 提高预算失败后的恢复成功率 |
| P1 | 版本化工程模板 | 当前模板继承主要记录版本与复用关系，HTML/CSS、Node 测试和文档结构仍由模型生成 | 降低样板代码随机回归 |
| P1 | 文档最终渲染绑定 | 文档节点读取预验证 Manifest，最终冷复验和 Release Manifest 哈希在文档生成后才确定 | 发布文档与最终 Release 完全一致 |
| P2 | 自适应预算与模型路由 | 节点预算按产物数和输入数静态计算，不区分任务难度和历史失败率 | 降低简单任务 Token 成本 |
| P2 | 浏览器与检查并行池 | 单服务实例主要串行认领 Run，浏览器和 Node 检查占用运行线程 | 提高多项目吞吐 |
| P2 | 优化配置与来源 UI | canonical vectors、检查点恢复和预验证复用主要通过 API/事件可见 | 提升操作者可解释性 |

## 4. P0 方案

### 4.1 验证结果缓存

当前文档节点启动前会运行一次宿主验证；最终组装再次运行；冷复验再解包运行一次。例如包含测试和浏览器门禁的项目会重复启动多轮 Node 和 Edge。

建议缓存键：

```text
verification_cache_key = hash(
  ordered_artifact_hashes
  + verification_profile
  + browser_profile_hash
  + canonical_vector_profile_hashes
  + node_version
  + browser_version
)
```

规则：

- 只有全部参与检查的产物 SHA、Profile 和运行时版本一致时才命中。
- 缓存逐用例保存状态、退出码、耗时和有界输出尾部。
- 预验证、最终宿主检查可复用同一份 primary 结果。
- 冷复验仍需在独立解包目录运行，但不再重复下载或重新绑定资源。
- 任一文件摘要、Profile 或运行时版本变化立即失效。

退出条件：

- 相同输入只启动一次 Node 测试。
- primary 检查和冷复验分别保留独立记录。
- 缓存损坏或版本变化时自动回退到真实执行。
- 质量接口能展示验证缓存命中率。

### 4.2 Canonical Vector Profile Pack 机制

把当前内置字典改造成通用 Pack：

```json
{
  "schema_version": "canonical-vector-pack/v1",
  "pack_id": "snake-core",
  "profile_id": "snake-core-v1",
  "revision": 1,
  "language": "javascript",
  "cases": []
}
```

宿主加载 Pack 后：

1. 验证 Schema、唯一 ID、规模和目标语言；
2. 计算规范化 SHA-256；
3. 注册到只读 Profile 表；
4. 执行绑定只保存 `profile_id`、版本、摘要和目标路径；
5. 组装、冷复验和 Release Manifest 都引用同一 Pack 摘要。

退出条件：

- `canonical_vectors.py` 不再包含贪吃蛇函数名、棋盘尺寸或预期状态。
- Pack 缺失、摘要变化或重复 Profile 时 fail closed。
- 任意项目可以注册自己的声明式向量 Pack。
- 移除所有业务 Pack 后平台测试仍通过。

### 4.3 完整案例基准重放

使用与上一版相同的贪吃蛇需求，不临时增加功能，记录：

| 指标 | 记录内容 |
| --- | --- |
| 时间 | 项目创建、规格签收、计划冻结、首次 Run、最终 Release |
| 版本 | 规格版本、规划 Run、手工草案、冻结计划、WorkFlow、执行 Run |
| 质量 | 首次通过率、失败码、自动修复次数、冷复验结果 |
| 复用 | 缓存命中节点数、检查点恢复次数、验证结果复用次数 |
| 资源 | Node/浏览器启动次数、Token、模型调用、墙钟耗时 |
| 交付 | Release 文件数、来源完整率、最终 `DELIVERED` 状态 |

退出条件：

- 形成一份可重复执行的基准脚本或测试流程。
- 生成新旧对照报告，不再只给估算值。
- 至少验证一次 T5 文档变更时 T1–T4 直接复用。

## 5. P1 方案

### 5.1 检查点内容寻址

将检查点从“内嵌 Base64 内容”改为：

```json
{
  "candidates": {
    "app": {
      "revision": 2,
      "sha256": "...",
      "size_bytes": 9120,
      "path": "candidate-....v2.py"
    }
  },
  "buffered_streams": {
    "report": {
      "sha256": "...",
      "size_bytes": 18420
    }
  }
}
```

候选和分块正文放入 Run 内容寻址对象目录，检查点只保存引用和摘要。恢复时重新核对摘要。

### 5.2 缓存与对象回收

- 为项目中未引用的对象建立引用扫描。
- 只回收未被成功节点缓存、活动 Run、检查点或 Release 引用的对象。
- 增加项目级缓存大小上限和 LRU 淘汰。
- Release 目录永久保留；执行缓存允许按策略回收。

### 5.3 重试预算恢复

- 将失败 attempt 的“已结算消耗”和“未使用预留”分开。
- 重试前释放确定未发生的预留，不能退还未确认的模型调用。
- 对未知用量继续保守计费。
- 质量接口增加预算浪费与恢复后剩余额度。

### 5.4 版本化模板库

优先沉淀：

- `static-web/single-file-v1`：HTML、CSS、可访问性基础和响应式框架；
- `node-test/game-core-v1`：Node 测试结构；
- `docs/acceptance-report-v1`：验收报告章节和 Manifest 引用格式。

模板只固定结构和宿主断言，业务规则由任务契约与 canonical vectors 提供。

目录、Schema、接入点、安全约束和分阶段实施方案见 `workflow-template-system-design.md`。

### 5.5 最终文档渲染

增加 Release 渲染阶段：

1. 文档源任务生成带固定占位符的 Markdown；
2. 最终验证和 Release Manifest 生成后解析占位符；
3. 生成发布版 `ACCEPTANCE_REPORT.md`；
4. 同时记录源文档 SHA、渲染文档 SHA、Manifest SHA 和渲染规则版本。

源工件保持不可变，发布渲染物单独标记为 `WORKFLOW_RENDERED`。

### 5.6 贪吃蛇案例 Profile Pack

将 `snake-core-v1` 和后续 `snake-web-v1` 放入独立案例 Pack，不进入平台核心逻辑。

`snake-web-v1` 覆盖：

- 开始遮罩的 `hidden` 与 `getComputedStyle().display`；
- 开始、暂停、恢复和重开；
- 键盘方向键与反向拦截；
- pointer 滑动阈值 `(24,16)` 和 `(24,17)`；
- 进食后的 score、length、速度与 HUD 同步；
- 自然撞墙后的 game-over 与最终得分；
- 最高分、静音状态和 `aria-pressed` 刷新恢复；
- 320px 视口无横向溢出；
- console errors 与外部请求均为 0；
- 通过 Web Audio 桩验证音效触发及静音阻断。

该 Pack 用于验证案例，不进入 WorkFlow 通用规则。

## 6. P2 方案

### 6.1 自适应预算

按以下信号计算预算：

- 任务能力与产物类型；
- 输出数量和上游输入大小；
- 最近成功记录；
- 失败码历史分布；
- 是否包含长文档、多文件或浏览器交互。

### 6.2 并行执行池

把宿主检查和模型节点分开：

- 模型节点仍受 Run 级总预算和来源一致性约束；
- Node、Python 子进程和浏览器可有独立并发额度；
- SQLite 写入保持短事务，长检查不持有写锁；
- 浏览器使用独立 Profile 目录与进程回收。

### 6.3 优化配置与来源 UI

执行页增加：

- 可选 canonical vector Profile 与目标路径；
- 检查点恢复来源；
- 验证缓存命中及失效原因；
- primary、cold 和 Release 验证分栏；
- 每个任务的复用、重跑和预算原因。

## 7. 推荐实施顺序

### Phase A：测量与验证复用

1. 实现验证结果缓存；
2. 完整重放贪吃蛇案例；
3. 建立新旧耗时和版本数对照报告。

### Phase B：Profile Pack 解耦

1. 实现通用 Profile Pack 加载与摘要冻结；
2. 把 `snake-core-v1` 迁入案例 Pack；
3. 把案例端到端测试迁入 `tests/benchmarks/snake/`；
4. 再以独立 Pack 增加 `snake-web-v1`。

### Phase C：存储与预算

1. 检查点改为内容寻址；
2. 增加缓存回收和配额；
3. 实现重试预算回收。

### Phase D：模板与观测

1. 引入版本化工程模板；
2. 增加最终文档渲染；
3. 完善配置、来源和缓存 UI。

## 8. 量化目标

| 指标 | 当前目标基线 | 后续目标 |
| --- | ---: | ---: |
| 完整贪吃蛇端到端时间 | 25–45 分钟预测 | ≤ 25 分钟实测 |
| 计划冻结 | 1–2 版 | 1 版或仅文档增量版 |
| 执行 Run | 1–2 次 | 1 次；失败仅节点续跑 |
| 重复 Node 测试启动 | 预验证、最终、冷复验各一次 | primary 只执行一次 |
| 浏览器核心验收 | 依赖临时 Profile | 宿主 `snake-web-v1` 自动执行 |
| 案例规则位置 | `snake-core-v1` 位于平台核心 | 独立版本化 Profile Pack |
| 删除案例 Pack 后平台可用性 | 未验证 | 平台测试完整通过 |
| 检查点磁盘放大 | Base64 + 工作区文件 | 内容寻址引用，接近 1 倍 |
| 缓存无界增长 | 目前只增不删 | 配额 + LRU + 安全回收 |
| 最终文档与 Manifest | 文档读取预验证 Manifest | 文档绑定最终 Release Manifest |

## 9. 风险与控制

- **验证缓存陈旧**：缓存键覆盖所有产物摘要、Profile 和运行时版本；命中后仍校验对象摘要。
- **浏览器向量过拟合**：Profile 按契约版本维护，选择器缺失时失败；不默认放宽断言。
- **案例污染平台**：案例规则只允许通过 Pack 注册，平台核心测试不得引用贪吃蛇领域名称。
- **过度复用**：文档、浏览器副作用和带未知外部动作的节点默认不缓存。
- **回收误删**：回收前检查节点缓存、活动 Run、检查点和 Release 引用。
- **预算恢复过度乐观**：只释放可证明未发送或未结算的预留。
- **模板抑制模型能力**：模板只固定结构和被测语义，不把业务逻辑写死在模板中。

## 10. 结论

主链路功能已基本完整。下一步最有价值的工作不是继续增加功能数量，而是：

1. 实现通用的 Canonical Vector Profile Pack 机制；
2. 用验证结果缓存消除重复的 Node 和浏览器启动；
3. 用完整案例重放替代估算，量化 11 小时 / 32 版能实际压缩到多少；
4. 把 `snake-core-v1` 和 `snake-web-v1` 作为独立案例 Pack 验证平台能力。

完成这些后，再处理检查点存储、缓存回收、预算恢复和模板库，收益会更清晰，也更容易用数据决定优先级。
