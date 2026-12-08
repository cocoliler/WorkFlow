# S4.5 运行控制与恢复

本阶段从 `d6c919a` 继续，对应 A09、A11。工程 Run 仍由应用实例锁保护，SQLite 同事务存状态、命令和关键事件。无需启动独立的执行服务。

| 入口 | 行为 |
| --- | --- |
| `POST /execution-runs/{id}/commands` | 支持 `pause`、`resume`、`cancel`、`retry`。服务器校验 `command_id` 和 `expected_revision`（取 `control_revision`），同一编号对应不同内容时返回 409。 |
| 人工审批节点 | 以冻结绑定、节点、操作和实际输入的证据 ID、SHA-256、端口生成摘要。批准才会进入节点，拒绝或失效时报阻塞。审批可跨服务重启，批准不可跨运行使用。 |
| `POST /execution-runs/{id}/instructions` | 按运行、节点或指定 Agent 投递实现指导。在下一次模型调用前注入并记录。需要改变冻结内容时使用 `change_request`，账本保留处理结果并引导重新冻结。 |
| 暂停和重试 | 暂停先停止新节点领取，正在执行的节点到安全结束点后记录检查点。恢复重读通过校验的产物；已完成节点不会再次执行。失败重试在显式工作流中新建 Attempt，有次数上限。 |
| 服务重启 | 孤立活动 Attempt 标记中断。工具意图已经写入而完成事件缺失时，需要核对实际影响并显式确认后才能重试。旧尝试目录保留，新尝试使用独立目录。 |

本地覆盖拒绝审批、审批摘要错误、重复命令、过时修订、等待时重启、暂停时存在活动节点、保留已验证上游以及运行中注入指导。使用受控模型夹具验证调用边界，沿用 S4.3 的真实 DeepSeek 委派证据。旧 SQLite 使用事务升级，升级前可按 README 备份。

检查命令为 `python -m pytest -q tests/test_execution_control.py tests/test_execution_sessions.py tests/test_workflow_scheduler.py tests/test_native_execution.py tests/test_real_execution_api.py`。
