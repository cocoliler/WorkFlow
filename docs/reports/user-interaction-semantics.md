# 阶段 5.1 多 Agent 用户交互语义

讨论输入默认是提问。查询直接读取现有会话状态，指定分析沿用现有专业任务，只有显式需求变更走输入版本升级。澄清表单、独立评审、退回修订和签收继续使用各自的入口。

## 源码审计

| 旧行为或原有机制 | 源码 |
| --- | --- |
| 输入框默认勾选更新需求。普通回复沿用勾选状态。关闭后消息作为非实质备注保存，没有生成答案的任务。待签收时输入框也可能默认切入退回修订。 | [输入框](../../frontend/src/Workbench.tsx#L806) · [旧 messages 路由](../../backend/discussions/routes.py#L325) · [消息契约](../../backend/discussions/schemas.py#L44) |
| `note_user_input()` 对实质输入增加 `input_version`、更新 `snapshot_ref`、迁移旧任务、归档工作稿并重开 Host 议程。 | [引擎](../../discussion_orchestration/engine.py#L93) · [应用层](../../backend/discussions/application.py#L318) |
| `request_analysis()` 使用 `focus_seq` 记录任务对应的用户消息，`reply_to_seq` 记录引用或答案关系，`working_draft_id` 锁定工作稿版本。原入口只在 Host 调度点或待签收且没有任务时可用。 | [分析派发](../../discussion_orchestration/engine.py#L529) · [消息和任务模型](../../discussion_orchestration/models.py) · [Agent 执行](../../backend/discussions/agent_execution.py#L276) |
| 读接口已经可以获知状态、消息、草稿和评审。消息正文已有预览、详情和引用跳转；定向路由与工作稿选择分别解决事实问题派发和专业上下文投影。 | [读接口](../../backend/discussions/routes.py) · [消息正文](../../frontend/src/DiscussionMessageText.tsx) · [议题路由](../../backend/discussions/routing.py#L19) · [工作稿投影](../../backend/initial_drafts/collaboration.py#L112) |

## 操作语义与流程

| 操作 | 本阶段流程 | 对业务状态的影响 |
| --- | --- | --- |
| 查询 | 点击「查看进度」读取当前状态，规格侧栏和消息继续可查。 | 零模型调用，零需求版本更新。 |
| 提问、回复 | 发送问题和可选引用。引用专业发言时优先由该角色回答，无对应专业角色时由产品经理回答。答案回复提问，并保留引用。 | 写入问答消息。当前草稿、需求版本、已有评审和正在执行的任务继续有效。 |
| 定向分析 | 选择专业角色后提交。沿用现有 `request_analysis()`，可关联议题、消息和当前工作稿或候选稿。 | 回答可以提供建议。正式草稿和独立评审记录不能通过该任务更新。 |
| 修改需求 | 同一输入框明确选择修改需求，再选择局部或全局。提交前显示在途任务失效与重新出稿的影响。 | 两类变更都会升级输入版本和重建当前快照。局部／全局作为语义保留在消息与审计记录。 |
| 澄清回答、用户决策、执行控制 | 沿用澄清表单、退回、签收、暂停、恢复和取消。评审区显式打开共享输入框的正式修订入口。 | 各用既有校验和状态转换。 |
| 协作指导 | 定义为在后续派发时改变工作重点，并绑定当前运行。 | 作为后续接口边界，本阶段尚未开放。 |

普通问题在待主持人调度、待签收以及专业发言、质疑或回应阶段可提交，一次接收一个问答或分析任务。后者可以和已派发任务共存，当前阶段在问答结束或取消后继续推进。Host 出稿、整合、评分、独立评审、暂停和已结束会话的提问限制以按钮状态及服务端错误反馈体现。未启用自动 Agent 时返回明确错误。

## 交互契约

写入使用 `POST /api/v1/discussions/{session_id}/interactions`。路径提供会话 ID，既有 UUID `Idempotency-Key` 即交互 ID。内容相同且使用同一键时返回原回应，内容改变且复用原键按现有冲突规则拒绝。网络结果不确定时工作台保留原请求和键。查询复用 `GET /discussions/{session_id}` 等读接口。

| 字段 | 规则 |
| --- | --- |
| `interaction_type` | `question`、`directed_analysis`、`requirement_change`。 |
| `content` | 1–8000 字符，去除首尾空白后必须有内容。 |
| `target_role` | 仅指定分析可用，且必须是支持的专业角色。 |
| `target_message_seq` | 可选。必须属于当前讨论。支持针对历史发言提问，答案需区分旧版本适用范围。 |
| `target_topic_id`、`target_draft_id` | 问答和分析可选。议题必须属于当前议程，草稿必须是当前有效的工作稿或候选稿。 |
| `expected_input_version`、`expected_state_version` | 必填正整数。读取当前状态后校验，并通过原仓储版本比较原子提交。 |
| `change_scope` | 需求变更可选 `local` 或 `global`，默认 `global`。 |
| `actor_id` | 可选扩展字段。本阶段不作为身份或权限凭据。 |

问答、分析及需求变更的类型和交互 ID 随消息持久化。问答及分析为非实质输入，排除于后续需求和正常讨论的证据上下文。用户可以主动引用其内容发起后续提问或需求变更。运行器从任务快照取证、校验允许引用，再保存回答。旧版本任务仍按原快照与版本规则拒绝回写。旧 `/messages` 与 `/actions` 请求保持兼容。

## 公开参考

- Codex App Server 将 `turn/start`、`turn/steer` 和 `turn/interrupt` 作为独立操作。运行中指导要求匹配 `expectedTurnId`。本项目借用显式操作与版本绑定；运行中指导的独立派发留到后续。 [协议](https://developers.openai.com/codex/app-server) · [公开测试](https://github.com/openai/codex/blob/065e18b04021008e2e7d504db8dc50275f589f73/codex-rs/app-server/tests/suite/v2/turn_steer.rs)
- Claude Code 的 Plan 模式可以调查并提出计划，执行权限通过单独模式管理。这支持用明确模式表达用户意图和操作边界。 [官方文档](https://code.claude.com/docs/en/how-claude-code-works)
- AutoGen 区分运行中通过 `UserProxyAgent` 获取反馈，以及团队运行结束后提交新输入。运行内的人类反馈需要控制阻塞时间。 [官方教程](https://microsoft.github.io/autogen/stable/user-guide/agentchat-user-guide/tutorial/human-in-the-loop.html)
- LangGraph 的 `interrupt()` 与 `Command(resume=...)` 使用持久化上下文恢复指定中断。Microsoft Agent Framework 的请求响应和 handoff 将输入关联到原请求或发起者。这里延用澄清表单与原问题关联，避免将其他消息误认为恢复信号。 [LangGraph](https://docs.langchain.com/oss/python/langgraph/interrupts) · [Microsoft 人工介入](https://learn.microsoft.com/en-us/agent-framework/workflows/human-in-the-loop) · [Microsoft Handoff](https://learn.microsoft.com/en-us/agent-framework/workflows/orchestrations/handoff)

## 修改文件

- 前端 [Workbench.tsx](../../frontend/src/Workbench.tsx)、[discussions.ts](../../frontend/src/discussions.ts)、[discussionTimeline.ts](../../frontend/src/discussionTimeline.ts)、[workbench.css](../../frontend/src/workbench.css)。
- API 与投影 [routes.py](../../backend/discussions/routes.py)、[schemas.py](../../backend/discussions/schemas.py)、[application.py](../../backend/discussions/application.py)、[codec.py](../../backend/discussions/codec.py)。
- 编排与执行 [engine.py](../../discussion_orchestration/engine.py)、[models.py](../../discussion_orchestration/models.py)、[agent_execution.py](../../backend/discussions/agent_execution.py)。
- 模型 [contracts.py](../../backend/roles/contracts.py)、[prompt_builder.py](../../backend/roles/prompt_builder.py)、[simulation.py](../../backend/roles/simulation.py)。
- 测试 [test_user_interactions.py](../../tests/test_user_interactions.py)、[test_discussion_agent_execution.py](../../tests/test_discussion_agent_execution.py)、[test_acceptance.py](../../backend/tests/test_acceptance.py)、[test_prompt_telemetry.py](../../tests/test_prompt_telemetry.py)、[discussionTimeline.test.mjs](../../frontend/tests/discussionTimeline.test.mjs)。

## 验证

```powershell
$env:DISCUSSION_AGENT_MODE = 'simulation'
.venv/Scripts/python.exe -m unittest discover -s tests
.venv/Scripts/python.exe -m unittest discover -s backend/tests
.venv/Scripts/python.exe -m unittest discover -s spec_handoff/tests
node --test frontend/tests/discussionTimeline.test.mjs
npm --prefix frontend run build
git diff --check
```

测试通过 157 项主测试、82 项后端测试、53 项规格交付测试、7 项前端测试。生产构建和差异格式检查通过。专项覆盖零调用查询、模型答复回写、引用、幂等重放、并行期间保留任务、指定分析保护冻结草稿及评审、需求版本升级、旧结果拦截与非法状态。DeepSeek 客户端的请求结构和答复回写通过 MockTransport 验证。没有外部模型调用，真实模型回答质量仍待验证。

## 已知限制和后续边界

- 单个问答或分析占用现有角色执行资源。问答失败时可以重试或取消，阶段间推进可能等待这次操作。
- 局部修改和全局变更均做会话级快照重建。定点失效、稳定约束 ID 的显式替换和互相矛盾的硬约束治理留待后续；本阶段沿用当前确定性约束提取器。
- 普通问题只查看当前有效草稿的角色投影或候选稿片段。历史草稿仍可浏览；专项历史范围对比、运行中协作指导、多条并行问答和组织身份规则是后续扩展边界。
