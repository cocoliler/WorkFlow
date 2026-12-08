# WorkFlow R2 原生执行内核质量优化

## 基线与边界

审计日期 2026-12-08。`integration/r2` 从 R1 本地提交 `ae02d92` 建立，R0 合并提交为 `459ab37`。审计读取了 R0、R1 报告、执行与观测实现、SQLite schema 和迁移，并以 R1 的现有测试重跑建立基线。启动任务前工作区干净。

R1 已确定 Engineering Plan Package 是服务端绑定来源。R2 保留绑定 API、内部 `execution-ir/v1`、工具集、模型与委派配置、审批、交付和现有并发上限。两阶段事务模型仍然成立，工具的真实文件操作发生在 SQLite 写事务之外，只有通过验证的证据才能与运行状态一起登记。

## R1 实际执行结构

```mermaid
flowchart LR
  P[Engineering Plan Package] --> B[ExecutionService 绑定与入队]
  B --> W[ExecutionService Worker 和恢复]
  W --> G[Graph Runner]
  G --> N[ExecutionService 节点尝试]
  N --> A[原生 Agent Loop 和委派]
  A --> T[受控工具和静态验证]
  T --> F[运行及尝试工作区]
  F --> N
  N --> J[(SQLite 状态、事件、证据)]
  J --> O[Execution SSE 与 Observation Projection]
  J --> D[交付清单及验收]
```

| 已确认问题 | 代码证据与影响 |
| --- | --- |
| Run 更新缺少旧态条件 | 原 `journal.update_run` 按 Run ID 更新。迟到的更新或非法目标状态可覆盖已经提交的状态，同时推进事件序号。 |
| 工作领取和停止信号登记有间隙 | 原 `_process_next` 领取后才登记内存停止信号，恢复又处理 `RUNNING` 与 `PAUSING`。重复 Worker 调用可能把正在执行的 Run 当成待恢复任务。 |
| 尝试与产物写入的边界分散 | 原 `_finish_node` 重验规格和取消意图，未核对当前节点与尝试是否仍可提交。已完成节点的恢复按已存在的文件核对摘要，缺少期望端口的完整性核对。 |
| 依赖环与重复持久化 | `controls` 调用 `journal`，后者通过局部导入反向读取审批、清理指令和读取重试策略。`service.py` 也分别实现输入复制和历史产物读取的路径与摘要校验。 |
| 异常收据和委派清理 | 非预期模型异常绕过旧的模型失败收据，未能确认的宿主工具异常没有结束诊断。委派清理异常可覆盖父任务的原始失败。子上下文沿用了父任务约束，但也携带未授予的上游产物合同元数据。 |
| 投影对账过窄 | 旧证据接口的 `replay_matches_snapshot` 仅比较 Run 状态。原生 SSE 与本地观测未共用可检测账本缺页及信封不符的读取边界。 |

## 开源源码研究

| 项目与文件 | 观察及在 WorkFlow 的取舍 |
| --- | --- |
| Codex `core/src/tasks/regular.rs`、`core/src/session/turn.rs` | 会话回合派生取消信号，采样与工具运行职责分开。错误、预算耗尽或中断会结束当前回合。WorkFlow 保留原工具循环，在模型、工具与尝试提交处检查当前状态。未引入 Codex 会话协议、执行器或工具路由。 [常规任务源码](https://github.com/openai/codex/blob/main/codex-rs/core/src/tasks/regular.rs) · [回合源码](https://github.com/openai/codex/blob/main/codex-rs/core/src/session/turn.rs) |
| OpenHands `0.58.0` 的 `controller/agent_controller.py` 与 SDK `local_conversation.py` | 控制器使用 Action 和 Observation 驱动步骤，挂起动作的回执需关联原动作。SDK 在状态锁下登记暂停并在安全步之间生效。R2 将领取、取消信号登记和状态转换设为明确边界，继续使用 SQLite 账本与现有隔离目录。 [控制器源码](https://github.com/OpenHands/OpenHands/blob/0.58.0/openhands/controller/agent_controller.py) · [SDK 本地会话源码](https://github.com/OpenHands/software-agent-sdk/blob/main/openhands-sdk/openhands/sdk/conversation/impl/local_conversation.py) · [会话架构](https://github.com/OpenHands/docs/blob/main/sdk/arch/conversation.mdx) |
| pi-mono `packages/agent/src/agent-loop.ts` | 将工具查找、参数校验和取消检查放在准备边界，工具动作与结果事件分开。WorkFlow 复用现有宿主工具注册、按次预算与结果回执，并阻断同一已拒绝的授权请求。未采用 pi 的可插拔工具钩子和并行工具批次。 [Agent Loop 源码](https://github.com/earendil-works/pi/blob/main/packages/agent/src/agent-loop.ts) |
| OpenCode `v1.14.39` 的 `session/processor.ts` | 流式会话分别处理文本、工具调用和工具结果，清理阶段处理未结算的调用，错误有单独的重试策略。R2 区分模型和工具回执，同时保留未知副作用的人工核对。未引入其事件双写和模型流自动重试。 [会话 Processor 源码](https://github.com/anomalyco/opencode/blob/v1.14.39/packages/opencode/src/session/processor.ts) |
| Temporal `service/history/workflow/mutable_state_impl.go` | `CloseTransactionAsMutation` 同时返回带版本条件的状态变更与事件批次。R2 保留单 SQLite 事务，并要求状态写入匹配旧态。未采用分布式服务、确定性重放框架或外部任务队列。 [状态源码](https://github.com/temporalio/temporal/blob/main/service/history/workflow/mutable_state_impl.go) · [事件历史文档](https://docs.temporal.io/workflow-execution/event) |
| LangGraph `pregel/_runner.py` | Runner 汇集并发任务结果，按任务身份提交成功、错误和中断写入给检查点。R2 继续以持久化的任务尝试、工件和控制门禁恢复，下游只消费匹配冻结端口的已登记产物。未引入 super-step、channel 或另一个 checkpoint 后端。 [Runner 源码](https://github.com/langchain-ai/langgraph/blob/main/libs/langgraph/langgraph/pregel/_runner.py) · [持久化文档](https://docs.langchain.com/oss/python/langgraph/persistence) |

## R2 实际执行结构

```mermaid
flowchart LR
  P[冻结交付包和执行绑定] --> S[ExecutionService 协调入口]
  S --> C[Worker 领取与控制信号]
  C --> G[Graph Runner 依赖与并发]
  G --> N[节点尝试和 Agent Loop]
  N --> T[模型、受控工具与子会话]
  T --> E[Evidence 核验、复制和恢复]
  E --> N
  C --> J[(Journal 条件状态写入与事件)]
  N --> J
  J --> E
  J --> R[可信事件读取]
  R --> O[Execution SSE 与 Observation 对账]
  E --> D[交付与历史产物读取]
```

- `ExecutionService` 保留应用层门面。Worker 读取队列、登记租约并在同一控制锁内安装停止信号。独立的调度互斥覆盖整个运行，节点级并发仍由现有 Graph Runner 管理。
- `journal` 集中持久化状态转换、节点快照、审批收据、终态清理及事件序号。`controls` 校验请求、审批主题和指导作用域，调用账本写入，消除了两者反向导入。
- `evidence.py` 复用既有 `_Workspace` 规则，统一验证产物路径、大小和摘要。当前尝试在入库前重新通过状态和取消检查。Git 仓库验证与隔离策略保留原实现。
- Scheduler 继续按控制边、阶段、评审结果和产物输入推进。阶段等待前面已激活的工作，未选择分支保持跳过语义。普通汇合、任选汇合、评审修复后旧产物阻断和双节点并发沿用 S4 规则。

## 状态转换规范

| 对象与当前状态 | 目标、触发与前置条件 | 持久化事实或非法处理 |
| --- | --- | --- |
| Run `QUEUED` | 工作领取到 `RUNNING`，先校验绑定及最新冻结版本。排队暂停到 `PAUSED`。无法绑定到 `FAILED`。取消或部分旧启动恢复到 `INTERRUPTED`。 | 领取登记租约。相同事务维护状态、控制版本与对应 `run.*` 事件。 |
| Run `RUNNING` | 请求暂停到 `PAUSING`。等待审批到 `WAITING_USER`，审批已解决或安全恢复可重排。图完整、证据验证及没有取消时到 `SUCCEEDED`。执行失败或取消到终态。 | 旧态条件不匹配返回 `RUN_STATE_INVALID`。迟到模型响应无法绕过尝试或取消校验。 |
| Run `PAUSING` | 在途节点停在提交边界后进入 `PAUSED`，可因失败或取消结束。 | 保留已提交产物，暂停期间停止领取后续节点。暂停不强杀当前不可安全中断的操作。 |
| Run `WAITING_USER`、`PAUSED` | 审批解析后重新排队。等待时可暂停。暂停恢复必须经过 `run.resumed` 和冻结版本验证。取消直接中断空闲运行。 | 审批以冻结输入主题摘要去重，控制命令保留现有幂等键与控制版本检查。 |
| Run `SUCCEEDED`、`FAILED`、`INTERRUPTED` | 成功不可重新开启。失败或中断只能按现有规则经 `run.retry_requested` 重新排队。 | 需要显式工作流、未取消、可重试错误且额度未满。出现未知工具意图时要求人工核对。 |
| Task `PENDING`、`RUNNING` | 待调度可以领取、阻塞或跳过。正在执行只能由当前尝试提交成功或失败。 | `WAITING_APPROVAL`、`SKIPPED` 沿用现有投影。节点状态和事件共用写事务，重复领取被拒绝。 |
| Attempt `RUNNING` | 当前 Run 与节点的尝试可以成功、失败或中断。重试为新尝试 ID。 | 已完成尝试与旧证据保留。旧尝试活动不能作为新一轮的工具或产物收据。 |
| Delegation `QUEUED`、`RUNNING` | 接受任务后启动，结束时成功、失败、取消或中断。完成与采用文件分别检查子会话作用域、摘要及父级权限。 | 父级终态要求没有活动子会话，清理等待子线程完成。保留原始错误。子上下文只包含授予的输入和输出元数据及必要约束。 |

## 异常和恢复策略

| 异常类别 | 处理策略 |
| --- | --- |
| 模型限流、服务不可用、超时或计费未知 | 保留分类收据和未知用量。沿用模型额度与超时设置。未知用量保留预留，避免自动重发。 |
| 模型格式、重复工具 ID、输出截断 | 不允许无效结果产生工具动作。保留原有一次受预算约束的截断恢复，其他无效响应终止当前尝试。 |
| 参数错误、权限拒绝、凭据材料 | 宿主工具拒绝未经授权的动作。委派可反馈一次已拒授权，重复相同拒绝动作终止。 |
| 工具执行失败与未知副作用 | 有可信结束回执时记录失败。宿主异常且没有可信回执时保留已登记意图与未确认诊断。重试前复核。 |
| 产物缺失、摘要不符、验收失败 | 未完整验证的工件不登记。现有修复预算用于已知验收失败。检查点工件丢失或损坏会阻断重新使用。 |
| 预算耗尽、冻结来源失效、取消 | 分别保留确定错误。过期来源需要重新绑定。请求取消后禁止新增模型和工具动作及成功登记。 |
| 内部状态不一致 | 非法转换、过期尝试或事件归属、序号不一致显式失败。观测不会把不完整账本当成已验证证据。 |

检查点只恢复已提交的任务结果。成功节点须有成功尝试，冻结 IR 期望端口必须与已登记工件完全匹配，文件须通过大小、摘要及路径校验。恢复时检查审批、评审和依赖图，重试保留已完成节点和历史尝试。未知工具影响、未入库候选工件和未结束子会话均不会被提升为成功结果。

原生 SSE 按已提交序号续读。`Last-Event-ID` 与显式游标保持原有语义，首次读取在发送响应头之前完成校验。观测在读取最新证据时，把回放的 Run、节点状态和产物登记与同一 SQLite 快照对账。历史前缀按序号读取，结果字段保留原格式。

## 文件清单

| 文件 | 修改原因 |
| --- | --- |
| `backend/execution/service.py`、`controls.py` | 保留服务门面，隔离 Worker 领取与运行协调，并将状态保护和持久化收据交给账本。 |
| `backend/execution/journal.py` | 集中状态转换、活动校验、重复收据识别、审批与终态清理，以及严格事件读取。 |
| `backend/execution/evidence.py` | 统一复制、读取与恢复既有工作区产物，验证持久化检查点。 |
| `backend/execution/real_runtime.py` | 配对模型和工具失败回执，保留原始错误，限制子会话上下文及重复授权失败。 |
| `backend/observation/native.py`、`service.py` | 共用账本读取，提高最新快照对账粒度。 |
| `tests/test_execution_sessions.py`、`test_execution_control.py`、`test_native_observation.py`、`test_real_execution_runtime.py` | 回归非法转换、重复领取、过期尝试、重复回执、意外进程退出、事件缺页、观测证据不一致及模型异常。 |

## 实际测试与前后对照

Windows，Python 3.14.6，pytest 9.2.0，Node 24.21.0。基线整轮使用 `python -B -m pytest -q -rs --tb=short tests backend/tests spec_handoff/tests observatory/prototype/tests`。最终使用同一测试文件集合并行分四组执行，各组使用独立临时数据库和缓存。

| 项目 | R1 基线 | R2 实测 |
| --- | --- | --- |
| 后端全量 | 923 通过、9 跳过，331 个子测试通过，518.66 秒 | 934 通过、9 跳过，331 个子测试通过，四组均退出 0。分组用时 143.98、254.41、163.89、120.59 秒 |
| 前端 | 46 通过，TypeScript 和生产构建通过 | 46 通过，独立 TypeScript 检查和生产构建通过 |
| 阶段回归 | 核心基线 23 项，7.57 秒 | 生命周期 23 项通过。运行时、委派和观测 75 项通过。恢复专项 48 项通过，39.68 秒。最终进程退出专项 5 项通过，21.09 秒 |
| S4.1 历史数据库 | 使用旧实现生成真实 SQLite 任务与工件 | 连续两次重启通过。绑定 JSON、事件正文及产物元数据完全一致，旧产物下载摘要匹配。SQLite `quick_check`、`foreign_key_check` 通过 |
| Python Web、Git 与显式关卡 | 现有集成用例，测试模型输入 | 最终后端全量通过，覆盖实际文件、受控检查、审批、评审退回、构建和交付 |
| 离线委派同用例 | Run 成功，1 个任务、47 条事件。463 毫秒，5 次模型调用、350 个替身报告 Token、8 次工具调用 | Run 成功，1 个任务、47 条事件。阶段回归 458 毫秒，最终并行套件 958 毫秒，均为 5 次模型调用、350 个替身报告 Token、8 次工具调用 |
| 在线 DeepSeek | R1 未运行 | 当前进程没有可用密钥，未运行 |

委派对照来自同一 `delegated` 用例的落盘事件时间与会话计数，两个样本均使用测试模型响应，保留真实工具与产物链。数字用于核对行为和记录口径。总耗时受本机负载影响，单样本不足以推断性能变化。默认跳过项涉及显式在线测试、独立 SE-lib 和可选基准。

真实子进程退出测试使用专属临时 SQLite 和工作区。五个退出位置分别为本机测试模型调用中、工具意图写入后且调用前、产物写入后且登记前、任务已提交且下游启动前，以及子会话正在调用测试模型时。未确认工具需要人工核对，未登记文件不会被接纳为证据。已提交任务在恢复后跳过，显式重试只领取未完成的节点，保留原尝试并使用新产物路径。已启动的子模型会话标为中断，缺少用量回执时保留预留额度。

R2 首轮全量发现三个评审退回回归，结果为 928 通过、3 失败、9 跳过。产物模块提取时漏保留了分支跳过写入口，已恢复该入口并校验节点待调度状态。三项失败用例单独复测全部通过，最终分组全量结果见上表。

## 阶段完成状态

| 阶段 | 状态与证据 |
| --- | --- |
| R2.1 基线和源码研究 | 已完成。重跑基线，记录调用图、六个项目实读源码与逐项取舍。 |
| R2.2 Service | 已完成。区分领取、运行协调、账本持久化与产物核验。 |
| R2.3 状态机 | 已完成。覆盖非法及陈旧 Run 变更、节点与尝试归属。保留现有 API 状态。 |
| R2.4 Scheduler | 已完成。并发上限及既有门禁保留，回归覆盖并行、汇合、审批和修复产物。新增重复领取与恢复证据检查。 |
| R2.5 Agent Loop | 已完成。保留轮次、Prompt 和工具策略，明确模型、工具失败与候选验证的记录路径。 |
| R2.6 异常及重试 | 已完成。保留原因和相关回执，区分确定失败、限额及未知副作用。 |
| R2.7 Checkpoint | 已完成。五个真实进程退出位置通过离线回归，覆盖模型、工具、登记前后及子会话。线上模型中断仍待真实服务验收。 |
| R2.8 控制信号 | 已完成。验证暂停、恢复、取消之后的迟到模型回执与重复命令。 |
| R2.9 动态委派 | 已完成。子输入作用域缩小，已有失败传播、预算和隔离回归通过。 |
| R2.10 事件和观测 | 已完成。验证回执去重、事件发现缺口、SSE 游标、投影对账和历史回放。 |
| R2.11 工作区与产物 | 已完成。保留 Git 基线，统一读取校验，验证未登记产物隔离及历史读取。 |
| R2.12 验收 | 已完成离线验收。完整后端、前端、构建、历史兼容、集成及进程退出专项均已验证。在线模型因缺少可用配置而未执行。 |

## 已知边界与 R3 建议

- 工具副作用和 SQLite 使用不同持久化介质。进程退出时不能通用地判断外部效果是否已发生。账本保留未确认意图、重试人工核对与旧尝试内容。
- 中断模型会话保留确定用量及预留。无法安全恢复未完成模型流或原委派内存上下文。既有显式流程按检查点恢复或经过授权重试。
- R3 可补全真实服务回归及延迟、可恢复中断和 Token 守恒的多样本基线，再分别评估上下文裁剪、预算分配与模型路由。维持当前安全边界和执行契约。
