# S4.0 原生工程 Agent 迁移审计

日期 2026-12-04。基线为 WorkFlow `631e008597ed9d082c79cdc56f5a2b4f89ff5447`，本地分支 `feat/s4-native-agent`。参照课程设计 `WORKFLOW_S4_NATIVE_AGENT_DESIGN.md` 第 0、2、5、9、12、19 节，S4.0 核对迁移和安全门禁，为 A01、A02、A05 提供实施依据。执行进度见 [S4 实施状态](S4_IMPLEMENTATION_STATUS.md)。

S4.0 已确定迁移来源、执行契约和 Windows 首版策略。真实 DeepSeek 工具协议和本机受控文件工具已有实验依据。S4.1 可在可信测试工作区内推进纵向切片，任意项目命令需等待工作区和进程隔离验收。当前 WorkFlow 的执行与交付入口仍为占位，阶段报告未新增运行时代码。

## 1. 当前集成基线

| 位置 | 已有能力与接入决定 |
| --- | --- |
| [PlanningReview.preparation](../../backend/planning/review.py#L164) | 在同一进程取已签收规格、冻结计划、源哈希、需求引用和任务数据。保持现有哈希算法与 `PREVIEW_ONLY` 行为。正式执行绑定和启动时再核对来源，含签收、REAL 模式、当前版本和项目归属。 |
| [Task](../../backend/planning/se_contracts/tasks.py) / [PlanRevision](../../backend/planning/se_contracts/workflow.py) | 存在任务依赖、输入、产物、验收和阶段标签。基线未发现独立 `WorkflowDefinition`、控制边、数据绑定及资源绑定模型。S4.1 以冻结计划作有限映射，后续真实工作流接入同一 IR。 |
| [SQLiteStore](../../backend/platform/storage.py) / [应用入口](../../backend/main.py) | 沿用现有 SQLite 与服务生命周期。工程 Run、账本和证据使用同一项目身份，中间层按已提交事件派生工作台和观测视图。 |
| [工作台入口](../../frontend/src/WorkspaceOutlet.tsx) | 沿用现有布局和导航。在 S4.1 用真实运行状态和活动替换执行页占位，作业一和作业二的现有交互保持原样。 |

既有行为和阶段衔接见 [执行准备契约](EXECUTION_PREPARATION.md)。基线对 `backend`、`frontend/src` 和脚本检索旧执行器和 CLI 启动标记，未发现 WorkFlow 自身接入旧 Coding Agent 路径。

## 2. 作业三迁移清单与许可

参照 [wf-observability 固定提交 d2123ad](https://github.com/wzz2006/wf-observability/tree/d2123ad1b9a08ccfdebfc6fc58e69b7ed9df77a3/prototype/wf_observe)。以下路径相对于该提交的 `prototype/wf_observe`。

| 审计路径 | 选择与接入约束 |
| --- | --- |
| `engineering_agent/runtime.py`、`session.py`、`contracts.py` | 参考有限工具循环、独立提交验证、权限和预算、裁剪上下文。由 WorkFlow 分配 Run/Node/Attempt 身份并写入全 Run 的顺序事件。模型文本回合与公开活动在本地内核记录。 |
| `engineering_agent/provider.py`、`transport_worker.py`、`tools.py` | 复验了原生 tool calling 协议。原进程间 HTTP 辅助方式作为参考，WorkFlow 首选既有 `httpx` 调用官方模型 API。模型只能申请注册工具，服务端校验名称、调用 ID、结构化参数、权限、预算后执行。密钥、私有推理和未过滤的模型响应不写入业务记录。 |
| `engineering_agent/project.py`、`execution/workspace.py` | 当前原生路径通过 `project.py` 导入旧 `coding_adapter.py` 中的路径和补丁辅助逻辑，旧工作区环境清单还包含 `CODEX_HOME`。在 WorkFlow 独立实现最小文件操作与证据生成，不让旧适配器成为传递依赖。 |
| `engineering_agent/checks.py` | 原型的命令隔离依赖 Docker。当前 Windows 执行环境未检测到 Docker 命令，保留这条安全思路供后续独立验收。S4.1 仅启用受控文件工具和进程内确定性验收。 |
| `execution/scheduler.py`、`journal.py`、`artifacts.py` | 参考确定性依赖、持久事件和已验证产物。Run 状态、事件和产物索引在 WorkFlow 现有平台落地，不复制旧服务、独立账本或跨应用 HTTP 来源。 |

两个固定提交的 Git 文件清单均未发现 LICENSE、COPYING 或 NOTICE。[总体架构](ARCHITECTURE.md)也记录了上游许可待确认。S4.0 没有复制上游源码或引入运行时依赖。S4.1 按现有契约独立实现所需机制。若后续取得源码复用授权，逐文件记录来源提交、原路径、作者或版权信息、授权依据和必要声明。

原生 Agent 运行只允许直接模型 API 和受控工具。绑定旧 `coding.codex` 时返回 `EXTERNAL_AGENT_EXECUTOR_REMOVED`。其他未注册的执行器、外部 Coding Agent 的 CLI、SDK、MCP、HTTP 和远程回退路径均在入口拒绝。历史运行证据可按原来源只读查看。

## 3. S4.1 冻结契约

### Execution IR 与执行绑定

| `execution-ir/v1` 部分 | 约定 |
| --- | --- |
| `source` | `project_id`、`spec_revision_id`、`spec_hash`、`plan_revision_id`、`plan_hash`、`origin_mode` 必填。`workflow_revision_id` 在旧计划映射时为 `null`。 |
| `stages[]`、`nodes[]` | 阶段保存 `stage_id` 和 `node_ids`，旧标签的 `gate` 为 `null`。节点保存 `node_id`、`source_task_id`、`title`、`kind`、`objective`、`requirement_refs`、`acceptance_criteria`、`input_ports`、`output_ports`、`resource_binding_id` 和 `policy`。旧计划的 `node_id` 取 `task_id`，首个执行切片仅支持显式绑定到 `engineering.native` 的 Agent 节点。端口使用唯一 `id`、`type` 和 `required`。旧计划的输出端口 ID 取 `deliverables[].id`，输入端口按原引用顺序编号 `in-1`、`in-2`。`policy` 记录 `max_attempts`、`approval` 和 `workspace_access`，由服务端执行策略给出。 |
| `control_edges[]` | `{from,to,on}`。旧任务依赖映射为 `on=success`，就绪须满足所有前驱成功。阶段标签、排版和规划批次不增加依赖。拒绝重复身份、未知端点、环、未支持的分支和阶段门禁。 |
| `data_bindings[]` | 规格输入用 `{type:spec_ref,requirement_id,to_node,to_port}`，按冻结需求解析。产物输入用 `{type:artifact_ref,from_node,from_port,to_node,to_port}`，按生产者的 `deliverable_id` 和已验证证据解析。编译校验引用、类型和控制可达性。必需输入缺失时阻塞节点。 |
| `resource_bindings[]` | 保存 `binding_id`、`executor`、`profile_revision`、`model_ref`、`tool_registry_version`、`permission_policy_ref`、`verification_profile_ref` 和 `budget`。预算包含模型调用、工具调用、总 token 和执行时长上限，统一由 Runner 消耗。按可信服务端注册表解析。`assigned_role` 仅供选择时参考。 |

编译验证通过后，集合按实体主键排序，关系按端点和类型排序。保留有顺序语义的字段，如验收条目。对规范化 IR 的 UTF-8 JSON（键按字典序，无格式空白）计算 SHA-256 作为 `ir_hash`。`spec_hash`、`plan_hash` 原样沿用。不可变 `ExecutionBinding` 固化来源、IR 哈希、授权目标根、基础提交或初始化快照、配置版本、模型引用、权限、注册工具、验收配置和预算。启动使用绑定 ID，在事务中再次确认项目归属、签收、当前 REAL 版本、授权目标和资源可用。TEST 仅在隔离的测试上下文运行。来源更新后旧 Run 保留证据，禁止使用旧绑定开始新执行或正式交付。

### 统一运行事件与补读

`run-event/v1` 的必填字段为 `schema_version`、`event_id`、`project_id`、`run_id`、`seq`、`timestamp`、`type`、`correlation_id` 和 `payload`。同时保留上下文字段 `stage_id`、`node_id`、`agent_id`、`parent_agent_id`、`attempt_id`、`activity_id`，无归属时为 `null`。时间为 UTC。载荷按事件类型验证，包含经过过滤的摘要、错误码、用量、耗时或证据引用。项目事件、讨论会话 ID、规划 API 的 run_id 均使用各自身份。

| 类别 | S4.1 最小事件 |
| --- | --- |
| Run / Node | `run.created`、`run.started`、`run.succeeded`、`run.failed`，以及 `node.ready`、`node.started`、`node.succeeded`、`node.failed`、`node.blocked`。 |
| Attempt / Agent | `attempt.started`、`attempt.completed`，以及 `agent.started`、`agent.completed`、`agent.failed`。Attempt 终态写入载荷。 |
| 活动 / 证据 | `model.started`、`model.completed`、`tool.started`、`tool.completed`、`verification.completed`、`artifact.registered`。开始与结束共享 `activity_id`。 |

以下为事件格式示例。

```json
{
  "schema_version": "run-event/v1",
  "event_id": "event-7",
  "project_id": "project-1",
  "run_id": "run-1",
  "seq": 7,
  "timestamp": "2026-12-04T09:00:00Z",
  "type": "tool.completed",
  "stage_id": "implementation",
  "node_id": "T-01",
  "agent_id": "agent-1",
  "parent_agent_id": null,
  "attempt_id": "attempt-1",
  "activity_id": "activity-1",
  "correlation_id": "correlation-1",
  "payload": {"tool": "write_text", "status": "SUCCEEDED", "duration_ms": 12, "evidence_refs": []}
}
```

Run 级 `seq` 从 1 开始，按唯一键 `(run_id,seq)` 连续递增。状态与关键事件同一事务入库，SSE 只读已提交事件，`id` 使用该 Run 的 `seq`。客户端用快照的 `snapshot_seq`、`Last-Event-ID` 或 `after_seq` 从下一条补读，经项目及 Run 归属校验后按序投递。心跳无业务序号。命令按请求 ID 幂等，工作区变更持有排他执行租约，有执行记录和完成证据。崩溃后结果不明的变更标记待核对，不自动重放副作用。只有独立检查通过、要求的产物存在且证据已登记，节点才进入成功。

旧档案在只读投影层映射。`occurred_at` 对应 `timestamp`，`task_id` 对应 `node_id`，`task.*` 对应同义 `node.*`。`attempt.finished`、`attempt.failed`、`attempt.timed_out`、`attempt.abandoned` 对应带原终态的 `attempt.completed`。历史 `recorded_at`、`actor`、`severity` 以及原事件标识保存在档案元数据。新 Run 不接续旧 seq 或复制为另一条执行历史。

## 4. 实验与回归证据

| 验证 | 实测 |
| --- | --- |
| 真实 DeepSeek 协议 | `deepseek-flash` 发出注册的文件读取调用，本地验证工具与参数，读取临时 `answer.txt`，用原 `tool_call_id` 回传结果并收到正常终止回复。每次上限 96 输出 token，共 2 请求，实际 707 输入 + 54 输出 = 761 token。仅发送合成夹具，密钥从本地环境或已有本地配置注入。实验使用作业三参考 transport，WorkFlow 接线和真实模型工程任务留在后续阶段。[DeepSeek tool calls](https://api-docs.deepseek.com/guides/tool_calls/) |
| Windows 文件工具与原生循环 | 在作业三仓库执行 `python -B -m unittest -v prototype.tests.test_engineering_agent`，19 项通过。覆盖实际 Git 补丁、受保护路径、硬链接、独立验收、取消、修复、预算和无隔离时拒绝启动。模型使用测试替身。 |
| Windows 进程生命周期 | 作业三 `prototype.tests.test_coding_adapter.CodingAdapterTests` 中的 `test_cancel_terminates_development_process_tree` 和 `test_timeout_terminates_development_process_tree`，2 项通过。测试启动本地 Python 夹具验证进程树终止。Windows Job Object 管进程生命周期，Git worktree 管工作区隔离。任意子进程的文件系统、网络及主机凭据隔离未验证。[Windows Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects) |
| WorkFlow 前端 | `npm.cmd --prefix frontend ci --no-audit --no-fund`、`npm.cmd --prefix frontend run build` 成功。在 `frontend` 执行 `node --experimental-strip-types --test tests/*.test.mjs`，24 项通过。 |
| WorkFlow 后端 | `python -B -m pytest -q -rs tests backend/tests spec_handoff/tests`，552 项通过（另有 208 个子测试通过），9 项跳过。跳过覆盖需显式开启的在线验证、模拟基准及依赖独立运行 SE-lib 的用例。另有 2 项测试类收集告警和 1 项 Starlette 测试客户端弃用告警。 |

Windows 首版仅对可信夹具开放受控读写。白名单基于授权根与相对路径，拒绝越界、重解析点、硬链接和敏感路径，写前重验，记录改动与哈希。验证限于进程内确定性检查，例如文件存在、内容、Schema 和哈希。缺少经验证的隔离执行环境时，对项目命令返回 `ISOLATION_UNAVAILABLE`，不得启动项目脚本、安装依赖或执行模型构造的命令。

## 5. S4.1 实施顺序

1. 将已签收规格与冻结计划编译为 IR，固化绑定。覆盖 TEST、旧计划、跨项目、非法图、缺资源和旧执行器拒绝场景。
2. 接入 SQLite 的 Run/Node/Attempt 与顺序事件。实现确定性就绪与单个已授权工作区的执行归属。
3. 接入最小原生循环和有限工具。通过真实签收、计划冻结和启动入口送入合成需求，用确定性模型替身驱动真实文件变更、独立校验及产物登记。失败路径保留可读证据。
4. 用现有执行页显示同一 Run 的真实状态与活动，验证重连补读、失败反馈和证据追溯。按 A01、A02、A05 复查；真实模型自主工程任务在 S4.2 单独验收。

变更及回退范围为本报告和阶段状态，S4.0 无运行时配置或数据迁移。
