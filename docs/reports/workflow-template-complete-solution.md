# WorkFlow 版本化模板完整实施方案

> 设计来源：`workflow-template-system-design.md`  
> 当前基线：`workflow-template-core-implementation.md`  
> 状态：已实施
> 范围：从现有模板核心继续完成宿主文件、基线输入、验证模板、最终文档、前端、Profile Pack 和案例基准

## 0. 实施结果

六个阶段已经落地：

1. `template-pack/v2` 支持 binding/release 变量，绑定冻结投影并以 CAS 保存模板资产；
2. `static-web/single-page@2.0.0` 注入宿主 CSS，并提供只读 JS 基线；
3. `docs/acceptance-report@2.0.0` 由 Release Manifest 渲染，SHA256SUMS 使用最终字节；
4. `verification/browser-baseline@1.0.0` 执行通用浏览器基线，`verification/node-test@1.0.0` 通过结构化命令白名单执行固定 Node 测试；
5. 执行页可选模板和填写变量，运行页显示冻结版本，交付页显示模板引用、制品来源、主验证/冷复验和渲染来源；
6. `snake-core-v1`、`snake-web-v1` 已迁入独立 Profile Pack，平台执行核心不再包含案例选择器、棋盘尺寸或业务函数名。

最终离线贪吃蛇基准（脚本化模型，不是在线模型耗时）结果：

| 指标 | 关闭复用 | 完整模板/Profile 链路 |
| --- | ---: | ---: |
| 总墙钟 | 32.217 秒 | 17.833 秒 |
| 模型调用 | 10 | 6 |
| 第二次 Run 复用/重跑节点 | 0 / 5 | 4 / 1 |
| Node 校验启动 | 12 | 6 |
| 浏览器进程启动 | 6 | 3 |
| Release | 对照未创建 | 6 个来源完整文件，含模型渲染与宿主文档渲染，`DELIVERED` |

完整数据见 `workflow-optimization-benchmark.md`。

## 1. 结论与推荐路径

当前已经完成模板加载、安全校验、版本冻结和基础复用，不应推翻重写。后续工作应围绕一条原则继续：**模板只冻结宿主确定的结构、文件和断言，模型只生成冻结任务允许的业务产物。**

推荐按六个阶段实施：

1. 把当前“模板引用”升级为可执行绑定，冻结变量、资产字节和任务投影；
2. 把 `host_file`、`baseline_file`、`model_artifact` 接入节点输入和组装；
3. 让文档模板成为 Release 的正式渲染来源；
4. 引入通用 Profile Pack，使验证模板真正改变宿主门禁；
5. 补齐执行页、运行来源、交付页和质量视图；
6. 最后迁移贪吃蛇 Profile 到独立 Pack，并重放案例。

阶段 1–3 先完成业务产物闭环，阶段 4 再执行不可信模板中的验证声明，阶段 6 才处理案例迁移。这样任何阶段失败都不会污染其他层。

## 2. 当前基线与必须补齐的缺口

已经落地且应继续复用：

- `template-pack/v1` 严格合同；
- 可信根扫描、路径/链接/大小/摘要校验；
- `manifest_hash` 首次登记锁和绑定前复核；
- 模板列表、详情 API；
- `template_packs` 进入绑定、IR、任务契约、节点缓存、验证缓存和 Release；
- 文档占位符渲染器。

仍需补齐：

| 缺口 | 当前状态 | 完整目标 |
| --- | --- | --- |
| 绑定参数 | 只能选择 ID/version | 绑定变量值并确定性渲染 |
| 资产生命周期 | 绑定时只存摘要 | 冻结后可脱离源 Pack 目录重放 |
| 任务投影 | 所有任务共享全局模板引用 | 按能力、语言、格式和目标路径精确投影 |
| 宿主文件 | 只有 Schema 声明 | 宿主写入组装包，模型不可覆盖 |
| 基线文件 | 只有 Schema 声明 | 作为只读输入交给匹配任务的模型 |
| 文档模板 | 只登记资产，不决定 Release 报告 | 由宿主 Manifest 渲染最终文档 |
| 验证模板 | 只记录兼容性和版本 | 绑定真实、可执行的宿主 Profile |
| UI | 仅 API 可用 | 选择、变量填写、来源和制品角色可见 |
| Profile 边界 | `snake-*` 仍在平台核心 | 迁入独立 Profile Pack |

## 3. 总体架构

```mermaid
flowchart LR
    P[冻结计划] --> B[执行绑定]
    R[Template Registry] --> B
    B --> F[冻结模板绑定]
    F --> C[模板资产 CAS]
    F --> T[任务投影]
    T --> M[基线只读输入]
    T --> N[模型产物]
    T --> H[宿主文件]
    M --> N
    N --> A[确定性组装]
    H --> A
    F --> V[Profile Pack 门禁]
    T --> V
    A --> V
    A --> L[Release]
    V --> L
    D[文档模板] --> L
```

三个 Pack 层保持职责分离：

| 层 | 负责 | 不负责 |
| --- | --- | --- |
| Template Pack | 输出结构、宿主文件、基线、变量、默认 Profile 引用 | 业务算法、项目特征断言 |
| Profile Pack | 可执行浏览器、命令或 canonical 验证 | 任务拆分、产物路径选择 |
| Case/Benchmark Pack | 贪吃蛇等具体案例输入与指标 | 平台通用逻辑 |

## 4. 合同升级

### 4.1 保持已有 v1

`template-pack/v1` 已登记版本的摘要和绑定不能重写。完整实现继续读取 v1；已有 Pack 可以只使用当前元数据能力，不强制迁移。

新增语义统一进入 `template-pack/v2`，避免改变 v1 字段含义。Registry 同时支持 v1/v2，但同一 ID/version 仍只能出现一次。

v1 在当前核心阶段代表“声明与溯源”，不得在原版本上补执行行为。因此：

- `docs/acceptance-report@1.0.0` 保留为文档版式声明；
- `verification/static-web-baseline@1.0.0` 保留为验证模板声明；
- 真正接入 Release 渲染的文档模板发布为 `docs/acceptance-report@2.0.0`；
- 真正执行浏览器断言的验证模板发布为 `verification/static-web-baseline@2.0.0`。

新目录可以使用 `...-v2`，旧目录和摘要保持不变。是否弃用旧版本只影响新建绑定，不删除已有版本。

v2 主要增加四项明确语义：

- 变量来源：`binding` 或 `release`；
- 文件所有权：`host_file`、`baseline_file`、`model_artifact` 的匹配和可读规则；
- 宿主文档的渲染时机与目标保留路径；
- Profile Pack 引用和验证组合规则。

### 4.2 绑定合同

保留当前字段名，只给选择项增加变量对象：

```json
{
  "template_packs": [
    {
      "template_id": "static-web/single-page",
      "version": "1.0.0",
      "variables": {
        "product_name": "器材台账",
        "entry_path": "index.html"
      }
    }
  ]
}
```

客户端仍不能提交 `manifest_hash`。服务端重新加载 Pack、验证能力和槽位、渲染变量并生成：

```json
{
  "configuration": {
    "template_binding_version": 2,
    "template_refs": [
      {
        "template_id": "static-web/single-page",
        "version": "1.0.0",
        "manifest_hash": "sha256:..."
      }
    ],
    "template_bindings": [
      {
        "template_id": "static-web/single-page",
        "version": "1.0.0",
        "manifest_hash": "sha256:...",
        "values_digest": "sha256:...",
        "projection_digest": "sha256:..."
      }
    ]
  }
}
```

`source=binding` 的规范化变量原值保存在绑定配置中，同时计算 `values_digest`，这样 Pack 源目录删除后仍能确定性重放；`source=release` 的变量只保存渲染结果，不提前接受客户端值。任何变量值都要经过密钥检查、长度限制和 JSON 安全序列化。

v2 用 `source` 明确变量由谁填写：

```json
{
  "schema_version": "template-pack/v2",
  "template_id": "docs/acceptance-report",
  "version": "2.0.0",
  "kind": ["documentation"],
  "variables": {
    "product_name": {
      "type": "text",
      "source": "binding",
      "required": true
    },
    "manifest_hash": {
      "type": "text",
      "source": "release",
      "required": true
    },
    "tests_passed": {
      "type": "number",
      "source": "release",
      "required": true
    }
  },
  "documents": [
    {
      "path": "ACCEPTANCE_REPORT.md",
      "template": "assets/acceptance-report.md",
      "role": "rendered_document"
    }
  ]
}
```

客户端只能填写 `source=binding`；`source=release` 的键若出现在请求中直接拒绝。宿主在 Release 阶段填充并再次校验类型。

### 4.3 IR 命名清理

当前工程继承信息已经占用 `ir.template`，模板 Pack 不应继续插入该对象。

完整实现采用：

```json
{
  "template_bindings": [
    {
      "template_id": "static-web/single-page",
      "version": "1.0.0",
      "manifest_hash": "sha256:...",
      "projection_digest": "sha256:..."
    }
  ]
}
```

过渡期同时返回当前 `ir.template.packs` 别名，但新缓存、组装和 Release 只读 `template_bindings`。不要再向旧 `ir.template.template_version` 混入 Pack 字段。

## 5. 冻结资产与生命周期

Registry 是“新绑定选择哪个版本”的真源，但运行中的绑定不能依赖 Pack 目录永久存在。绑定成功后应把所选 Pack 的资产同步到执行根下的内容寻址仓库：

```text
<db>.execution/template-objects/<sha-prefix>/<sha256>
```

规则：

1. 资产写入临时文件、校验 SHA、`fsync` 后原子替换；
2. 绑定配置只引用摘要，不引用宿主绝对路径；
3. Run 启动时从 CAS 读取并再次校验摘要；
4. Pack 升级、下线或增加新版本不会改变旧绑定；
5. 无引用的模板对象由项目/全局回收任务清理；
6. Release 永不依赖 Registry 当前状态。

数据库继续只保存版本摘要锁和绑定事实，不复制清单正文。

## 6. 模板投影规则

模板选择不能无条件作用于全部节点。编译后先生成确定性投影，再写任务契约和缓存键。

### 6.1 投影类型

| 声明 | 适用范围 | 结果 |
| --- | --- | --- |
| `host_file` | 整个 Run 的组装阶段 | 宿主直接写入，不交给模型 |
| `baseline_file` | 目标路径与某个冻结产物完全匹配的节点 | 只读输入，模型必须提交该目标的新产物 |
| `model_artifact` | 必须匹配一个冻结任务产物 | 校验路径存在，不新增任务或端口 |
| `documents.rendered_document` | Release 渲染阶段 | 由宿主 Manifest 生成，不由模型覆盖 |
| `workflow.verification_profile_refs` | Run 级验证 | 合并为宿主验证配置 |
| 阶段、角色、预算默认值 | 仅填补空值 | 不改变冻结依赖、不删除任务 |

### 6.2 失败条件

以下情况在绑定阶段拒绝，不允许运行后才发现：

- 模板选择的 kind/能力/语言/格式与冻结计划完全不相交；
- 同一 Pack 中多个模板都试图拥有同一路径；
- `model_artifact` 没有匹配的冻结产物；
- `baseline_file` 没有匹配的可编辑目标；
- `host_file` 与模型产物、基线目标或宿主文档路径冲突；
- 两个 Pack 声明了相同输出路径；
- 模板试图增加、删除或改绑冻结任务；
- Release 保留文件与宿主文档模板冲突；
- 显式 Profile 与模板默认 Profile 同名但摘要不同。

比较路径使用正斜线规范化和大小写不敏感的去重键，但输出保留原始规范路径。

### 6.3 Pack 组合限制

- 一个绑定最多选择一个 `scaffold` Pack；
- 最多选择一个 `documentation` Pack；
- 可选择多个 `verification` Pack，Profile ID 必须唯一；
- `workflow` Pack 只能补充默认值，不能覆盖显式工作流；
- 最终组合摘要进入 `projection_digest`。

## 7. 宿主文件与基线输入

### 7.1 宿主文件

`host_file` 不进入模型可写工作区。组装时由宿主直接读取 CAS 并写入临时组装目录。

组装条目新增：

```json
{
  "target_path": "styles/base.css",
  "sha256": "...",
  "size_bytes": 3210,
  "role": "CODE",
  "asset_origin": "HOST_TEMPLATE",
  "template_ref": "static-web/single-page@1.0.0"
}
```

模型无法看到候选写入接口，也无法通过文件名覆盖该路径。

### 7.2 基线文件

`baseline_file` 只作为匹配节点的只读输入：

- 使用 Artifact 输入协议写入当前 attempt；
- 输入 ID、路径、SHA 和模板来源写入 `input_bindings`；
- Prompt 只声明目标文件、当前基线和允许修改范围；
- 模型必须提交同一冻结目标路径的新产物；
- 基线内容进入节点缓存键和检查点身份。

基线文件本身不进入最终产物，防止“没有修改”被误认为完成。

### 7.3 组装算法

1. 校验模板绑定和 CAS 对象摘要；
2. 在 `assembled.tmp-*` 建立新目录；
3. 写入全部宿主文件，记录占用路径；
4. 展开模型产物和 `bundle/tar`，逐项检查路径冲突；
5. 检查所有必需模型目标和基线目标均有模型输出；
6. 执行 Node/Python/Canonical/浏览器验证；
7. 全部成功后原子替换 `assembled`，否则删除临时目录。

当前代码的“先删除旧目录再写入”应改为临时目录后替换，避免验证失败留下半成品。

## 8. 验证模板与 Profile Pack

Template Pack 只声明需要哪个验证 Profile，不内嵌可执行脚本：

```json
{
  "workflow": {
    "verification_profile_refs": [
      "verification/browser-baseline@1.0.0"
    ]
  }
}
```

Profile Pack 提供宿主冻结的浏览器步骤、命令白名单、超时和资源限制。`snake-core-v1`、`snake-web-v1` 已迁入 `profiles/packs/cases/`，平台执行模块不再包含案例选择器或棋盘规则。

建议的通用 Profile Pack：

```json
{
  "schema_version": "verification-profile-pack/v1",
  "profile_id": "verification/browser-baseline",
  "version": "1.0.0",
  "runner": "browser",
  "browser": {
    "console_errors": true,
    "external_requests": true,
    "responsive_width": 320,
    "steps": []
  },
  "resources": {
    "timeout_ms": 30000,
    "memory_bytes": 805306368
  }
}
```

`steps` 仍受现有浏览器动作白名单限制。命令类 runner 同样使用结构化 executable/argument 声明，不接受自由 shell 字符串。

组合规则：

1. 用户显式选择的 Profile 始终保留；
2. 模板默认 Profile 按 ID 合并，不能静默删除显式门禁；
3. 相同 ID、不同摘要立即 `TEMPLATE_PROFILE_CONFLICT`；
4. Profile 引用和摘要进入 `configuration_hash` 与验证缓存；
5. 主验证和冷复验使用同一冻结 Profile 集合；
6. 模板不能指定任意 shell 字符串，只引用已登记 runner。

Profile 定义与 Template Pack 使用同一套不可变原则：绑定冻结 Profile ID、version 和摘要，宿主把实际定义快照到 Profile CAS。旧绑定读取快照，不因平台升级或案例 Pack 被移除而失效。

首个通用 Profile Pack 提供：

- 本地页面成功加载；
- console errors 为 0；
- external requests 为 0；
- 320px 不横向溢出；
- `[hidden]` 计算样式隐藏；
- 按钮存在可见文本或 `aria-label`；
- reduced-motion 和 focus-visible 基线；
- 通用 DOM 断言，不含贪吃蛇选择器、分数或棋盘尺寸。

## 9. 文档模板与 Release 渲染

v2 明确区分：

- `binding` 变量：绑定前填写，进入冻结上下文；
- `release` 变量：只由宿主 Release 生成，模型和客户端不能覆盖；
- 模型源文档中的 `{{manifest_hash}}`、`{{tests.passed}}`：继续由现有 `release-render/v1` 处理。

Release 生成顺序：

1. 收集冻结产物、宿主文件和验证证据；
2. 生成不包含渲染结果的 Release Manifest 与 `manifest_hash`；
3. 用宿主上下文渲染模型源文档；
4. 如选择文档模板，用同一上下文生成 `ACCEPTANCE_REPORT.md`；
5. 写入 `rendered_artifacts` 和 `rendered_documents`；
6. 校验最终文件大小和 SHA，再生成 ZIP、`SHA256SUMS`；
7. Manifest 完整性摘要仍排除派生渲染记录，避免循环哈希。

未选择文档模板时继续使用当前内建 `ACCEPTANCE_REPORT.md`，保证兼容。

## 10. 缓存与失效矩阵

节点缓存键至少包含：

- 模板清单摘要；
- 解析后的绑定变量摘要；
- 当前任务的模板投影；
- 基线文件摘要；
- 任务契约、输入产物、Profile、运行时和工具签名。

primary 验证缓存键至少包含：

- 模板清单摘要；
- 模板 Profile 组合；
- 宿主文件摘要；
- 代码/配置模型产物摘要；
- 浏览器运行时。

| 变化 | 节点缓存 | primary 验证缓存 | 冷复验 |
| --- | --- | --- | --- |
| 某任务业务代码变化 | 该任务及下游未命中 | 未命中 | 始终执行 |
| 仅最终文档变化 | 代码节点命中 | 代码验证可命中 | 始终执行 |
| 绑定变量变化 | 受影响投影未命中 | 未命中 | 始终执行 |
| 文档模板版本变化 | 代码节点保持命中 | 代码验证保持命中 | 始终执行 |
| 验证模板/Profile 变化 | 相关节点按投影处理 | 未命中 | 始终执行 |
| 宿主文件变化必须发布新版本并重绑 | 全部相关节点未命中 | 未命中 | 始终执行 |

模板版本不可原地变化；实际失效通过新版本引用和新绑定产生。

## 11. Release 与质量来源

制品必须带明确来源：

| `asset_origin` | 含义 |
| --- | --- |
| `MODEL_ARTIFACT` | 模型通过任务合同产生并验证 |
| `HOST_TEMPLATE` | Template Pack 宿主文件 |
| `WORKFLOW_RENDERED` | 模型源文档最终渲染 |
| `HOST_GENERATED` | 宿主生成 Manifest、校验和、说明和文档模板结果 |

Release Manifest 顶层继续保存 `template_refs`；每个制品保存对应引用。来源完整率按来源类型分别验证，宿主文件不能因为缺少模型节点 ID 被拒绝，模型文件也不能缺少原证据 ID。

质量接口增加：

- 模板绑定数；
- 模板版本/摘要分布；
- 宿主文件、基线、模型产物和宿主文档数量；
- 模板投影失败与完整性失败次数；
- 模板启用与关闭时的复用率对照。

## 12. 前端方案

### 12.1 新建运行

- 获取 `/template-packs`；
- 仅展示与当前冻结计划兼容的 Pack；
- 显示 kind、版本、摘要、文件角色和 Profile 引用；
- 根据 `variables` Schema 生成受限表单；
- 客户端校验只用于即时反馈，最终以服务端为准；
- bind 请求只发送 ID/version/变量，不发送摘要。

不提供模板代码编辑、上传覆盖版本或任意表达式输入。

### 12.2 运行详情

显示冻结模板版本、摘要、变量摘要、投影摘要，以及节点看到的基线输入；明确标记“宿主文件不可由模型修改”。

### 12.3 交付页

- 顶层模板引用；
- 每个文件来源徽标；
- 宿主文件与模型文件分组；
- 渲染文档的源 SHA、最终 SHA 和 Manifest；
- 模板缺失、摘要变化和投影冲突的明确错误。

## 13. 数据与兼容迁移

新增或扩展：

- `template-pack/v2` 合同；
- 绑定配置 `template_bindings`；
- IR 顶层 `template_bindings`；
- `execution_template_versions` 继续作为版本摘要锁；
- CAS 对象目录保存绑定资产；
- Release 制品增加 `asset_origin`、`template_ref`；
- 质量响应增加模板聚合。

兼容策略：

- 不选择模板时完全沿用旧行为和旧缓存键；
- 现有 v1 Pack 继续可列、可绑定；
- 当前核心创建的绑定保留 `template_refs`，启动时补建资产快照或要求重新绑定，不能静默更换摘要；
- 配置缺少 `template_binding_version` 时按当前 `v1` 解释，只保留元数据冻结和来源语义，不自动注入 Host/Baseline 或文档渲染；要使用这些新行为必须显式重建 `v2` 绑定；
- `ir.template.packs` 在过渡期只读兼容，新逻辑不写；
- 新版本通过新绑定生效，旧 Run 继续读取自己的冻结配置；
- SQLite 只做加法迁移，不重写既有绑定 JSON。

## 14. 安全边界

必须在每层阻断：

- 模型修改宿主文件或验证断言；
- 模型生成路径覆盖 Host/Baseline；
- 模板变量组成表达式、路径穿越或日志注入；
- Pack 根内外符号链接、Windows junction 和 TOCTOU；
- Registry 扫描后被替换或同版本重写；
- 模板 Profile 删除用户显式门禁；
- 模板文档读取任意文件或网络；
- Release 从手工目录吸收模板文件；
- ZIP 中同名文件、大小写冲突和路径穿越。

模板注册、文件快照、组装、Profile 执行和 Release 都基于摘要重新校验，不依赖上一次读取结果。

## 15. 错误码与事务边界

| 错误码 | 触发阶段 | 事务结果 |
| --- | --- | --- |
| `TEMPLATE_NOT_FOUND` | 列表详情、绑定 | 无变更 |
| `TEMPLATE_SCHEMA_INVALID` | 注册、重验 | 拒绝加载 |
| `TEMPLATE_ASSET_DIGEST_MISMATCH` | 注册、绑定 | 不允许发布版本 |
| `TEMPLATE_INTEGRITY_CHANGED` | 绑定、启动 | 不创建或启动 Run |
| `TEMPLATE_VERSION_IMMUTABLE` | 服务启动 | 拒绝复用摘要不同的版本 |
| `TEMPLATE_REFERENCE_INVALID/DUPLICATE` | 绑定 | 不写绑定 |
| `TEMPLATE_VALUE_INVALID` | 变量校验 | 不写绑定 |
| `TEMPLATE_INCOMPATIBLE` | 能力/格式投影 | 不写绑定 |
| `TEMPLATE_ARTIFACT_UNBOUND` | 文件投影 | 不写绑定 |
| `TEMPLATE_PATH_CONFLICT` | 多 Pack/模型路径投影与组装 | 绑定拒绝或 Run 不可交付 |
| `TEMPLATE_BASELINE_MISSING` | 模型提交/组装 | 组装失败，不允许发布 |
| `TEMPLATE_PROFILE_CONFLICT` | Profile 合并 | 不写绑定 |
| `TEMPLATE_SNAPSHOT_UNAVAILABLE` | Run 启动恢复 | Run 失败并保留原绑定 |
| `RELEASE_TEMPLATE_RENDER_FAILED` | Release | 不提交 Release 行和目录 |

模板资产 CAS 写入发生在 SQLite 绑定事务之前；数据库事务失败后允许产生无引用对象，由 GC 回收。组装和 Release 都先在临时目录完成，最终 `os.replace` 与数据库提交前仍保持旧版本可用。

## 16. 分阶段实施计划

### 阶段 1：绑定变量与冻结快照

范围：

- v2 变量来源；
- `template_packs[].variables`；
- 绑定投影和 `projection_digest`；
- 模板资产 CAS；
- `ir.template_bindings` 命名清理。

退出门：

- 绑定提交后删除临时 Pack 根，Run 仍能恢复；
- 同版本变量不同时产生不同配置和缓存键；
- 当前无模板绑定摘要不变。

### 阶段 2：宿主文件与基线

范围：

- `host_file` 注入组装；
- `baseline_file` 只读输入；
- `model_artifact` 一一匹配；
- 路径占用和冲突错误；
- 临时组装目录原子替换；
- 缓存键加入投影与基线摘要。

退出门：

- 模型工具无法覆盖宿主文件；
- 基线变更使匹配节点未命中；
- 未提交基线目标模型输出的 Run 不可交付；
- 冷复验使用压缩包内宿主文件并通过。

### 阶段 3：宿主文档模板

范围：

- v2 `release` 变量；
- `docs/acceptance-report@2.0.0` 文档模板选择；
- Release 宿主文档渲染；
- Manifest 来源和渲染记录；
- 保留路径冲突检查。

退出门：

- 模型无法填写最终测试数字；
- 同一 Manifest 重放得到相同文档 SHA；
- 未选择模板时输出与旧版本一致；
- Release 下载再次校验摘要。

### 阶段 4：Profile Pack 与验证模板

范围：

- 通用 Profile Pack 注册表；
- `verification/static-web-baseline@2.0.0` 真正执行；
- 显式 Profile 与模板 Profile 合并；
- 命令白名单、浏览器动作白名单和资源限制；
- 验证缓存键加入 Profile Pack 摘要。

退出门：

- 模板可以增加门禁但不能删除显式门禁；
- 相同 Profile 摘要相同时不重复启动；
- Profile 版本变化使 primary 缓存失效，冷复验仍执行；
- 平台核心不出现案例选择器或得分。

### 阶段 5：前端与质量来源

范围：

- 模板选择与变量表单；
- 冻结来源展示；
- Host/Baseline/Model/Rendered 文件分组；
- 质量和事件 API；
- 错误提示和可访问性。

退出门：

- 前端不提交摘要、不提供模板编辑；
- 所有运行来源可从 UI 追溯到模板版本；
- 旧无模板项目界面不增加误导性空配置。

### 阶段 6：案例隔离与基准

范围：

- 通用 Profile Registry；
- 先将现有 `snake-core-v1`、`snake-web-v1` 的完整定义快照到 Profile CAS，保证旧绑定可恢复；
- 将 `snake-core-v1`、`snake-web-v1` 移入独立 Pack；
- 平台核心只保留旧 ID 到 Pack 的过渡解析，不再保存案例函数名、棋盘尺寸或选择器；
- 平台测试改用通用夹具；
- 删除案例 Pack 的平台回归；
- 模板启用前后完整贪吃蛇重放。

退出门：

- 删除贪吃蛇 Pack 后平台核心测试、规划和执行仍通过；
- 贪吃蛇端到端只在案例基准中依赖；
- 输出版本数、Run 数、复用率、Token、浏览器次数和交付状态对照。

## 17. 验收与测试矩阵

| 层 | 必须覆盖 |
| --- | --- |
| Schema | v1/v2、未知字段、变量来源、kind 组合、版本唯一 |
| 文件安全 | 绝对路径、`..`、控制字符、链接、重解析点、超限、摘要 |
| 投影 | 能力/语言/格式、目标匹配、无未使用 Pack、多 Pack 冲突 |
| 变量 | 类型、required/default、尺寸、未知值、单次替换、密钥扫描 |
| 节点执行 | Host 不可见、Baseline 只读、目标必须输出、恢复检查点 |
| 组装 | 大小写冲突、bundle 展开、宿主/模型来源、原子替换、ZIP slip |
| 验证 | 模板 Profile 合并、显式门禁保留、缓存失效、冷复验 |
| Release | 来源完整率、模板引用、宿主文档、渲染 SHA、Archive 校验 |
| 兼容 | 无模板摘要和行为一致、v1 Pack、旧绑定、旧数据库启动 |
| UI | 仅兼容 Pack、变量表单、错误反馈、来源和制品分组 |
| 案例隔离 | 删除 `snake-*` Pack 后平台测试通过 |

## 18. 非目标

本方案不包含：

- 让用户上传任意可执行模板；
- 在模板中运行 Python、JavaScript、shell 或模板表达式；
- 自动修改冻结任务依赖；
- 用模板替代任务契约、Canonical Vector 或宿主验证；
- 为贪吃蛇等单项目增加平台专用字段；
- 允许模型修改 Baseline 以外的宿主文件。

## 19. 最终完成标准

完整模板体系完成需要同时满足：

1. 模板版本、变量、宿主文件、基线和 Profile 均被摘要冻结；
2. 任何模板资产变化都不能复用旧验证；
3. 模型不能绕过或覆盖宿主文件与断言；
4. 删除源 Pack 后旧 Run 和 Release 仍可重放；
5. Release 中每个文件都能追溯到模型、模板或宿主生成来源；
6. 未选择模板的项目保持原行为；
7. 平台核心不包含贪吃蛇领域知识；
8. 删除案例 Pack 后通用平台测试完整通过；
9. 完整贪吃蛇基准给出可复现的版本、Run、Token、复用和交付对照。
