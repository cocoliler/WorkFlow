# S4.6 原生运行观测

工程运行的执行、观测和交付使用同一组 SQLite Run 记录和有序事件。观测页优先读取本地工程账本。已登记的历史 E/F 运行可沿用旧观测服务读取。

- 原生事件通过显式信封映射保留 Run ID、event_id、seq、时间以及 Agent、Attempt、活动和产物归属。观测事件支持增量分页，执行活动支持 SSE 断线补读。
- 回放按指定序号从冻结图和已提交事件重建，历史产物引用相应登记序号。读取错误项目、越界游标或篡改文件时返回明确错误。
- 运行总览、只读工作流画布、Agent 协作、时间线、指标、复盘复用现有界面。墙钟耗时包含审批等待，Attempt 耗时按尝试累积。未采集的模型用量显示未知。
- 工作台可以查看运行期测试、审批和构建证据。下载按项目、Run、产物 ID 和内容摘要核验。
- `scripts/run-observatory.ps1` 仅用于历史观测入口。当前工程 Run 的创建、执行与恢复由 FlowStudio 管理。

检查命令为 `python -m pytest -q tests/test_native_observation.py tests/test_observation_api.py`。项目级隔离、游标回放、产物 SHA-256 和实际运行页面也纳入验收。
