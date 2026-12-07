# FlowStudio 第一阶段协作设计中心升级

## 开发前审计

| 链路 | 实际行为和缺口 |
| --- | --- |
| 工作草稿 | `WorkingDraftContent` 已有稳定模块、场景、步骤、范围、来源、硬约束和澄清状态。初稿引擎支持单次、分段和增量策略，真实模式的分段执行会保存已通过的章节和额度。 |
| 候选与评审 | 候选稿保存工作稿版本引用、逐条需求来源、共识与分歧。独立评审有稳定发现 ID、负责角色和关闭条件，可以定向复核。原评审输入主要看到 v1.0 正文，模块关系不随正文一起传入。 |
| 签收与导出 | `SpecHandoff` 用严格的 v1.0 规格交付。`DraftSpec.to_content()` 会移除需求来源、追踪关系、风险及变更记录。模块、范围和流程留在讨论库。 |
| 工程交接 | 已有版本检查、工程缺口诊断、冻结、摘要、提交与回执。上下文只投影简化模块、约束指针、假设和评分引用。 |
| 规划读取 | 升级起点的分支已有项目与签收规格登记、资源归属检查和本地工程交接适配。本地规划注册器当时保存引用，SE-lib 规划在外部部署。主分支合并时另有本地规划与观测实现接入，设计包读取沿用主分支的工程交接门禁。 |
| 用户交互 | 已有工作区、议程、专项任务、影响分析、补丁、历史版比较与执行事件。初始页面的客户端随机 UUID 与集成项目登记冲突，会阻断首次创建讨论。工作稿专项任务也存在显示修订号与后端内部版本 0 的比较差异。 |

开发分支启动时已有平台接线、数据库登记及 API 改动。实现基于这份工作树继续，保留已有集成内容。基线测试的 6 个签收导出用例依赖两应用共享旧全局服务，切换到独立项目和同一临时数据库后恢复通过。

## 参考与采用

| 参考 | 采用方式 |
| --- | --- |
| [GitHub Spec Kit](https://github.com/github/spec-kit) | 保留规格、规划、执行的阶段边界，给规划方稳定的输入版本。 |
| [OpenSpec](https://github.com/Fission-AI/OpenSpec/blob/main/docs/writing-specs.md) | 延续已确认基线与增量补丁，在归档中保留需求变更和来源。 |
| [MetaGPT](https://github.com/FoundationAgents/MetaGPT) | 用结构化模块、需求和决策交付角色成果，保留自然语言论证。 |
| [Magentic-One](https://microsoft.github.io/autogen/stable/user-guide/agentchat-user-guide/magentic-one.html) | 复用已有议题、问题与停滞记录，模块专题仍采用既有队列和预算。 |
| [LangGraph](https://docs.langchain.com/oss/python/langgraph/persistence) | 保留数据库检查点、人工中断及局部恢复的边界。 |
| [Anthropic Building Effective Agents](https://www.anthropic.com/research/building-effective-agents) | 让简单项目沿用短链路，继续独立评审，并由确定性规则校验引用。 |
| [Aider](https://aider.chat/2023/10/22/repomap.html) | 优先传递模块索引与相关正文，规划按需读取。 |
| [Codex](https://github.com/openai/codex) 与 [Claude Code](https://code.claude.com/docs/en/permission-modes) | 保留讨论消息流，把设计阅读、确认与正式交接放在可选择的阶段。 |

## 实现与接口

`WorkingDraft → DraftRevision → ReviewResult → SpecHandoff → SpecRevision → planning-input` 继续沿用版本链。签收时同时冻结结构化成果，用同一内容组装讨论侧栏、ZIP 和工程上下文。[数据流、接口和摘要规则](../../architecture/PROJECT_DESIGN_PACKAGE.md)

- **设计对象**。扩展工作稿模块，支持目标、非职责、接口、局部约束、场景、外部依赖、风险和模块验收。独立记录双向业务交互与依赖。成稿可记录需求模块归属、全局需求、约束引用和 ADR，保留评分来源和人工可见的取舍。
- **变更与评审**。延续影响分析、稳定 ID 补丁、冻结送审与问题复核。工作稿或候选稿可作为定向讨论基线。候选模块的用户变更通过同版工作稿发起，局部补丁保留无关模块。独立评审可引用模块和决策。
- **上下文与预算**。模块专题使用定向投影、相关流程和需求片段。独立评审使用全局索引和有限模块细节。显式模块、业务流程和依赖或风险会影响初稿策略，长文本自身不会触发分层。继续使用分段检查点、预算及重试上限。
- **工作台**。侧栏增加设计包导航、模块按需读取、来源跳转、专题与局部修改操作。沿用专注阅读、版本选择、变更和评审视图。普通评审建议仍可签收，存在阻断评审发现时界面显示待处理。新建讨论先在服务端登记项目。
- **交付**。签收事务保存设计包、旧版 JSON 和项目规格修订。工程就绪通过后，扩展上下文进入原工程交接包。规划端可读取完整兼容输入或轻量全局视图及模块详情。

主要实现位于 `backend/discussions/project_design.py`、`application.py`、`repository.py`、`routes.py`、`engineering_handoff.py`、`directed.py`、`agent_execution.py`、`spec_patch.py` 和 `patch_service.py`。初稿和成稿契约扩展位于 `backend/initial_drafts/` 和 `backend/roles/contracts.py`。集成读取及本地交接位于 `backend/platform/api.py`、`backend/platform/services.py` 和 `backend/main.py`。前端变更位于 `ProjectDesignPanel.tsx`、`DiscussionSpec.tsx`、`WorkingDraftStructure.tsx`、`Workbench.tsx` 和周边显示组件。清单及包扩展位于 `tech/artifacts/schema/`，验收入口位于 `tests/test_project_design.py`。

## 兼容迁移与回退

启动时沿用 SQLite 幂等初始化，新增 `project_design_packages` 表，通过会话和草稿版本关联签收记录。原表、原字段和签收摘要保留。旧版本继续可读取、可导出，并在规划读取中明确缺少结构化设计。冻结记录、版本归属和原有幂等记录都在服务端核对。

升级前可用 `python -m backend.platform.backup <源数据库> <新备份路径>` 生成含已提交 WAL 内容的 SQLite 快照。仅回退运行版本时可保留新增表，旧版代码继续使用原签收表。需要还原数据库时，先停服务并额外备份当前库，再将服务配置指向升级前的快照。升级后产生的签收和讨论应从当前库单独保留。已在临时运行库验证 SQLite 备份，备份库的 `PRAGMA integrity_check` 返回 `ok`，并可读取冻结的设计包记录。

## 验证

### 离线模拟

`python -m pytest -q -rs tests backend/tests spec_handoff/tests` 全量回归通过 415 项、跳过 8 项，另有 116 个子用例通过。计算器、RAG 知识库、分层即时通信通过模拟角色夹具覆盖从工作草稿到签收和工程交接。自动化校验 ZIP 摘要、Markdown 与 JSON 的正文一致性、同版规划读取和服务重启。专项用例也覆盖模块专题、局部补丁、无关模块稳定、非法引用及签收包篡改。

初稿超长、输出截断、中断恢复、约束保护和多轮收敛沿用并运行现有测试。另外使用 `RUN_CHANGE_BENCHMARK=1` 运行 `python -m pytest -q -k simulation_benchmark tests/test_change_execution.py`，原全量报告中跳过的 4 个模拟基准全部通过。

补强签收前的同版评审摘要核验后，执行 `python -m pytest -q backend/tests tests/test_project_design.py tests/test_engineering_handoff.py tests/test_signed_spec_export.py spec_handoff/tests`，通过 154 项，跳过 1 项外部工程交接用例，另有 2 个子用例通过。

### 前端构建与浏览器

使用 Node 24 执行 `tsc --noEmit` 和 `vite build --configLoader native`，两项均通过。Vite 报告主包体积提示。以临时数据库启动 Uvicorn，通过 Edge 在实际工作台完成项目创建、候选稿评审、模块读取、专题任务、指定模块的变更提案、专注视图、签收和 ZIP 下载。

### 真实模型与外部规划

环境没有配置 DeepSeek 密钥，也没有可用的 SE-lib 目标。真实模型和外部规划联调未运行。三类设计案例使用模拟输出，本地规划读取契约已由集成测试覆盖。

## 第一阶段补齐

- 大型候选规格先写项目全局字段，再按模块和页写需求。整稿格式错误、输出截断或超时也可触发分片。分片与专题从已完成的检查点继续，汇总后仍按原规格契约核对需求、依据和验收条件。
- 复杂项目自动运行模块专题，每个会话最多同时处理三个模块。结构化成果保留模块建议和来源，用户仍可另行提出局部专题。
- 模块独立评审读取冻结模块及关联需求，结论与全局评审汇总。仍有阻断发现时不得签收。
- 「设计包 → 设计决策」支持填写理由并采纳、否决或延后。审批写入用户证据，生成候选修订并重新送审。旧候选及历史签收内容保留。

场景测试覆盖整稿无效后的自动分片、截断后恢复、百条需求分页组装、并发上限、模块阻断门禁与审批幂等。前端通过 TypeScript 和 Vite 构建，Edge 实测能审批设计决策，并在新候选版看到带用户来源的状态。

## 已知边界

设计包继续使用 v1.0 规格的 200 条需求上限。当前环境缺少 DeepSeek 密钥和外部 SE-lib 地址，真实模型与外部规划联调仍无法验收。原截图的执行诊断未出现在当前工作树的本地数据库，测试复现了同类输出格式连续失败和截断。

建议第二阶段先读取 `planning-input?summary=true`，再按需取得模块与验收细节。规划器应以签收修订 UUID 绑定任务和证据，并自行构建任务依赖。外部 SE-lib 接通后，需要验证现有规划 Agent 对真实设计包和大规格的实际消费。
