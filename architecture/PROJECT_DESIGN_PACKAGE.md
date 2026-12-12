# FlowStudio 项目设计包

## 事实源与生命周期

`WorkingDraft` 保存模块、用户、场景、流程、范围、硬约束、风险和未决问题。工作稿补丁沿用稳定 ID，校验父子层级、依赖、业务交互、流程及其他对象的引用。依赖和父子层级禁止循环。业务交互用 `interacts_with` 表达，可以双向记录。

`DraftRevision` 冻结并记录所用工作稿 ID。候选正文依然通过 `DraftSpec` 投影到严格的 `DesignSpecContent 1.0`。成稿角色可单独提供 `requirement_scopes` 和 `design_decisions`。需求支持全局、模块或未明确范围，模块作用域可覆盖多个模块。约束 ID 引用同版工作稿的已核实约束。决策记录保留主题、取舍、理由、备选、证据和状态。候选修订可沿用同一输入版本中未改动的需求归属和决策记录。

独立评审核对冻结稿。评审上下文提供模块索引、有限的模块正文、业务流程索引和候选决策。报告可引用模块、需求、决策和正文条目，并保留问题 ID、严重程度、负责角色、关闭条件及来源。签收校验新评审记录的候选正文摘要。现有 Verdict 继续用于协议和历史。设计包将非阻断建议显示为 `PASS_WITH_WARNINGS`，将必须修复的阻断项显示为 `REVISE_REQUIRED`。

复杂项目的模块专题和独立评审使用按模块隔离的输入，每个会话最多并行三个调用。冻结前的分段成稿和评审复用讨论租约及持久化检查点。模型分片写入后汇总到同一个候选规格，通过原结构、证据和版本检查后才能进入签收。

成功签收在事务内写入原签收正文、原摘要、冻结设计包及其独立摘要。集成应用在同一事务登记项目规格版本。设计包由冻结候选、其绑定的工作稿和同版评审组装。Markdown、模块视图和 ZIP 从同一设计包派生。工程就绪检查和正式提交继续使用已有门禁、版本校验和回执。模块与业务关系由规划侧作为设计输入使用，开发任务及其执行依赖由下游规划生成。

## 读取接口

| 接口 | 内容 |
| --- | --- |
| `GET /api/v1/discussions/{session}/drafts/{draft}/design-package` | 候选或签收版本的全局视图、模块索引、评审状态和来源。旧签收版本返回 `status: legacy` |
| `GET …/design-package/modules/{module}` | 此版模块、父子和业务关系、需求与验收、全局约束、关联流程、风险、决策和评审发现 |
| `GET …/design-package/archive` | 已签收设计包 ZIP |
| `POST …/design-package/decisions/{decision}` | 带幂等键、理由和版本的架构决策审批，生成待重新评审的候选修订 |
| `GET /api/v1/projects/{project}/spec-revisions/{revision}/planning-input` | 同项目的签收规格、修订摘要、设计全局视图，可用 `?summary=true` 省去需求正文及逐条追踪 |
| `GET …/planning-input/modules/{module}` | 同项目签收版本的模块视图 |
| `GET /api/v1/discussions/{session}/export?draft_id=…` | 原 v1.0 输出 |

其中 `revision` 是登记返回的规格 UUID，`module` 是同版稳定模块 ID。模块与讨论来源归属于路径限定的设计版本。消息来源使用该会话的 `seq`，规划接口无需携带讨论全文。规划读取沿用工程检查及本地正式交接门禁。历史规格的默认响应继续提供 `revision.content`，摘要请求通过 `design: null` 表示缺少结构化设计。

## 导出与完整性

ZIP 包含 `manifest.json`、`project-spec.json`、`project-spec.md`、`design.json`、`modules/*.json`、`decisions.json`、`traceability.json` 和 `review.json`。模块路径映射在清单中。Markdown 是可读视图，JSON 提供完整的机器契约。

- `content_hash` 继续使用 v1.0 签收正文的规范化摘要。
- `design_package_hash` 对完整设计包 JSON 使用同一规范化摘要算法，覆盖来源版本、v1.0 正文、扩展设计、评审和追踪关系。
- ZIP 清单中的 `files` 对文件原始字节计算 SHA-256。模块细节中的 `module` 与 `design.json`、规格、决策、评审和追踪文件共同构成可重组的设计包。
- 工程交接 JSON 的 `engineering_context.design_package` 保存扩展设计，v1.0 正文继续位于 `spec_content`。清单保存单独的设计包及上下文摘要。历史工程包原有摘要规则继续有效。

数据库仅需按原启动流程执行幂等建表。历史签收行可直接读取，无需回填新设计信息。数据库备份和回退见[实施报告](../docs/reports/collaborative-design-workspace-upgrade.md#兼容迁移与回退)。
