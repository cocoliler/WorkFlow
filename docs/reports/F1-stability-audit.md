# WorkFlow F1 稳定性审计

## 基线

2026-12-09 从干净的 `integration/r5` 切出 `fix/f1-stability`。本地检出的 `4074b0d` 与当时的 `origin/main` 跟踪引用一致，并包含 R0–R5 和最新规划评审合并。本地名为 `main` 的分支仍在旧提交 `1cca217`，因此采用已检出的更新版本作为审计基线。核对了 R0–R5 报告、Windows 启动流程、平台配置和事务迁移、项目路由、共享请求及浏览器状态。

## 已复现问题

| 问题位置 | 触发条件与表现 | 根因与最小修复 | 回归结果 |
| --- | --- | --- | --- |
| `frontend/src/apiClient.ts` | 注入断网、超时和损坏 JSON。断网与超时显示浏览器原始消息，损坏的 HTTP 500 响应抛出 JSON 解析错误并丢失 HTTP 状态。 | 在现有请求函数内辨别超时与传输错误，保留主动取消原因。成功响应的损坏 JSON 返回清晰提示，错误响应保留 HTTP 状态和可用的业务错误信息。 | `frontend/tests/apiClient.test.mjs` 六个断言场景通过，包括响应体超时与主动取消。 |
| `frontend/src/AppShell.tsx` 新建项目 | 延迟已提交项目的响应，离开页面后再释放响应，旧页面将浏览器带回新项目。 | 创建流程缺少卸载取消与晚到结果检查。复用现有创建幂等键，离开时取消客户端等待并忽略旧页面结果。已在服务端完成的创建仍保留。 | 真实 Chrome 人为延迟同一创建响应，返回首页后保持首页。重命名、归档、恢复通过。 |
| `frontend/src/AppShell.tsx` 路由及 `frontend/src/WorkspaceOutlet.tsx` 执行入口 | 同一路径的执行 URL 新增 `?plan=...` 并收到历史导航事件时，仍显示先前的执行视图。 | 路由只记录路径名，执行组件只在挂载时读取计划参数。导航状态包含查询字符串，执行入口按目标计划重新挂载，原项目边界保持生效。 | Chrome 验证同路径计划参数切换、回退和第二个项目身份。 |
| `frontend/src/execution/runSelection.ts` | 浏览器阻止存储读取时，执行、观测、交付无法渲染。写入异常会抢在工作区状态更新之前抛出。 | 共享 Run 直接调用 `sessionStorage`。存储读取失败时使用默认值，先更新现有的项目级内存，再尝试持久化。 | Chrome 禁止存储读取时三个页面均打开。单独禁止写入时，三页切换保留当前 Run。恢复存储后刷新保留选中的 Run。 |
| `backend/main.py` | 环境显式启用 DeepSeek 工程执行但没有密钥，服务正常启动，真实执行关闭，启动日志缺少关闭原因。 | 显式开关与模型可用性有状态区分但缺少诊断。仅在请求启用且缺少凭据时记录配置提示。 | 错误配置的 Uvicorn 启动可用，日志包含缺少配置项的提示。平台测试验证项目正常读写及同库重启。 |
| `README.md` | 检查发现两个文档索引、旧桌面待办启动脚本和历史 D 交付文档在当前检出中不存在。能力表还将旧 EXE 示例列为当前入口。 | 历史文档与主线入口混用。删除失效调用，链接到现存阶段报告和历史设计，更新规划到执行入口。 | 逐一核对四处指定路径，README 的相对链接路径均存在。 |

## 实际验证

| 检查 | 命令或条件 | 结果 |
| --- | --- | --- |
| 后端回归 | `./.venv/Scripts/python.exe -B -m pytest -q -rs --tb=short tests/test_project_platform.py tests/test_native_execution.py tests/test_native_observation.py tests/test_native_delivery.py tests/test_execution_control.py tests/test_planning_handoff.py tests/test_planning_service.py --basetemp .tmp/f1-backend` | 37 项通过。包含旧库迁移、备份与恢复、项目归属、规划交接、原生执行与交付。 |
| 前端测试 | Node 24.22.3 执行 `node --test frontend/tests/*.test.mjs` | 69 项通过。 |
| 静态类型与构建 | `node frontend/node_modules/typescript/bin/tsc --noEmit -p frontend/tsconfig.json`，在 `frontend` 执行 `node node_modules/vite/bin/vite.js build --configLoader native` | 均通过。构建保留原有的依赖模块指令和分块体积警告。 |
| 浏览器 | Windows Chrome 158，连接真实 FastAPI 和生产前端。用独立数据库及已有离线 Run 副本复现。 | 新建离开、同路径计划查询、项目隔离、重命名、归档、恢复、拒绝存储以及共享 Run 和刷新检查均通过。 |
| 启停与库检查 | 临时 SQLite 启动 CLI `uvicorn backend.main:app`。另用 Uvicorn Server 生命周期在同一个数据库与端口连续启动、请求并正常关闭两次。 | 项目 API 返回 200，两次均确认 `Application shutdown complete`。两个浏览器测试库均为平台迁移版本 1，`quick_check` 为 `ok`，外键问题为 0。 |

## 范围与剩余限制

F1 本地验收通过。现有功能、业务契约、数据库结构和历史数据保持原样。浏览器禁用存储时共享 Run 依赖当前页面进程的工作区内存，刷新后的持久化取决于浏览器存储可用性。Windows 在测试连接被强制断开时出现过 `WinError 10054` 诊断，同一服务随后仍成功响应，未定位到应用级状态失败。真实 DeepSeek 与在线 SE-lib 环境未配置，本轮没有在线调用证据。
