# 讨论工作台后端（API 与持久化）

讨论工作台的 HTTP、SQLite 持久化和 Agent 执行协调层。会话状态由[编排内核](../../discussion_orchestration/README.md)管理，角色契约与模型调用由 [Agent 角色模块](../roles/README.md)负责。

## 局部变更和中断恢复

- [impact.py](impact.py) 的 `scoped_requirement` 识别明确限定单条 FR 的修订。用户补充与原始请求一起参与判断，明确排除的编号不会获得写权限。存在其他目标、歧义或受保护对象时走常规分析。结构关联仍由 `make_report` 核对。
- [changeFlow.ts](../../frontend/src/changeFlow.ts) 只允许新返回的、无需额外确认的单目标局部报告直接准备预览。涉及关联约束、评审问题或跨模块影响时，用户先核对范围。计划确认和最终应用是两个独立操作。刷新页面只读取已有状态，不能触发自动应用。
- [execution_service.py](execution_service.py) 通过 `execution_view` 返回 `available_actions` 和 `retryable_task_ids`。前端据此提供恢复入口。所有写请求仍校验基线、授权、执行版本和任务预算。新增状态时要同时检查命令校验、恢复操作和页面提示。
- [讨论引擎](../../discussion_orchestration/engine.py) 的 `patch_publication_problem` 统一判断普通补丁的发布时机。影响报告列表和预览列表返回 `state_version` 与阻断原因 `publication_block`。预览列表以最新补丁为准返回 `available_actions`。生成、应用和任务恢复时服务端再次检查，评审进行中仍可取消有效预览。合并需求的专用评审替换入口不向普通补丁开放。
- 生成步骤对 JSON 语法错误以及声明需用户处理却没有提供具体问题或异议的输出自动重试，最多两次且受任务预算限制。超限时保留已完成任务。长上下文优先保留用户输入、直接来源和评审依据，只允许引用实际发送的证据。必要信息仍超限时返回 `context_budget`，请拆分请求。
- 相关回归用例位于 [影响分析](../../tests/test_change_impact.py)、[执行恢复](../../tests/test_change_execution.py)、[补丁校验](../../tests/test_spec_patch.py) 和 [前端状态](../../frontend/tests/changeFlow.test.mjs)。

依据：`README.md` 分工表、`FLOWSTUDIO_DESIGN_INPUT.md` §5/§6、`architecture/API_SPECIFICATION.md`。

依赖：Python 3.11+、`fastapi`、`pydantic>=2`；签收门禁调用仓库内 `spec_handoff/`（成员 5）；存储用标准库 `sqlite3`，无额外驱动。

## 目录

```text
backend/discussions/
├── codec.py        # 引擎 dataclass <-> JSON（唯一反射引擎模型的文件）
├── schema.sql      # 表结构与索引，已有数据库由 repository.py 迁移
├── repository.py   # 事务、seq 镜像、CAS、幂等、调用尝试、草稿/评审/交接
├── schemas.py      # HTTP 出入参（对外字段只改这里）
├── errors.py       # ReasonCode -> HTTP 映射与错误信封
├── application.py  # 协调服务：幂等 -> 读状态 -> 调引擎 -> 单事务落库
├── agent_execution.py # 快照组装、自动执行、租约恢复与用量协调
└── routes.py       # /api/v1 路由与 install(app)
```

## 接线

```python
from backend.discussions.routes import install

install(app)                    # 只追加路由与异常处理器，既有 demo 路由原样保留
install(app, with_agents=True, with_export=True)  # 正式工作台的接线方式
```

存储路径由环境变量 `DISCUSSION_DB` 决定，默认 `backend/.data/discussions.sqlite3`。首次连接初始化表结构。启用 Agent 后，启动时扫描同一执行模式下可恢复的运行记录，并通过租约接续执行。默认执行模式为 `simulation`，可用 `DISCUSSION_AGENT_MODE=off` 进入手动联调。

轮次硬上限由 `DISCUSSION_MAX_DIRECTED_ROUNDS` / `DISCUSSION_MAX_REVISION_ROUNDS` 指定（定向补充默认 2 轮，修订轮次可配置）：定向补充超限返回 `ROUND_LIMIT`；评审再次退回且修订轮用尽时转人工澄清。价值分歧（`Issue.kind=value`）不走点名回应，直接进澄清卡交用户裁决。权衡分歧（`Issue.kind=tradeoff`）在成稿或切议题前自动派发一次主持人 `SCORING` 任务，按五个维度加权排名，会话详情里的 `scorecard` 返回各方案得分与被采纳方案。模拟模式下可用 `DISCUSSION_SIMULATE_DIVERGENCE=tradeoff`（或 `value`）复现这两条支路。记录员保留的 `agreements` / `alternatives` / `disagreements` 随草稿版本返回，仅用于展示，不进入导出正文。

## 接口

以下为讨论工作台主要路由。写命令还会核对相关版本号和会话状态。

| 方法 | 路径 | 成功码 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/v1/projects/{project_id}/discussions` | 201 | 创建会话；幂等键必填 |
| GET | `/api/v1/discussions/{id}` | 200 | 阶段、参与者、当前草稿与正文、草稿/评审历史、预算、`state_version` |
| GET | `/api/v1/discussions/{id}/messages?after_seq=&limit=` | 200 | 增量分页；`limit` 默认 20 / 最大 100，游标 `next_cursor` |
| POST | `/api/v1/discussions/{id}/messages` | 200 | 用户补充/回复，带上下文 `input_version` |
| POST | `/api/v1/discussions/{id}/actions` | 200 | `pause`/`resume`/`cancel`/`require_changes`/`submit_*` |
| POST | `/api/v1/discussions/{id}/confirm` | 200 | 签收：先过 `spec_handoff.sign_off` 门禁，通过后写 `spec_handoffs`（含正文与 `content_hash`） |
| GET | `/api/v1/discussions/{id}/export?draft_id=` | 200 | 默认导出已签收正文。指定版本可下载签收正文或通过结构校验的候选规格预览 |
| GET / DELETE | `/api/v1/discussions` / `/api/v1/discussions/{id}` | 200 | 列出会话供最近会话和搜索使用，或从本地历史移除某一会话 |
| GET | `/api/v1/discussions/{id}/drafts/{draft_id}` | 200 | 按需读取历史候选规格与版本信息 |
| GET | `/api/v1/discussions/{id}/working-drafts` 和 `/working-drafts/{draft_id}` | 200 | 工作草稿历史及单版正文 |
| GET | `/api/v1/discussions/{id}/issues/{issue_id}` | 200 | 读取当前或历史问题状态、关闭条件、来源和关联条目 |
| GET | `/api/v1/discussions/{id}/events` / `/activity` / `/draft-metrics` | 200 | SSE 变更通知、执行记录与草稿指标 |
| POST | `/api/v1/discussions/{id}/interactions` | 200 | 提问、定向分析及需求修改等统一交互 |
| POST | `/api/v1/discussions/{id}/changes` | 201 | 准备变更提案 |
| GET | `/api/v1/discussions/{id}/changes` 或 `/changes/{change_id}` | 200 | 列出变更或读取单项及其状态历史 |
| POST | `/api/v1/discussions/{id}/changes/{change_id}/actions` | 200 | 提交或撤回提案 |

签收回执的 `handoff.export_url` 和已完成会话详情的 `export_url` 都指向下载入口。下载使用签收时保存的正文，哈希及交接信息保存在签收记录中。

下载不走 `JSONResponse` 直接序列化，而是复用 `spec_handoff.export`：契约字段顺序、2 空格缩进、UTF-8 无 BOM、LF 行尾，写出前再跑一次结构 + 1 MiB 校验（不通过返回 409）。因此下载到的 `design-spec.json` 可**直接**用 FlowStudio「导入规格 JSON」加载；响应头 `X-Content-Hash` 与 FlowStudio `content_hash()` 同算法，可用于比对 `SpecRevision.hash`。

创建会话、发消息、交互、调度和签收等写命令要求 `Idempotency-Key`（UUID），scope 为「HTTP 方法 + 资源路径」：同键同体回放原响应，同键异体返回 409 `IDEMPOTENCY_CONFLICT`，入参校验失败不占用键。

### 变更提案

准备提案需要 `base_draft_id`、`base_revision`、`input_version`、`expected_state_version`、`source`、`scope`、`target` 和 `description`。可附会话内的 `source_seqs` 和 `change_type`，后者默认为 `revise`。工作草稿读取 `revision`，候选稿读取 `version`。目标的 `kind` 为 `working_draft` 或 `candidate`，局部范围须填写存在于基线内的 `item_id`。评审整改还须提供本版待整改的 `review_id`。

| 来源 | 记录入口 | 提交或处理方式 |
| --- | --- | --- |
| `requirement_change` | 提案 API，或旧交互直接提交时记录 | 走原有实质性输入路径，推进输入版本并重建快照 |
| `candidate_revision` | 提案 API，或用户退回通过评审的候选稿时记录 | 走原有候选稿退回动作，派发修订 |
| `review_remediation` | 独立评审返回 `REVISE` 时登记，也可基于该评审创建用户提案 | 走原有整轮整改动作，按评审负责角色派发 |

成稿可将有明确处理方案、验证方法和回应记录的阻断项送交独立评审。签收要求当前输入版本的阻断项经过复核并关闭。评分卡可以声明方案实际覆盖的问题及冲突的用户约束来源，编排仅采纳符合已知硬约束的方案并保留未覆盖分歧。

派发时固定任务的消息截止序号。问题依据、有效用户约束和当前草稿所需原文在选择上下文前确定。证据超出快照、已被替换或在实际请求中丢失时，尝试会记录 `context_evidence_missing` 并停止调用。结果接收也会拒绝已被替换的答复作为当前依据，旧答复仍可在历史中追溯。可选历史可压缩。候选稿整篇生成，定向修订仅写回命中条款。模块评审独立读取同一冻结稿并保留检查点。

质疑、工作稿发言、立场、回应及评分输出可恢复字符串中的裸换行、回车或制表符，或在解析器定位的对象键前补一个逗号。质疑中的同一键只有重复值完全相同时才可折叠。恢复后的结果继续校验契约和证据。专业角色提出重大修改或需要用户裁决的修改时，关联异议必须引用同一目标。评分的覆盖 ID 必须属于本轮分派的权衡问题。重试会提示修复对应字段。自动重试耗尽后，工作台的「重试 Agent」从当前未完成任务继续，保留已有发言和未决问题。

用户澄清后，主持人只提交由本轮可见用户消息支持的增量变更，原稿中未受影响的内容继续沿用。分段更新的请求会列出本轮可用证据序号，并只给出本章的规划与变更字段。校验失败时按章节定位到对应变更。早期工作稿按章节保存检查点。可无歧义恢复的转义或单个对象逗号在本地处理，避免重发已具备完整证据的章节。

候选稿一次生成完整对象，退修可仅提交指定条目，由服务端还原整稿。冻结前核对用户来源、变更去向和交付目标。容量不足或重试后仍被截断时保留有效稿。历史分片只读，不参与新稿拼接。独立评审可按模块并行核对，再汇总为一份结论。

主持人在整合阶段核对目标、验收及跨模块一致性。发现有依据的覆盖缺口时，登记到现有问题账本。设定 `DISCUSSION_FOCUSED_COLLABORATION=1` 后，首批专业发言仍独立提交。明确的竞争性写入，或质疑后仍需专业判断的直接依赖问题，可追加一次聚焦核对。互补建议、已有充分回应路径的问题沿用原讨论。

简单的单人流程可以把关联模块的正常路径、异常与风险放在一个议题中核对。判断依据包括带用户证据的具体步骤、模块关系和风险验收条件。浏览器自带存储与页面刷新归入运行边界及恢复场景。独立维护的外部服务及其交互仍参与议题分流。 角色读取用户答复时同时看到关联问题，只有现有答复和合理默认值不足以满足业务规则时才追问。用户明确保留的选择仍由用户决定。

在 `DISCUSSION_ROUTING_MODE=active` 下，启用聚焦协作的新会话遇到重大或阻断事实问题时，如果没有已知负责人、可用的依据作者或唯一的能力匹配，可调用一次 Host 判断。请求包括有效用户原文、工作稿目标与约束、问题依据及相关设计对象。Host 可建议议题内角色回应、向用户询问必要事实或沿用规则。建议经过现有调度命令校验。调用失败或建议越界时，记录原因并走合法回退。缺少必需证据时保留未决问题。

设定 `DISCUSSION_ADAPTIVE_CONVERGENCE=1` 后，新会话根据结构化风险、模块依赖和共享流程安排议题。必要角色从当前允许的专业角色中选取。单一参与者的已确认流程在同一验收范围内时，可以在单议题中同时核对正常流程、异常和有依据的全局风险。独立流程、外部依赖或专项高风险模块沿用常规议题策略。依赖缺失或循环时先澄清。缺少用户裁决时，只切换到依赖明确且满足的独立议题。会话累计用量只用于记录。旧会话若因预算暂停，可手动恢复。
| `agent_suggestion` | 现有 Agent 任务产出经过校验的建议时登记 | 主持人发布工作草稿后记录采纳或拒绝，暂缓与质量门禁失败时保留提案 |

提案 API 创建状态为 `proposed`。人工命令携带 `action=submit|withdraw`、当前 `expected_state_version` 和幂等键。准备和撤回仅写入变更记录。提交时重新校验输入版本、草稿 ID、草稿修订、目标和依据，并在一个事务中保存编排结果、状态历史和幂等回执。提交成功返回原有决策信封及 `change`，撤回返回变更记录。已提交代表旧流程已接收，规格是否发布和签收由原流程判断。

合法转换为 `proposed → submitted | withdrawn`（用户及评审来源）和 `proposed → accepted | rejected`（Agent 来源）。旧流程直提可初始记录为 `submitted`。每个变更在 `change_requests` 中以会话 ID 和变更 ID 定位，状态事件随记录保存，提交或主持处理事件引用产生的消息。服务启动时追加建表，旧会话快照和旧消息无需迁移。旧流程在尚无草稿时直接提交的记录允许空草稿 ID 和修订号。已经存在的历史消息仍可使用原有历史接口。

后续 `ImpactReport` 与 `SpecPatch` 可以引用同一组 `session_id`、`change_id` 和 `ChangeBaseline`（草稿 ID、修订、输入版本），继续沿用 `ChangeTarget` 和会话内消息序号。进入下一阶段前需确定影响范围与任务关联规则、补丁操作及需求 ID 继承规则，以及提交确认、冲突与回滚边界。当前的局部范围和变更类型用于定位、校验和追踪。

### Stage 02 变更影响分析

工作台基于当前工作草稿或候选规格准备提案，再生成影响报告。提案携带 `analysis_required=true` 时，局部范围允许先留空目标来进行定位。分析、确认和取消保持规格版本、讨论快照及任务队列。确认的计划可以进入规格补丁预览。

替换候选规格中的既有验收用例时，已确认的报告必须直接授权对应需求及具体用例。补丁按原位置逐条校验，删除用例或同时修改未授权用例会被拦截。

| 方法 | 会话下的路径 | 用途 |
| --- | --- | --- |
| POST | `/changes/{change_id}/impact` | 分析或重试。传 `expected_state_version`，可传 `requested_scope` 和 `supplement` |
| GET | `/changes/{change_id}/impact` | 读取同一次变更的报告历史，最新在前 |
| GET | `/impact-reports` | 读取各变更的最新报告 |
| POST | `/changes/{change_id}/impact/{report_id}/actions` | `confirm` 或 `cancel`，携带 `expected_state_version` |

报告以 `report_id` 标识，保留原变更 ID、草稿 ID、修订和输入版本，以及多条意图、请求范围、判定范围、风险、置信度、疑问、角色、证据和用量。新增项可以没有既有对象 ID。直接影响标注当前提议的变更，间接与潜在对象仅供检查，硬约束保留保护属性。每条已知依赖路径保存关系和来源序号。缺失关系随报告公开。状态覆盖 `ready`、`needs_clarification`、`failed`、`confirmed`、`canceled`、`stale` 和 `superseded`。重新分析写入新报告，既有报告保留可查。只有当前基线的最新可确认报告可以确认。幂等回执与报告状态同事务写入。

`design_objects.py` 按版本读取稳定 ID、模块父子和依赖、流程步骤及参与角色、候选需求及验收条件、评审和问题关联。原契约中的无 ID 条目使用父对象、类型、文本摘要和重复序号生成索引键。权限、场景与流程、约束作用域可从基线附带的显式 `design_links` 读取，缺少相应事实时报告未知关系。相同角色或语义接近仅可用于定位提示。既有对象、作用关系与来源按当前会话和基线核验。

`impact.py` 用规则处理明确的产品改名和无实质变化，复杂请求使用模型识别意图与潜在线索，再由程序校验 ID、遍历结构化依赖、识别保护和冲突并判定执行范围。角色计划按对象类型和风险选择现有角色。主持人负责协调，评审员参与后续独立验证。跨模块或全局影响会在局部请求中显示范围升级提示。上下文按全局约束、索引、相关对象详情及证据构建，最多 12,000 UTF-8 内容字节，模型每次尝试最多 1 次调用、1,200 输出 token、35 秒，用量计入会话统计。模拟模式与真实模式分别记录。

参考机制包括 OpenSpec 的基线与增量校验、Spec Kit 的缺口及歧义检查、LangGraph 的持久化等待与条件分流、Aider 的按关联和预算选择上下文、Anthropic 的动态分工及独立验证。当前 SQLite 事务和主持人工作流已覆盖这些边界所需的持久化与协调能力。全量图运行时、仓库级索引、自动修改补丁和自动调度属于不同层面的能力。 [OpenSpec](https://github.com/Fission-AI/OpenSpec/blob/main/docs/concepts.md) · [Spec Kit](https://github.com/github/spec-kit/blob/main/templates/commands/analyze.md) · [LangGraph](https://docs.langchain.com/oss/python/langgraph/interrupts) · [Aider](https://aider.chat/docs/repomap.html) · [Anthropic](https://www.anthropic.com/research/building-effective-agents)

离线测试运行 `python -m pytest tests/test_change_impact.py`。配置真实模型后，可用 `RUN_REAL_IMPACT_EVAL=1` 运行其中的 `test_real_model_impact_quality`，该案例只使用测试生成的虚构请求。接入下一阶段时，需绑定最新已确认报告、变更 ID、基线及证据，校验每个补丁操作的授权和约束，定义应用后审查、冲突及回滚语义。

### Stage 03 规格补丁

当前候选稿优先进入增量补丁。工作草稿面板可以对其独立基线提出补丁。两种基线使用各自的内容 Schema，通过 `PatchOperation` 共享增删、替换、字段修改、关联与需求细化操作。合并和拆分保留操作契约，应用时返回明确的兼容错误。

| 方法 | 会话下的路径 | 用途 |
| --- | --- | --- |
| GET | `/changes/{change_id}/patches` | 读取补丁预览、状态及历史 |
| POST | `/changes/{change_id}/patches` | 预览显式结构化操作集合 |
| POST | `/changes/{change_id}/patches/generate` | 由规则或专业角色产生合并预览 |
| POST | `/changes/{change_id}/patches/{patch_id}/actions` | 应用或取消，提交 `patch_hash`、`preview_hash` 和 `expected_state_version` |

操作通过稳定对象 ID 和字段白名单定位。修改类操作携带预期值或哈希。标识、来源、授权、作者及版本在服务端绑定。操作依赖按拓扑顺序执行，相同写入折叠，竞争性写入、失效引用和超授权返回错误。仅直接获授权的既有对象可修改。可见证据及明确的用户替换或撤销意图是修改工作草稿硬约束的额外条件。

预览在副本上计算字段差异、依赖变化、保护检查、冲突、质量校验和预计内容哈希。工作草稿继续通过原质量门禁，候选稿通过原结构、验收、追溯和稳定 ID 校验。已知相反规则与 Challenger 报告的未解语义冲突保存在补丁问题记录中。申请、影响报告、操作、结果谱系和用户应用消息可相互追溯。

套用补丁时重新校验最新已确认报告、基线和预览。补丁记录、会话、草稿版本、消息、变更状态及幂等回执在同一 SQLite 事务写入。候选稿以新版本冻结送审，并要求同一内容哈希的独立评审通过后方可签收。工作草稿发布为新修订。此后成稿如缺少工作草稿到候选规格的对象映射，会记录映射待补齐并沿用现有成稿流程。历史签收正文和 FlowStudio 导出保持可读。

专业生成复用 Product、Designer 和 Architect，并在计划要求时加入只读 Challenger 检查。确定性引擎负责组合操作及报告冲突，Reviewer 独立验证冻结候选稿。真实模型每个专业请求使用受限的对象摘要、相关依赖、证据和全部硬约束，并计入会话用量。专项测试运行 `python -m pytest tests/test_spec_patch.py`。同一合成案例的在线对比可设置 `RUN_REAL_PATCH_EVAL=1` 再运行其中的对比测试。

### Stage 04 增量执行与收敛

已确认的影响计划从原有补丁生成入口进入变更级任务图。规则任务、专业任务和只读质疑任务分别记录职责、读取对象、写入授权、问题 ID、依赖任务、基线、输入指纹、预算和结果引用。独立任务最多三项并行；有依赖的任务等待上游结果落库。简单变更直接处理，竞争字段进入定向质疑与人工选案，重大范围变化经明确确认后交给原有完整讨论入口。当前分支绑定既有会话角色范围。

| 方法 | 会话下的路径 | 用途 |
| --- | --- | --- |
| GET | `/changes/{change_id}/execution` | 执行计划、进度账本、竞争方案及当前版本收敛状态 |
| POST | `/changes/{change_id}/execution/actions` | 暂停、继续、单任务重试、定向重规划、选择方案或确认完整讨论 |

模型调用与规格写入分开进行。每个任务完成后独立写入 SQLite，保留成功结果和失败分类。进程重启可接续已过期的租约，旧租约不能写入结果或生成预览。可恢复失败保留任务、尝试与额度，人工指令使用幂等回执。外部请求中断后的用量按已预留上限保守计账。

复用限定在同一会话。指纹涵盖当前对象及明确依赖、有效用户输入、硬约束、问题、证据、角色和契约配置、任务范围及上游结构化结果。复用前重新检验状态、证据、Schema 和写入范围。跨版结果使用新任务 ID 并记录来源。重新执行的上游若产生相同结构化结果，可剪枝下游；基线、授权或任务输入变化时，旧任务失去当前写入资格。传统补充消息继续走原有输入快照失效路径。

进度账本记录任务完成、问题、补丁、候选哈希、实际与估算用量、停滞和下一步。阶段四生成的预览只有在任务图就绪、确认意图覆盖齐全且通过 Stage 03 门禁时才能应用。收敛还需要新稿的独立评审通过、内容哈希一致和没有阻断问题。评审保留全局结构校验与父稿问题复核，提示优先处理受影响对象。固定前缀和受限上下文沿用已有角色调用及单次模型容量，关键约束与读取到的证据超过预算时会明确停止。

变更计划新建时读取 `DISCUSSION_CHANGE_MAX_MODEL_CALLS`、`DISCUSSION_CHANGE_MAX_TOTAL_TOKENS`、`DISCUSSION_CHANGE_MAX_OUTPUT_TOKENS`、`DISCUSSION_CHANGE_MAX_REVISION_ROUNDS`、`DISCUSSION_CHANGE_MAX_REPLAN_ATTEMPTS`、`DISCUSSION_CHANGE_MAX_RETRIES`、`DISCUSSION_CHANGE_EXECUTION_TIMEOUT` 和 `DISCUSSION_CHANGE_MAX_STALLS`。默认两轮无进展停止，重规划只涉及受影响任务。用量、额度和停滞计数均随计划持久化。

Magentic-One 的任务与进度账本在本项目中由程序维护。Skyframe 的依赖追踪与变更剪枝映射到任务输入指纹。LangGraph 的 Pending Writes 映射到已有 SQLite 逐任务提交。Anthropic 的分工和独立评估映射到专业任务、只读质疑和现有 Reviewer。项目继续使用自研状态机、SQLite 和现有角色执行器。 [Magentic-One](https://microsoft.github.io/autogen/dev/user-guide/agentchat-user-guide/magentic-one.html) · [Skyframe](https://bazel.build/reference/skyframe) · [LangGraph](https://docs.langchain.com/oss/python/langgraph/checkpointers) · [Anthropic](https://www.anthropic.com/research/building-effective-agents)

专项回归运行 `python -m pytest tests/test_change_execution.py`。设置 `RUN_CHANGE_BENCHMARK=1` 可运行四组离线对照，模型用量字段在模拟路径中保留为空。工作稿到候选稿映射缺失时仍会使用现有成稿流程。Stage 05 可读取当前候选内容哈希、覆盖证据、未决问题、复用记录和独立评审结论，再接入缺口分析。

## 数据表

自适应初稿使用 `adaptive_drafts` 保存每个执行成功单元、恢复状态和用量。检查点受会话租约与输入版本保护。真实模式的其他角色用量由 `discussion_role_token_budget` 记录，按实际报告结算。累计调用与 token 不再限制会话。单次上下文、有限重试和无进展保护仍然有效。会话读取仅公开进度与用量。详见 [恢复与预算设计](../../docs/reports/adaptive-draft-engine.md)。

当最新调用因输出校验失败时，讨论详情的 `participants[].error_code` 为 `invalid_output`，可选的 `diagnostic` 给出字段或规则。例如 `literal_error at findings/0/severity` 表示第一条评审发现的严重度枚举不合法。对应的调用记录保存在 `role_attempts`。旧记录可能缺少诊断或用量。

初稿章节引用不一致时，`draft_consistency` 的诊断可定位到待修章节和字段。上游模型拒绝请求时，诊断保存 HTTP 状态码，`error_code` 区分余额、无效请求、请求过大和上下文超限。讨论状态返回诊断，执行记录返回分类后的错误码。工作台 API 自身的 HTTP 错误单独处理。

`discussion_sessions`（整包 `session_state` + `state_version`）、`discussion_messages`（`PRIMARY KEY(session_id, seq)`）、`role_attempts`、`draft_revisions`、`review_results`、`spec_handoffs`（含签收正文 `content_json` 与 `content_hash`）、`idempotency_keys`、`discussion_events`、`discussion_runs`、`discussion_milestones` 和 `spec_handoff_versions`。

## 三条不可违背的实现约定

1. **`seq` 由引擎生成，数据库只镜像。** SQL 里不出现 `seq + 1`；投影序号不连续直接抛 `DuplicateProjection`，而不是静默写入。
2. **`session_state` 整包为唯一事实源。** 消息表是它的投影，只为 `after_seq` 分页、引用校验与历史查看服务；重启后从整包恢复，点名状态与轮次计数不丢。草稿与评审在每次写事务内投影到 `draft_revisions` / `review_results`。
3. **编排拒绝不是 HTTP 错误。** `decision.ok is False` 返回 200 + decision 信封（前端据此渲染阻塞原因与可用操作）；只有入参非法、版本冲突、幂等冲突、存储繁忙才走 4xx/5xx。

签收门禁由 `spec_handoff.sign_off` 判定（纯读、不改状态），拒绝时同样返回 200 + `decision.ok=false`，`result.findings` 给出 `code/path/message`，前端可定位到具体条目；**门禁在引擎推进状态之前执行**，所以被拒绝的请求不会留下半签收的会话。

## 错误码

404 `NOT_FOUND`、409 `REVISION_CONFLICT` / `IDEMPOTENCY_CONFLICT`、413 `PAYLOAD_TOO_LARGE`（1 MiB，ASGI 层拦截）、422 `VALIDATION_FAILED`、503 `STORAGE_BUSY`（SQLite 写锁超时）。

信封固定为 `{"error": {code, message, issues[], request_id}}`，`request_id` 缺省时自动生成。

## 测试

```bash
python -m unittest discover -s backend/tests -v
```

测试使用编排内核、SQLite 和 FastAPI TestClient。仓库根目录下的 `tests/test_discussion_agent_execution.py`、`tests/test_discussion_activity.py` 与 `tests/test_discussion_stress.py` 分别覆盖自动执行、活动记录和并发。

| 文件 | 覆盖 |
| --- | --- |
| `test_acceptance.py` | README 成员 3 的三条验收：重启后续读、同一写入重试幂等、跨会话引用拒绝 |
| `test_api.py` | 主要讨论路由、错误信封、幂等键强制、1 MiB 上限、`limit` 20/100 |
| `test_repository.py` | 事务、`seq` 镜像、CAS 冲突、`after_seq` 分页、换连接后重启往返 |
| `test_codec.py` | tuple/set/枚举键还原、未知字段保留、`codec_version` 信封 |
| `test_service.py` | 协调服务：幂等 → 读状态 → 调引擎 → 单事务落库 |
| `test_engine_contract.py` | 引擎行为前提：`last_seq` 从 1 起、枚举小写、创建会话进入待开题状态 |

## 消息读取约定

SSE 事件提示会话已更新，客户端随后重读会话快照并按 `seq` 增量分页，断连时使用轮询。消息可包含 `plain_summary`、澄清问题与回答、`replaces_answer_seq`、验证说明以及整合字段。正文、来源序号和问题状态在三种阅读模式中共用；界面的折叠、中文标签和引用跳转属于[前端展示](../../frontend/README.md)。
