# Design Room · 多 Agent 需求讨论工作台

这是 FlowStudio 的上游需求工作台。用户提交项目想法后，主持人先发布可讨论的工作草稿。用户可修改草稿，也可启动专业讨论并形成候选规格。独立评审检查需求依据与验收条件，用户审阅并签收满足交付条件的版本，生成可直接导入 FlowStudio 的结构化设计规格。

## 从想法到设计规格

1. 主持人依据项目想法生成工作草稿，登记目标、模块、流程与暂定边界。缺少影响工作草稿的关键事实时，先请用户澄清。
2. 用户点击「开始完善」后，产品经理评估范围、价值与成本，用户体验设计师梳理场景与交互，技术架构师核对可行性，三者并行发言。质疑者引用具体消息提出反例，由被点名角色回应；核对后无新增异议可直接进入整合。
3. 主持人将共识、分歧和风险落实到工作草稿，再冻结带版本的候选规格。每条需求可追溯到对应发言。
4. 独立评审给出通过、退回修订或需要补充的结论。修订保留需求 ID，并将新版本重新送审。
5. 用户可退回修订，或在当前冻结稿满足签收门禁时签收并导出 UTF-8 JSON。

新建会话先由主持人处理。进入专业讨论后，由六种角色按当前议题分工。主持人的调度、整合和成稿任务分别校验；已有会话保留历史消息作者、来源编号和已派发任务。

## 状态机与子系统循环

### 会话主线

工作草稿和冻结候选稿各有版本历史。默认的「工作草稿已就绪」是讨论阶段内的等待状态，用户点击「开始完善」后才开始专业轮次。

```mermaid
stateDiagram-v2
    [*] --> Clarifying
    state "澄清 clarifying" as Clarifying
    state "讨论 discussing" as Discussing
    state "独立评审 reviewing" as Reviewing
    state "待签收决定 awaiting_confirmation" as Confirm
    state "已签收 completed" as Completed
    Clarifying --> Discussing: 发布工作草稿或确认议题
    Discussing --> Clarifying: 需要用户补充关键事实
    Discussing --> Reviewing: 冻结候选规格
    Reviewing --> Clarifying: 评审需要输入
    Reviewing --> Confirm: 评审结论可交用户处理
    Confirm --> Discussing: 退回定向修订
    Confirm --> Clarifying: 用户补充实质输入
    Confirm --> Reviewing: 应用候选规格补丁
    Confirm --> Completed: 用户确认且签收门禁通过
    Completed --> Discussing: 重新打开已签收规格
    Completed --> Reviewing: 应用候选规格补丁
```

澄清、讨论、评审和待确认阶段可暂停，恢复时返回原阶段。取消后结束当前会话执行。重开签收稿会保留原签收记录。 [合法状态迁移](discussion_orchestration/state_machine.py) · [讨论编排](discussion_orchestration/README.md)

### 初稿生成与恢复

```mermaid
flowchart LR
    Input["当前输入及可信证据"] --> Host["Host 单次结构化生成"]
    Input -->|显式需求规模或模型上下文需要| Sections["章节或分片生成"]
    Host --> Gate{"工作草稿发布检查"}
    Gate -->|可修复格式错误| Retry["带诊断整稿重试一次"]
    Retry --> Gate
    Gate -->|仍异常或截断| Sections
    Sections --> Checkpoint["保存已通过的章节"]
    Checkpoint -->|组装完成| Gate
    Checkpoint -->|达到预算或故障| Pause["暂停并保留检查点"]
    Pause -->|用户继续且额度允许| Sections
    Gate -->|通过| Preview["发布草稿并等待用户操作"]
    Host -->|核心目标或边界不明| Ask["请求必要澄清"]
    Ask --> Input
```

检查点绑定会话、任务和输入快照。重启后复用已通过的章节，旧输入的结果不能覆盖当前版本。 [初稿策略与实测](docs/reports/minimal-viable-draft.md)

### 专业讨论与评审收敛

```mermaid
flowchart LR
    Begin["用户开始完善"] --> Speak["专业角色按议题并行发言"]
    Speak --> Challenge["质疑者核查证据与反例"]
    Challenge --> Choice{"主持人选择下一步"}
    Choice -->|存在事实问题| Reply["点名回应或向用户澄清"]
    Choice -->|存在方案取舍| Score["专业角色独立打分"]
    Reply --> Choice
    Score --> Choice
    Choice -->|进入下一议题| Speak
    Choice -->|具备成稿条件| Candidate["冻结候选规格"]
    Candidate --> Review["独立评审"]
    Review -->|必要整改与用户决定| Reply
    Review -->|需要用户补充| Facts["补充输入并重建有效上下文"]
    Facts --> Speak
    Review -->|满足签收条件| Receipt["用户签收并导出 JSON"]
```

执行失败、预算耗尽和无进展会保留诊断及可恢复状态。候选规格经修改后，新的独立评审绑定新版本。 [收敛与停止条件](discussion_orchestration/README.md) · [签收与导出](spec_handoff/README.md)

### 变更、缺口与补丁

```mermaid
flowchart LR
    Source["需求变更、评审意见或已选完善建议"] --> Proposal["ChangeRequest 绑定基线与来源"]
    Proposal --> Impact["ImpactReport 分析范围与影响对象"]
    Impact -->|有待确认事实| Answer["用户补充或调整范围"]
    Answer --> Impact
    Impact -->|计划可确认| ConfirmPlan["用户确认执行计划"]
    ConfirmPlan -->|局部或跨模块| Work["增量执行与任务进度"]
    ConfirmPlan -->|全局| Full["用户确认后进入整轮讨论"]
    Work --> Patch["SpecPatch 差异与冲突预览"]
    Patch -->|修订补丁后重新校验| Patch
    Patch -->|应用通过| Version["发布新草稿或新候选规格"]
    Version --> Recheck["复查缺口，候选规格重新送审"]
    Recheck -->|仍有缺口且用户再次选择| Proposal
```

分析、任务和预览是可追溯的中间结果。补丁应用时重新核对草稿版本、正文哈希、授权范围和质量门禁。缺口可暂缓或重开，只有有效的复查结果才会关闭缺口。 [变更与执行 API](backend/discussions/README.md) · [缺口分析](docs/reports/stage05-spec-gaps.md) · [工作台交互](docs/reports/stage06-workspace.md)

## 工作台与模块

左栏提供新建、搜索、最近会话、协作团队和设置。讨论标题优先显示当前草稿的产品名。讨论区支持按角色查看摘要、完整发言、问题处理记录和消息引用，并提供简洁、标准、详细三种阅读模式。统一输入框支持提问、分析与修改需求。右侧可切换工作草稿与共识规格，查看历史版本、需求差异、评审和专注审阅。

| 部分 | 文档 |
| --- | --- |
| 前端工作台 | [界面、阅读模式与本地开发](frontend/README.md) |
| 讨论编排 | [状态机、议题与问题收敛](discussion_orchestration/README.md) |
| Agent 角色 | [表达规范、输出契约与模型接入](backend/roles/README.md) |
| 初稿与增量更新 | [草稿结构、章节恢复与发布门禁](backend/initial_drafts/README.md) |
| 后端 API 与存储 | [路由、增量同步与持久化](backend/discussions/README.md) |
| 规格交付 | [签收门禁、JSON 导出与 API 适配](spec_handoff/README.md) |
| 集成测试与演示 | [回归命令与会议室演示](tests/README.md) |

## FlowStudio 交接

候选稿的「设计包」视图提供按需读取的模块索引、业务流程、设计决策、风险与评审。打开模块可查看需求、验收和来源，也可基于当前稿发起专题讨论或提交局部变更提案。工作草稿的模块视图同样支持这些操作。

用户签收时，服务端在同一事务内冻结 Project Design Package，保留版本、结构化模块、需求范围、评审和来源。新签收版本支持下载包含 JSON、Markdown、模块文件与完整性清单的 ZIP。原有导出继续提供 `DesignSpecContent 1.0`，适用于现有导入与历史签收版本。工程检查通过后，可生成扩展工程交接包。

集成应用按项目登记 `SpecRevision`。规划侧可读取完整 v1.0 正文，也可使用 `planning-input?summary=true` 获取全局摘要和模块索引，再按模块读取细节。[规格 Schema](tech/artifacts/schema/design-spec.schema.json) · [设计包与接口](architecture/PROJECT_DESIGN_PACKAGE.md) · [实施与验收报告](docs/reports/collaborative-design-workspace-upgrade.md)

## 运行本地原型

需要 Python 3.11+ 和 Node.js 22.12+。在仓库根目录打开 PowerShell，执行以下命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

打开 [本地工作台](http://127.0.0.1:8000/)，输入项目想法并创建讨论。工作台通过 `/api/v1` 读取会话和新增消息，支持回复、补充关键信息、查看草稿与评审，以及签收当前版本。会话保存在 `backend/.data/discussions.sqlite3`，同一浏览器刷新可恢复最近打开的讨论。左侧「最近会话」可打开当前本地数据库里的其他会话，规格版本按钮可按需加载旧版正文、评审和评分。

正式讨论默认使用模拟 Agent。主持人先生成可讨论的工作草稿，用户可以修改或选择「开始完善」。开始完善后，专业角色参与讨论，主持人整合候选规格并交独立评审。需要补充或签收时，由用户决定。`DISCUSSION_AGENT_MODE=off` 可切换为手动联调。工作台可比较本次打开期间加载过的草稿版本。

签收后，在「共识规格」选择已签收的当前版本，点击「导出签收 JSON」。在 FlowStudio 点击「导入规格 JSON」，直接选择下载的 `design-spec.json`。重新打开已签收的讨论也可以再次下载同一份正文。

在共识规格侧栏选择可导出的未签收候选版本后，可以使用「导出预览 JSON」。草稿中的 `source_seqs`、`covers`、`pain_points`、`risks` 等追溯字段会在导出时剔除，得到的就是可导入正文。

下载文件由 `spec_handoff.export` 生成：根节点就是 `DesignSpecContent` v1.0（无外层包装），UTF-8 无 BOM、2 空格缩进、LF 行尾、字段按契约顺序，写出前重跑结构校验与 1 MiB 上限。响应头 `X-Content-Hash` 与 FlowStudio `content_hash()` 同算法，可直接比对版本哈希。[讨论 API](backend/discussions/README.md)

### 使用真实模型

首次配置时，在仓库根目录复制 `.env.example` 为 `.env`，然后在 `.env` 的 `DEEPSEEK_API_KEY=` 后填入你的密钥。Git 会忽略 `.env` 文件。

```powershell
Copy-Item .env.example .env
```

从仓库根目录运行以下命令。若后端已经启动，重启后才会读取修改过的配置。

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --env-file .env --host 127.0.0.1 --port 8002
```

打开 [真实模型工作台](http://127.0.0.1:8002/)。执行中的请求会与会话状态一同保存。服务重启后，同一模式下尚未完成的执行会自动接续。如果上个进程异常退出，接管会等待其租约到期，最长约两分钟。模型返回失败后可点击「重试 Agent」。升级前已经停住的旧会话可用「继续执行 Agent」重新登记。

初稿暂停时可用「继续生成」从已保存的章节恢复。「执行记录」显示已完成的章节、用量和模型错误类别。整合讨论明确遇到请求大小或上下文限制时，会精简可选历史发言后重试一次。模型账户余额恢复后，可继续原任务。 [模型故障处理](backend/roles/README.md#模型故障处理)

真实模式通过 DeepSeek 处理项目输入、任务所需的消息和证据，部分任务还会发送草稿或待复核问题。模拟模式在本地运行。每版草稿经评审后等待人工处理。待确认的候选稿可由用户退回。签收由服务端核对当前版本、关联评审和交付门禁。签收后也可以退回继续修订，旧版本的签收回执和下载地址仍可使用。角色按问题逐条回应，阻断问题需要独立评审记录复核。遇到权衡分歧时，专业角色会独立对各方案表态，然后主持人公布加权结果。讨论详情 API 的 `usage` 字段提供已记录的调用、Token、重试和按任务分类的耗时。单个执行进程同时处理最多四场讨论，其余会话等待空位。并行调用的耗时按调用累加，旧记录可能缺少用量或耗时。

在讨论标题栏打开「更多操作」并选择「会议室演示」可使用 `/api/demo` 的固定模拟剧本。按底部操作逐阶段推进，可查看 v1 与 v2 的差异并下载签收 JSON。

| 阶段 | 验收内容 |
| --- | --- |
| 模拟讨论 | 通过会议室预约案例验证角色发言、引用质疑、独立评审退回、定向修订和刷新恢复 |
| 真实模型 | 验证角色输出校验、人工澄清、调用预算、失败恢复和成本记录 |
| 规格交接 | 签收当前版本，验证 JSON 导入，再验证 API 幂等写入和版本冲突处理 |

## 成员 2 · 运行与接入讨论角色

安装上面的后端依赖后，可直接运行校园器材借用样例。主持人读取用户原话，返回本轮议题、参与角色和消息引用。第二条命令运行角色回归测试。

```powershell
.\.venv\Scripts\python.exe -m backend.roles backend/fixtures/role-host-input.json
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

真实模式从服务端环境变量 `DEEPSEEK_API_KEY` 和 `DISCUSSION_MODEL` 读取凭据与模型名。将两个变量配置在当前终端后，执行以下命令。返回的 JSON 包含模式、模型名、任务快照摘要、输出和逐次调用记录。退出码 0 表示成功，1 表示角色执行失败，2 表示输入或配置有误。

```powershell
.\.venv\Scripts\python.exe -m backend.roles backend/fixtures/role-host-input.json --mode real --timeout 45 --call-limit 2
```

编排端为每个会话创建一个 `RoleRunner`，在同一个事件循环中复用它。主持人、三个专业角色、质疑者和独立评审共用以下接口。会话预算按实际尝试扣减，命令行每次启动是独立运行。

```python
from backend.roles.contracts import RoleRequest
from backend.roles.runner import RoleRunner
from backend.roles.simulation import SimulationProvider

async def run_session_tasks(session_id, snapshots):
    runner = RoleRunner(session_id, SimulationProvider(), mode="simulation", call_limit=32)
    results = []
    for snapshot in snapshots:
        result = await runner.run(RoleRequest.model_validate(snapshot))
        results.append(result)
        if result.error:
            break
    return results
```

| 接入方 | 调用约定 |
| --- | --- |
| 成员 1 · 编排 | 分配任务 ID、输入版本、可点名角色和本轮可见消息；送审时提供冻结稿及其依据。根据 `result.output` 决定是否推进。相同任务与快照重复派发会返回已有结果；同一 ID 换用新快照返回 `task_snapshot_conflict`。 |
| 成员 3 · 存储 | 保存任务、快照引用、结果和 `attempts`。每次尝试带序号、耗时、错误类别、诊断及服务端报告的 token 用量。缺失用量记为 `null`。运行器的去重和调用计数仅在当前进程内有效，跨重启的预算与历史由持久化层恢复。 |
| 成员 5 · 规格交接 | 主持人成稿任务输出 `content`、按需求 ID 索引的 `source_map` 和需求变更说明；独立评审返回冻结稿 ID、结论与问题处理记录。签收时由上层校验当前版本和用户确认。 |

限流、超时和临时服务故障最多重试一次。格式异常返回 `invalid_output` 和诊断。工作台的角色执行器每批最多调用 32 次，讨论仍需推进时自动开启下一批。模拟模式使用确定性示例规则，用量为零。真实服务的用量按每次响应记录。[角色输入输出契约](backend/roles/contracts.py) · [样例输入](backend/fixtures/role-host-input.json)

每个角色都能看到本次任务可引用的消息编号。引用越界时，工作台显示字段和无效编号；角色可带着诊断重新生成一次，与传输重试合计最多两次调用。

用户补充后，新草稿保留父版本。独立评审从父稿的评审记录读取待复核问题，逐项给出处理结果。旧会话的 v2 如果缺少父版本，点击「重试 Agent」时会从同一会话的 v1 恢复问题清单。评审仍会拒绝关闭未登记的问题；通过校验后，按实际结论进入修订、用户补充或签收。

## 六人开发分工

| 负责人 | 开发范围与交付物 | 验收标准 |
| --- | --- | --- |
| 成员 1 · 讨论编排 | 实现会话状态机、议题调度、首轮并行、质疑与点名回应、人工澄清和定向修订。负责校验阶段迁移和轮次上限 | 必需发言和质疑齐备后才可成稿。评审退回只调度相关角色，旧输入版本的结果无法推进当前会话 |
| 成员 2 · Agent 角色与模型 | 实现主持人、专业角色、质疑者及独立评审的角色指令、上下文和结构化输出契约。提供模拟与真实模型适配、超时重试和用量采集 | 同一角色接口可切换模拟与真实模型。格式错误和超时可诊断，调用上限生效，用量可追踪 |
| 成员 3 · 后端 API 与持久化 | 实现 FastAPI 讨论接口和 SQLite 持久化，保存会话、消息、调用尝试、草稿与评审历史。负责消息序号、增量分页、事务和版本冲突处理 | 刷新或重启后可续读消息及查看历史。同一写入重试可幂等处理，跨会话引用会被拒绝 |
| 成员 4 · 前端讨论工作台 | 实现 React 群聊、消息引用跳转、角色进度、人工决策卡、共识稿侧栏和评审差异视图，接入增量轮询 | 用户能定位需求来源、补充信息、查看 v1/v2 差异，并在当前版本满足签收门禁后签收 |
| 成员 5 · 规格校验与 FlowStudio 交接 | 实现草稿到 `DesignSpecContent` v1.0 的转换，负责需求 ID、来源覆盖、验收条件和签收校验。交付 JSON 导出及后续规格版本 API 适配 | 当前冻结稿须有同版本可签收的评审结论，并通过阻断项及交付校验。签收后的 JSON 可用 FlowStudio 现有入口导入 |
| 成员 6 · 集成测试与本地演示 | 实现可重复的会议室预约演示数据和端到端测试，覆盖定向修订、人工补充、刷新恢复、超时与自动切换执行批次。提供 Windows 本地启动和演示说明 | 从项目想法到评审退回、修订通过、签收与导入可完整复现，关键失败路径有回归用例 |

联调先统一角色输出、会话状态、消息接口及规格契约，再用模拟 Agent 跑通会议室预约案例。随后接入真实模型，并用 FlowStudio 实际导入结果验证交付。

## 设计文档

- [多 Agent 讨论与设计规格生成](FLOWSTUDIO_DESIGN_INPUT.md)
- [FlowStudio v3.1 基线](BASELINE.md)
- [设计规格模型](architecture/DESIGN_SPEC_MODEL.md)
- [FlowStudio REST API](architecture/API_SPECIFICATION.md)
- [讨论编排内核](discussion_orchestration/README.md)
- [规格校验与 FlowStudio 交接](spec_handoff/README.md)
