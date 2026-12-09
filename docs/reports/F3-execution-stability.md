# WorkFlow F3 原生执行、观测与交付稳定性审计

## 审计基线

从工作区干净的 F2 提交 `43b875d` 切出本地分支 `fix/f3-execution-stability`。基线继承 F1 的 `71cfab8` 和此前审计的 `4074b0d`。对照 R0–R5 报告、当前实现及现有测试，审计原生执行、运行账本、观测订阅、交付和验收。验证使用隔离 SQLite、临时产物目录和脚本模型。

## 确认缺陷与最小修复

| 严重程度及位置 | 触发条件与根因 | 修复及验证 |
| --- | --- | --- |
| 高 · 执行启动 | Run 已提交，前端未收到响应。刷新或卸载后组件内的幂等键丢失，重试实际创建第二个 Run。 | 待确认键按项目和执行绑定保存在工作区及同一标签页的会话存储中，确认后清除。继续使用服务端现有幂等约束。浏览器先让 POST 真正提交再丢弃响应，刷新重试后 Run 数量不变，确认后的下一次主动启动新增一个 Run。 |
| 高 · 交付清单 | 刷新待返回或返回 503 时，上一次成功读取的清单仍可下载或验收。验收响应丢失后页面也可能呈现过期状态。 | 下载和验收以当前 Run、当前读取轮次的清单为准。切换或刷新时取消旧请求，验收失败后重新读取服务端。隔离浏览器验证刷新待返回、刷新失败、验收响应异常及重新读到已验收记录。 |
| 中 · 交付验收门禁 | 当前计划被替代或项目归档后，历史清单仍可读。交付页原先缺少服务端已有的来源门禁状态，可能继续显示验收操作。 | 待验收清单复用 POST 的来源判断并返回既有错误码和原因。后端仍在写事务中校验。API 回归覆盖归档、恢复和冻结替代版本，保留历史清单和已校验下载。浏览器核对不可验收时的提示与下载。 |
| 中 · 实时观测 | SSE 仍开放，但一次账本快照或事件补读失败。原轮询只处理 SSE 非开放状态，无后续事件时错误可能持续。 | 现有轮询在读取失败时继续补读，成功后清除错误，终态收齐事件后释放连接和计时器。浏览器注入 HTTP 503，验证静默开放的 SSE 下自动恢复、终态关闭，切换观测子视图没有重建连接。 |
| 中 · 执行活动流 | 延迟的旧终态快照已被界面新鲜度检查拒绝，但流控制仍根据旧响应判断是否结束。 | 统一使用通过新鲜度检查的快照更新界面与判断连接终态。既有前端回归覆盖快照序号、控制版本和终态后的重试。 |
| 低 · Agent 会话计量 | 所有模型调用的用量均未知，但聚合总数为零，页面将其显示为已确认消耗。 | 仅调整显示。用量全未知时显示未知，保留可确认的部分用量及真实零值。前端回归覆盖缺失、全未知、部分未知和已确认零值。 |

## 修改文件

- `backend/execution/service.py` 统一交付读取与验收的来源门禁。
- `frontend/src/execution/ExecutionWorkspace.tsx`、`frontend/src/execution/startIntent.ts` 延续未确认的启动幂等键。
- `frontend/src/execution/DeliveryWorkspace.tsx` 按读取轮次管理清单和操作状态，验收失败后与服务端核对。
- `frontend/src/execution/RunActivity.tsx`、`frontend/src/observation/RunView.tsx` 修复终止判定和读取失败后的补读。
- `frontend/src/execution/agentSessions.ts` 修复未知用量的呈现。
- `frontend/tests/executionEvents.test.mjs`、`tests/test_native_delivery.py` 增加启动、计量、交付门禁和文件丢失回归。

## 验证结果

后端使用 `./.venv/Scripts/python.exe -B -m pytest -q -rs --tb=short`，基线和复测各指定隔离的 `--basetemp`。测试文件为 `tests/` 下的 `test_execution_control.py`、`test_execution_runtime.py`、`test_real_execution_runtime.py`、`test_execution_delegation.py`、`test_execution_model.py`、`test_execution_sessions.py`、`test_workflow_scheduler.py`、`test_workflow_execution_api.py`、`test_native_observation.py`、`test_observation_api.py`、`test_native_delivery.py`、`test_delivery_process_stream.py`、`test_native_execution.py`、`test_real_execution_api.py`。

| 验证 | 基线 | 最终 |
| --- | --- | --- |
| 后端定向 pytest | 134 通过 | 135 通过，1 条既有 Starlette TestClient 弃用警告 |
| `node --test`，输入为全部 `frontend/tests/*.test.mjs` | 69 通过 | 71 通过 |
| `node frontend/node_modules/typescript/bin/tsc --noEmit -p frontend/tsconfig.json` | — | 通过 |
| 在 `frontend/` 运行 `node node_modules/vite/bin/vite.js build --configLoader native` | — | 通过，构建提示 `@xyflow/react` 模块指令和大分块 |
| Chromium 调试协议，隔离 Uvicorn 服务 | 复现刷新后重复启动和旧下载链接 | 通过启动重试、交付刷新及核对、静默开放 SSE 读取恢复、活动流断线回补、跨页面 Run 选择及刷新 |

真实 SSE 浏览器场景在浏览器断网期间向独立测试账本写入带标记的事件，重连后核对最新序号和递增无重复，验证用户阅读较早活动时位置稳定。另验证并行任务、构建审批、任务时间线、调用追踪、ZIP 下载以及失败 Run 无下载入口。脚本模型为测试输入，实际 API、账本、验证程序与构建器照常运行。

## 保留行为与边界

- 调度、控制、账本、原生 Agent Loop、委派、上下文和预算逻辑沿用现状。相关测试覆盖上游失败与审批拒绝阻断、暂停及恢复、旧尝试拒写、取消、进程中断恢复、已确认工作复用、未知工具副作用阻断、父子 Agent 隔离与退出、模型超时和用量统计。
- 执行 API 延续归档与正式执行资格检查。既有回归验证 TEST、过期和被替代来源受阻，以及项目、Run、证据内容和回放位置隔离。浏览器检查执行、观测与交付共享 Run，历史回放的数据边界由后端回归覆盖。
- R5 产物完整性逻辑保留。测试验证篡改和删除时清单降级、下载返回冲突，篡改后验收受阻。下载返回已验摘要的字节快照。源码核对了验收事务内的产物读取，未做外部进程在校验完成与事务提交间篡改文件的时序压力测试。
- 浏览器禁用会话存储时，未确认键仍可在同一项目工作区内使用，整页刷新后的幂等延续依赖会话存储可用。极端吞吐和长时间弱网仍缺少压力验证。
- 已满足 F3 的本地离线验收。真实 DeepSeek 未配置，真实模型完整验收留待 F5。
