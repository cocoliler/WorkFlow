# Agent 角色与模型执行

本模块将讨论任务快照转换为模型请求，校验结构化输出，并记录重试、耗时和用量。编排内核决定任务和状态迁移，讨论服务负责派发与持久化。 [讨论编排](../../discussion_orchestration/README.md) · [讨论服务](../discussions/README.md)

## 表达规范

`role-prompt/v6` 使用 `role-output/v2` 输出契约。角色先说明本轮新增判断和关键前提，再补充依据。长分析在 `text` 或 `plain_summary` 中按实际内容使用 Markdown 小标题、空行和列表。简短发言可以直接写成自然段。重要需求、风险、反例、验收条件和来源应保留在正文或对应的结构化字段中。

| 角色 | 表达重点 |
| --- | --- |
| 主持人 | 当前结论、暂定边界、实际共识、尚存分歧和下一步 |
| 产品经理 | 核心建议、首版范围、优先级、取舍和待确认假设 |
| 用户体验设计师 | 用户场景、交互路径、反馈、空态、失败和恢复体验 |
| 技术架构师 | 推荐方案、技术依据、约束、失败路径及可观察的验收条件 |
| 质疑者 | 概括主要冲突，按异议登记风险、负责人、引用和关闭条件 |
| 独立评审 | 是否可推进、阻断问题、复核证据、修订方向和仍待验证的条件 |

将建议、暂定默认值和已确认事项分别说明。计划执行的验证要注明预期结果和当前验证状态。引用使用快照里可见的 `source_seqs`。评审与修订沿用稳定的需求和问题 ID。

## 运行与测试

从仓库根目录运行。模拟模式使用本地规则，适合回归契约和执行流程。

```powershell
.\.venv\Scripts\python.exe -m backend.roles backend/fixtures/role-host-input.json
.\.venv\Scripts\python.exe -m unittest tests.test_role_reading_guidance tests.test_role_contracts tests.test_role_simulation -v
```

真实模式从当前进程环境读取 `DEEPSEEK_API_KEY` 和 `DISCUSSION_MODEL`。先按[真实模型配置](../../README.md#使用真实模型)准备服务端配置，使用 CLI 时将这两个变量设置在运行 CLI 的终端。

```powershell
.\.venv\Scripts\python.exe -m backend.roles backend/fixtures/role-host-input.json --mode real --timeout 45 --call-limit 2
```

## 代码入口

| 文件 | 职责 |
| --- | --- |
| [contracts.py](contracts.py) | 任务快照、角色表达指令、输出 Schema 与来源校验 |
| [prompt_builder.py](prompt_builder.py) | 提示与 Schema 版本、稳定请求编码和校验反馈 |
| [runner.py](runner.py) | 执行、快照去重、重试、调用预算和用量记录 |
| [provider.py](provider.py)、[simulation.py](simulation.py) | 真实模型和本地模拟适配 |
| [telemetry.py](telemetry.py) | 提示词计量与价格估算 |
