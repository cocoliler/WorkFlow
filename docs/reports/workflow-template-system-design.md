# WorkFlow 版本化模板体系设计

> 前置文档：`workflow-optimization-next-steps.md`、`workflow-optimization-implementation.md`  
> 日期：2026-12-30  
> 状态：设计稿

## 1. 目标

模板体系的目标是把跨项目稳定、重复且容易随机回归的部分沉淀为宿主控制的版本化资产，让模型只处理当前项目特有的业务规则。

模板需要同时满足：

- 通用：不能把贪吃蛇选择器、端口或业务常量写进平台核心；
- 隔离：案例模板作为独立 Pack 存在，可启用、升级或移除；
- 可验证：模板内容和摘要进入任务契约、缓存、验证和 Release；
- 安全：模型不能修改宿主模板、测试断言或浏览器 Profile；
- 可兼容：未选择模板时保持当前 WorkFlow 行为不变。

## 2. 概念边界

### 2.1 Template Pack

Template Pack 是一组同版本、同来源的模板资产：

- WorkFlow 骨架；
- 文档布局；
- 宿主工程文件；
- 模型可编辑基线；
- 验证 Profile；
- canonical vector Profile 引用。

一个 Pack 使用固定 ID 和不可变版本：

```text
static-web/single-page@1.0.0
node-test/base@1.0.0
docs/acceptance-report@1.0.0
verification/static-web-baseline@1.0.0
```

### 2.2 文件角色

模板文件必须明确区分三类：

| 角色 | 模型权限 | 用途 |
| --- | --- | --- |
| `host_file` | 不可修改 | 基础 CSS、宿主测试启动器、固定安全配置 |
| `baseline_file` | 可读取，生成后的目标文件由模型输出 | 已有页面骨架、旧版本源码、可编辑工程基线 |
| `model_artifact` | 必须通过任务契约声明 | 业务逻辑、页面主体、项目文档 |

宿主文件在组装阶段写入最终目录，模型产物不得覆盖同名宿主文件。路径冲突必须失败。

### 2.3 模板槽位

槽位只能承载显式声明的数据：

```json
{
  "variables": {
    "product_name": {"type": "text", "required": true, "max_length": 120},
    "entry_path": {"type": "path", "required": true},
    "test_command": {"type": "enum", "values": ["node --test", "python -m unittest"]}
  }
}
```

支持的类型：

- `text`；
- `identifier`；
- `number`；
- `boolean`；
- `enum`；
- `path`；
- `json`。

渲染器只做受控占位符替换，不执行模板表达式、Python、JavaScript 或任意脚本。代码语义通过宿主文件和任务契约表达，不通过可执行模板语言生成。

## 3. 与 Profile Pack 的关系

模板和 canonical vector Profile 使用相同的隔离原则，但职责不同：

| 对象 | 职责 | 示例 |
| --- | --- | --- |
| Template Pack | 稳定结构、文件和验证入口 | `static-web/single-page@1.0.0` |
| Verification Profile | 通用的浏览器或命令门禁 | `verification/static-web-baseline@1.0.0` |
| Canonical Vector Pack | 某类业务行为的固定测试向量 | `snake-core-v1`、`snake-web-v1` |
| Benchmark Pack | 完整案例、输入和对照指标 | `benchmarks/snake` |

目标结构：

```text
backend/execution/
├── templates/
│   ├── contracts.py
│   ├── registry.py
│   ├── renderer.py
│   └── packs/
│       ├── static-web/single-page-v1/
│       ├── node-test/base-v1/
│       ├── verification/static-web-baseline-v1/
│       └── docs/acceptance-report-v1/
├── profiles/
│   ├── profile_pack.py
│   └── packs/
│       └── snake/
│           ├── snake-core-v1.json
│           └── snake-web-v1.json
└── canonical_vectors.py

benchmarks/
└── snake/
    ├── input/
    ├── acceptance/
    ├── metrics.json
    └── comparison-report.md
```

平台核心只认识 Pack Schema、版本、摘要和执行接口，不认识贪吃蛇、待办或器材台账的领域概念。

## 4. Template Pack Schema

建议合同：

```json
{
  "schema_version": "template-pack/v1",
  "template_id": "static-web/single-page",
  "version": "1.0.0",
  "kind": ["workflow", "scaffold", "verification"],
  "description": "单页静态 Web 工程骨架",
  "compatibility": {
    "languages": ["html", "css", "javascript"],
    "capabilities": ["engineering.implementation"],
    "artifact_formats": ["bundle/json", "artifact/stream"]
  },
  "variables": {
    "product_name": {"type": "text", "required": true, "max_length": 120},
    "entry_path": {"type": "path", "required": true}
  },
  "workflow": {
    "stages": ["implementation", "verification", "delivery"],
    "roles": ["implementation", "verification"],
    "verification_profile_refs": ["verification/static-web-baseline@1.0.0"]
  },
  "files": [
    {
      "path": "styles/base.css",
      "role": "host_file",
      "source": "assets/base.css",
      "sha256": "..."
    },
    {
      "path": "src/app.js",
      "role": "model_artifact",
      "required": true
    }
  ],
  "documents": [
    {
      "path": "ACCEPTANCE_REPORT.md",
      "template": "assets/acceptance-report.md",
      "role": "rendered_document"
    }
  ]
}
```

约束：

- `template_id`、`version`、`kind` 必填。
- 同一 ID 的版本不可覆盖。
- 所有资产路径必须是 Pack 目录内的相对路径。
- Pack 总大小、文件数量、变量数量和槽位长度有固定上限。
- 清单摘要覆盖 `template.json` 和全部资产；任一处字节变化都会改变摘要。

## 5. 注册、发现与安全

### 5.1 Registry

`backend/execution/templates/registry.py` 负责：

1. 只扫描服务端登记的模板根目录；
2. 拒绝符号链接、重解析点、绝对路径、盘符、`..` 和控制字符；
3. 验证 Schema、兼容性、文件摘要和版本唯一性；
4. 注册只读模板元数据；
5. 冻结 Pack 清单摘要；
6. 重复 ID、版本冲突或资产摘要不符时 fail closed。

模板不必写入数据库。文件系统 Pack 是不可变真源；执行绑定在 JSON 中冻结：

```json
{
  "template_refs": [
    {
      "template_id": "static-web/single-page",
      "version": "1.0.0",
      "manifest_hash": "sha256:..."
    }
  ]
}
```

### 5.2 API

新增：

```text
GET /api/v1/projects/{project_id}/template-packs
GET /api/v1/projects/{project_id}/template-packs/{template_id}/{version}
```

执行绑定请求增加：

```json
{
  "template_packs": [
    {
      "template_id": "static-web/single-page",
      "version": "1.0.0"
    }
  ]
}
```

服务端重新解析版本并冻结摘要，不能信任客户端提交的 `manifest_hash`。

## 6. 接入现有执行链路

### 6.1 执行绑定

`ExecutionService.bind`：

1. 加载绑定请求中的 Template Pack；
2. 根据冻结任务能力、语言、工件格式和验证配置检查兼容性；
3. 渲染模板变量；
4. 将 Pack 摘要素加入 `configuration`；
5. 将模板引用写入 `configuration_hash`；
6. 将宿主文件清单和槽位投影写入 IR。

### 6.2 编译器

`backend/execution/compiler.py` 在任务 IR 中增加：

```json
{
  "template": {
    "template_id": "static-web/single-page",
    "version": "1.0.0",
    "manifest_hash": "sha256:...",
    "host_files": [
      {"path": "styles/base.css", "sha256": "..."}
    ],
    "baseline_files": [],
    "model_artifacts": ["src/app.js"]
  }
}
```

WorkFlow 模板只能提供阶段、角色、预算和验证门禁默认值，不能删除冻结任务，也不能改变冻结依赖。

### 6.3 节点执行

- `host_file` 不经模型生成。
- `baseline_file` 以只读输入形式加入当前工作区，并写入输入绑定。
- `model_artifact` 仍使用现有候选、CAS、bundle 或流式协议。
- Prompt 注入当前任务契约、实现约束和可读基线文件，不注入无关模板历史。

### 6.4 组装

`backend/execution/assembly.py`：

1. 先展开宿主文件并验证清单摘要；
2. 再放入模型产物；
3. 检查 `host_file` 与模型产物路径冲突；
4. 对 `baseline_file` 的最终目标检查模型是否已提交输出；
5. 在组装条目中记录：

```json
{
  "asset_origin": "HOST_TEMPLATE",
  "template_ref": "static-web/single-page@1.0.0"
}
```

模型产物记录 `asset_origin=MODEL_ARTIFACT`。

### 6.5 缓存与验证

模板清单摘要加入：

- 节点缓存键；
- 验证结果缓存键；
- 任务契约摘要；
- Release Manifest。

模板版本、宿主文件或 Profile 任一变化，相关缓存立即失效。

### 6.6 Release

Release Manifest 增加：

```json
{
  "template_refs": [
    {
      "template_id": "static-web/single-page",
      "version": "1.0.0",
      "manifest_hash": "sha256:..."
    }
  ],
  "artifacts": [
    {
      "path": "styles/base.css",
      "asset_origin": "HOST_TEMPLATE",
      "template_ref": "static-web/single-page@1.0.0"
    }
  ]
}
```

质量视图增加模板版本、宿主文件和模型产物数量。

## 7. 首批模板

### 7.1 文档模板

`docs/acceptance-report-v1`：

```markdown
# 验收报告

- Release Manifest：{{manifest_hash}}
- 自动化用例：{{test_passed}} / {{test_total}}
- 冷复验：{{cold_passed}} / {{cold_total}}
- 浏览器错误：{{console_errors}}
- 外部请求：{{external_requests}}

## 需求覆盖
{{requirement_coverage}}

## 来源
{{source_runs}}
```

验证数字必须由宿主 Manifest 渲染，模型不得手写。

### 7.2 验证模板

`verification/static-web-baseline-v1`：

- 本地首页可加载；
- console errors = 0；
- external requests = 0；
- 320px 无横向溢出；
- `[hidden]` 的计算样式真正隐藏；
- 按钮有可见文本或 `aria-label`；
- focus-visible 与 reduced-motion 基线。

该模板不包含任何贪吃蛇选择器或得分逻辑。

### 7.3 工程骨架模板

`static-web/single-page-v1`：

- 宿主文件：基础样式、响应式规则、测试入口；
- 模型产物：`app.js` 等项目特有文件；
- 不在模板中固定业务算法。

### 7.4 Node 测试模板

`node-test/base-v1`：

- 固定 Node 版本要求、测试命令、输出上限和超时；
- 测试文件与实现文件分离；
- canonical vector 执行先于模型自写测试，或作为独立宿主门禁并行执行。

## 8. 贪吃蛇案例的定位

贪吃蛇不进入通用模板核心，而作为独立 Benchmark Pack：

```text
benchmarks/packs/snake/
├── snake-core-v1.json
├── snake-web-v1.json
├── browser-profile-v1.json
└── benchmark.json
```

用途：

- 验证模板和 Profile Pack 机制；
- 重放原 11 小时 / 32 版案例；
- 对比耗时、Run 数、修订数、缓存命中率和交付状态；
- 验证通用 `static-web/single-page-v1` 与 `verification/static-web-baseline-v1` 是否成立。

应当逐步把当前 `BUILTIN_PROFILES` 中的 `snake-core-v1` 迁出平台核心。

## 9. 实施阶段

### 阶段 1：模板基础设施

文件：

- `backend/execution/templates/contracts.py`
- `backend/execution/templates/registry.py`
- `backend/execution/templates/renderer.py`
- `backend/execution/api.py`
- `backend/execution/service.py`

验收：

- 模板列表/详情 API；
- 绑定可选择模板；
- 版本、摘要、路径和大小校验；
- 模板摘要进入绑定和缓存键；
- 未选择模板时现有行为不变。

### 阶段 2：文档与验证模板

文件：

- `backend/execution/templates/packs/docs/acceptance-report-v1/`
- `backend/execution/templates/packs/verification/static-web-baseline-v1/`
- `backend/execution/release_manifest.py`

验收：

- 最终验收报告由宿主 Manifest 渲染；
- 通用静态 Web 浏览器基线可复用；
- 模板摘要写入 Release Manifest。

### 阶段 3：宿主工程文件与合并

文件：

- `backend/execution/templates/packs/static-web/single-page-v1/`
- `backend/execution/assembly.py`
- `backend/execution/compiler.py`

验收：

- `host_file` 自动进入组装目录；
- 模型产物不能覆盖宿主文件；
- `baseline_file` 只作为可读输入；
- 组装清单标记 `asset_origin` 与模板来源。

### 阶段 4：Profile Pack 与贪吃蛇基准

文件：

- `backend/execution/profile_pack.py`
- `backend/execution/profiles/packs/snake/`
- `benchmarks/snake/`

验收：

- `snake-core-v1` 从平台核心迁出；
- `snake-web-v1` 作为独立案例 Pack；
- 删除案例 Pack 后通用平台测试仍通过；
- 完整案例重放输出新旧对照报告。

## 10. 测试计划

必须覆盖：

1. 模板 Schema 与未知字段拒绝；
2. 重复 ID、重复版本和摘要不匹配；
3. 路径穿越、绝对路径、符号链接和控制字符；
4. 不兼容能力、语言或工件格式；
5. 槽位渲染确定性和长度限制；
6. 宿主文件与模型产物路径冲突；
7. 模板版本变化使节点缓存和验证缓存失效；
8. 模型无法修改宿主文件和验证断言；
9. 未选择模板时与现有行为一致；
10. 删除贪吃蛇案例 Pack 后平台测试仍通过；
11. Release Manifest 正确记录模板来源；
12. 模板实现后重放贪吃蛇案例并生成对照数据。

## 11. 最小可交付版本

第一版只做七件事：

1. 新增 `template-pack/v1`；
2. 扫描受信任模板目录并计算摘要；
3. 提供模板列表/详情 API；
4. 执行绑定冻结模板引用；
5. 实现 `docs/acceptance-report-v1`；
6. 实现 `verification/static-web-baseline-v1`；
7. 模板摘要进入缓存和 Release。

完成后再做宿主 CSS/JS 文件和 Profile Pack，避免第一步就引入过多代码生成约束。

## 12. 风险与控制

| 风险 | 控制 |
| --- | --- |
| 模板与业务过度耦合 | 平台模板不出现具体项目选择器、业务函数名和预期得分 |
| 模型绕过模板断言 | 断言、宿主文件和 Profile 均不可由模型修改 |
| 旧缓存继续使用 | 模板清单摘要进入所有缓存键 |
| 模板升级破坏旧绑定 | 版本不可变；旧版本保留，新版本需要重新绑定 |
| 模板代码注入 | 只做白名单槽位替换，不执行模板表达式 |
| 文件冲突 | 组装阶段 fail closed，不允许模型覆盖宿主文件 |
| 模板膨胀成新单体 | Pack 按小版本、小能力拆分，保持组合式 |

## 13. 结论

老师所说的“做一些模板”，正确的落地方式不是把贪吃蛇源码复制成平台模板，而是：

1. 建立宿主控制、版本化、可校验的 Template Pack；
2. 先做文档和验证模板；
3. 再做通用静态 Web 骨架和宿主文件合并；
4. 把贪吃蛇放入独立 Benchmark/Profile Pack；
5. 用完整案例重放证明模板确实减少版本、Token 和回归。

这样沉淀的是 WorkFlow 的综合工程能力，不会变成只针对贪吃蛇游戏的特化实现。
