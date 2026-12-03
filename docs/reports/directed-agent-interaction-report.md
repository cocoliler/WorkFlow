# 阶段 5.2 定向 Agent 交互验收

工作台支持指定角色提问、深入分析、方案比较、第二意见和主持人分派。专项在现有讨论时间线中显示，主讨论仍使用原引擎、工作稿、冻结候选和独立评审。浏览器验收使用本地模拟会话。

## 参考机制

| 项目 | 公开设计及本项目采用范围 |
| --- | --- |
| Codex | 子任务有独立执行上下文，调用者可委派、等待、发送新指令和停止，并将结果汇总回来。App Server 将运行中指导和终止作为不同操作。采用同一会话下独立任务、明确状态和结果回传。本阶段在途调用读同一快照。 [子 Agent](https://developers.openai.com/codex/concepts/multi-agents) · [固定源码](https://github.com/openai/codex/blob/065e18b04021008e2e7d504db8dc50275f589f73/codex-rs/core/src/agent/control/spawn.rs) · [运行中控制测试](https://github.com/openai/codex/blob/065e18b04021008e2e7d504db8dc50275f589f73/codex-rs/app-server/tests/suite/v2/turn_steer.rs) |
| Claude Code | 子 Agent 可配置职责、模型及工具，使用独立上下文处理专项后回传结果。采用按任务提供目标、必要依据和硬约束。Claude Code 私有调度、恢复和缓存实现缺少公开验证依据。 [官方文档](https://code.claude.com/docs/en/sub-agents) |
| AutoGen | SelectorGroupChat 支持 selector、候选过滤和模型选择。UserProxyAgent 可接收人类输入，等待反馈会阻塞当前运行。这里用确定性能力与角色范围分派单个专项，等待用户的主状态单独保存。 [Selector 源码](https://github.com/microsoft/autogen/blob/main/python/packages/autogen-agentchat/src/autogen_agentchat/teams/_group_chat/_selector_group_chat.py) · [人工反馈](https://microsoft.github.io/autogen/stable/user-guide/agentchat-user-guide/tutorial/human-in-the-loop.html) |
| AgentScope | MsgHub 将新消息分发到当前参与者，新增参与者不会收到旧广播。采用定向参与者和明确的证据投影。 [MsgHub 与可运行示例](https://doc.agentscope.io/tutorial/task_pipeline.html) |
| Slack 与 Linear | @提及和线程将沟通绑定到人和原消息。Linear 的任务委派保留原所有者，Issue 关联提供定位。采用共用输入框、原文引用、更多操作和提交主持人核对。 [Slack @提及](https://slack.com/help/articles/205240127-Use-mentions-in-Slack) · [Slack 线程](https://slack.com/help/articles/115000769927-Use-threads-to-organize-discussions) · [Linear 委派](https://linear.app/docs/assigning-issues) |

## 源码与交互变更

5.1 的 `request_analysis()` 已经支持角色、引用、快照及草稿校验。旧定向任务保存在主轮次 `session.tasks`，只能在少数状态派发。普通提问进入部分阶段时，主轮次可能等待其结果。角色选择器使用固定前端列表。新专项与主任务分别存放，在既有执行器的安全边界调度，状态由持久化的任务和实测调用记录共同投影。 [旧入口与状态核对](../reports/user-interaction-semantics.md) · [消息与执行活动基础](../agent-message-interactions.md) · [执行器](../../backend/discussions/agent_execution.py)

| 典型操作 | 5.1 行为 | 当前入口 |
| --- | --- | --- |
| 询问专业观点依据 | 选择指定分析或普通回复，等待允许派发的状态 | 「追问」预填角色与引用，输入问题并发送 |
| 架构专项 | 从固定列表选择专业角色 | 选择「深入分析」并选择架构师，输入问题并发送 |
| 活跃批次中申请专项 | 指定专业分析需等待当前任务完成 | 可直接提交，显示等待执行，批次完成后读取同一基准 |
| 第二意见 | 手动选择角色并复制引用 | 「更多」→「请求其他专家」→ 输入问题并发送，可选指定专家 |
| 专业比较 | 自由文本分析 | 「更多」→「比较方案」→ 选择角色及备选方案 → 发送 |
| 评审发现和结果转交 | 依赖普通回复或人工把结论写入修订 | 选择评审发言追问，或填写 Issue ID，再选择是否提交主持人核对 |

工作台以中文名称和英文 ID 搜索服务端角色列表。界面可以显示后续扩展角色，当前后端可调用内置专业角色。独立评审发言仍可引用，由合法专业角色解释，不借用正式 Reviewer 权限。历史消息、澄清、暂停恢复、评审、原有签收与导出继续可用。 [API 与数据契约](../development/directed-agent-interaction.md)

## 浏览器截图

下列截图来自本地模拟工作台的实际操作。截图中的候选稿仍处于同一版本。

- [输入 @架构后出现匹配角色](assets/directed-interaction/mention.jpg)
- [专项答复、原问题和依据入口](assets/directed-interaction/result.jpg)
- [已提交主持人核对](assets/directed-interaction/submitted.jpg)

## 离线基准

Windows 本地单次模拟，测试数据库独立。调用数只统计专项，包含实际到达模拟 Provider 的调用。旧路径为当前版本保留的 5.1 接口对照，使用同一问题、专家和引用。输入估算采用紧凑 JSON 的 UTF-8 字节除以四。排队时间从入队到首次调用开始，完成时间从入队到最后一次调用完成。

| 场景 | 模拟调用 | 估算输入 Token | 排队／完成 ms |
| --- | ---: | ---: | ---: |
| 5.1 兼容定向分析对照 | 1 | 3,988 | 无持久化排队时间 |
| 询问既有观点依据 | 1 | 1,765 | 83 / 84 |
| 架构专项 | 1 | 1,629 | 107 / 108 |
| 在主批次执行中提交 | 1 | 2,449 | 236 / 237 |
| 第二意见 | 1 | 1,769 | 95 / 95 |
| 人工确认前询问评审发现 | 1 | 1,712 | 98 / 98 |
| 方案比较 | 1 | 1,636 | 102 / 103 |
| 提交专项结果给主持人 | 0 | — | — |

测试期间所有专项保持输入版本。活动批次案例从主讨论专业发言阶段正常走到待签收，期间原主讨论按既有路径推进工作稿。没有由专项单独重启讨论的调用。专项失败一例模拟一次调用失败，显式重试后完成；取消运行中任务保留已发调用计量，结果未发布。主任务引用的证据与用户硬性约束继续保留。

```powershell
.venv/Scripts/python.exe -m scripts.benchmark_directed_interactions --output .tmp/phase52-directed-benchmark.jsonl
```

本阶段未调用真实模型 API。实际输入、输出、缓存命中、账单与模型质量均未知。MockTransport 运行真实 Provider 代码路径并验证专项输出上限、解析、答复回写及计费分类。模拟时间包含本机调度和 SQLite，不能推导 API 性能。

## 文件与测试

| 文件 | 职责 |
| --- | --- |
| [directed.py](../../backend/discussions/directed.py)、[models.py](../../discussion_orchestration/models.py)、[routing.py](../../backend/discussions/routing.py) | 专项状态、对象及版本校验、引用与确定性分派 |
| [application.py](../../backend/discussions/application.py)、[schemas.py](../../backend/discussions/schemas.py)、[routes.py](../../backend/discussions/routes.py)、[repository.py](../../backend/discussions/repository.py) | 交互协议、权限扩展、幂等事务和尝试状态 |
| [agent_execution.py](../../backend/discussions/agent_execution.py)、[collaboration.py](../../backend/initial_drafts/collaboration.py) | 批次边界调度、工作稿证据投影、Host 待核对事项 |
| [contracts.py](../../backend/roles/contracts.py)、[prompt_builder.py](../../backend/roles/prompt_builder.py)、[runner.py](../../backend/roles/runner.py)、[provider.py](../../backend/roles/provider.py)、[simulation.py](../../backend/roles/simulation.py) | 轻量专项输出、确定性构建、执行预算、取消检查及模拟 |
| [Workbench.tsx](../../frontend/src/Workbench.tsx)、[DirectedInteraction.tsx](../../frontend/src/DirectedInteraction.tsx)、[directedInteractions.ts](../../frontend/src/directedInteractions.ts)、[discussions.ts](../../frontend/src/discussions.ts)、[discussionTimeline.ts](../../frontend/src/discussionTimeline.ts)、[workbench.css](../../frontend/src/workbench.css) | @菜单、消息快捷操作、状态和引用展示 |
| [专项 API 测试](../../tests/test_user_interactions.py)、[Provider 集成测试](../../tests/test_discussion_agent_execution.py)、[@菜单测试](../../frontend/tests/directedInteractions.test.mjs)、[基准脚本](../../scripts/benchmark_directed_interactions.py) | 交互、恢复、取消、隔离、用量及基准 |

```powershell
$env:DISCUSSION_AGENT_MODE = 'simulation'
.venv/Scripts/python.exe -m unittest discover -s tests
.venv/Scripts/python.exe -m unittest discover -s backend/tests
.venv/Scripts/python.exe -m unittest discover -s spec_handoff/tests
node --test frontend/tests/*.test.mjs
npm --prefix frontend run build
git diff --check
```

通过主测试 164 项、后端测试 82 项、规格交付测试 53 项、前端测试 8 项。TypeScript/Vite 生产构建和差异格式检查通过。

专项回归验证排队取消无模型调用、运行中取消阻止后续修复调用且保留计量、输入更新丢弃晚到结果、失败可显式重试、待处理任务从 SQLite 恢复，以及专项完成后不会重试失败的主批次。补充离线检查确认等待澄清的状态保持，评审发现与草稿条目可同时定位，提交主持人后由后续正常整合、成稿任务读取。

## 已知边界

- 一项专项只派给一个角色。单会话专项按队列串行，密集提交可能延长下一主批次等待。Host 分派使用确定性兜底。
- 已签收会话可以查看现有规格和对话。基于签收快照新发只读分析尚未开放。
- 提交主持人是待核对事项。正式采纳、局部变更审批、企业 RBAC、自定义角色注册以及在途调用热更新仍属后续工作。
- 模型请求发出后，取消在应用层阻止重试与回写。供应商仍可完成已发请求并计费。
- 异常重启时，原执行租约可能需要先到期。未确认是否完成的已发请求显示中断，等待显式重试。

阶段 5.3 待确认后开始。
