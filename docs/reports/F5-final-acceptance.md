# WorkFlow F5 最终工程闭环验收

## 结论和基线

本地从干净的 F4 提交 `de4b475` 开始。核对 README、R0–R5 报告、[固定用例](R5-acceptance-cases.md)及 F1–F4 记录。离线应用与交付夹具通过，正式模型工程闭环受凭据限制。可作为离线回归基线，暂不建议作为正式稳定候选版本。

| 阶段 | 本轮核对 |
| --- | --- |
| F1 `71cfab8` | 已包含。启动诊断、请求异常、项目管理和路由经过本轮复测。 |
| F2 `fb729f3`、`43b875d` | 已包含。后端讨论、签收、交接、规划和冻结经过离线回归。F4 已覆盖画布和审核中心实页。 |
| F3 `21db20e` | 已包含。原生执行、控制、恢复和交付门禁经过离线回归，另实测 SSE 续读和独立软件包。 |
| F4 `de4b475` | 已包含。重测主题设置及受影响页面的加载，沿用 F4 的桌面截图对照。 |

环境为 Windows PowerShell、CPython 3.14.6、SQLite 3.50.4、Node 24.22.3、Vite 7.3.8、Chromium 158.0.8127.108。使用已安装依赖，本机缺少 PATH 上的 `npm.cmd`，直接运行包脚本等价的 TypeScript 和 Vite 命令。用 README 的 Uvicorn 入口和 `--env-file .env` 启动，隔离 `DISCUSSION_DB`、浏览器配置、测试和解压目录。项目和运行记录均经正常 API 或既有测试夹具生成。

## 固定用例与实际证据

| 案例 | 状态 | 实际输入、输出和停止位置 |
| --- | --- | --- |
| A · 单用户 Todo Web | 部分通过，真实模型阶段受环境限制，未验证 | 按 R5 固定需求经浏览器创建项目 `bc91f540-2165-4232-ad93-7f6cde31fd5d`，讨论 `35f341f3-f35b-4c13-965f-5949b9e862e9` 进入 `discussing` 并显示模拟工作草稿。真实讨论及独立评审缺少凭据，后续签收、交接、真实 PM 规划、工作流审核和冻结均未在正式案例执行。没有正式绑定、Run、独立功能测试、软件包和用户验收。 |
| B · 会议室预约 | 受前置条件限制，未验证 | 按顺序等待 A 完整通过。本轮无 B 项目、设计、集成测试、工件或实际功能验收。 |
| C · 轻量 RAG | 受前置条件限制，未验证 | 按顺序等待 A、B。文档处理、引用及 RAG 专属能力边界尚未走到实际绑定。通用能力门禁回归与案例交付分别判定。 |

环境和 `.env` 都没有 `DEEPSEEK_API_KEY`。启动日志提示真实工程执行不可用，规划选项返回 `real_configured: false`，模型设置显示未配置服务端凭据。正式案例的讨论、规划、执行各阶段真实模型调用均为 0。输入、输出与缓存 Token、真实执行耗时及修复次数未采集。维持原有预算。

### 新生成并验证的离线软件包

复用 `test_native_delivery.py::test_web_project_repairs_failed_test_then_builds_and_accepts`。脚本模型提供候选，原生 Agent 循环实际执行一次定向修复，功能用例、构建、审批和验收由真实本机运行及正常 API 完成。

- 规格 `d2d5d0bf-8ac0-4cf3-9377-db6ffdb3ca15`，计划 `696e526b-bb08-4494-81d5-988f2b09040f`，Run `771b69f8-617b-439e-bfb3-da119239be01`，清单摘要 `sha256:236863e9a0e7ded8efb05d765c16504e449f4bb8a2f95ae338e9c1e9b90e2c59`。
- 经下载端点取得 12,196 字节的 ZIP，SHA-256 为 `0344c47c9c3cf191a3bdcadfca4944bfdda07f24d42a51becbfd575f3e7e85a5`，匹配清单，ZIP CRC 通过。解压后用 `python -I app.pyz --check verification-cases.json` 运行冻结的新增和列表两步用例，再用 `python -I app.pyz --serve --port <空闲端口>` 实测首页、健康检查、实际 HTTP 新增和列表。进程重启后读到原本写入的任务。
- 夹具用两条字符串演示持久化。独立探测确认它没有任务标识，编辑、删除、切换及无效输入拒绝没有通过正式 A 标准。其冻结用例范围只有新增和列表，正式案例仍缺产物。
- 观测账本记录 2 次脚本模型调用，100 输入、40 输出 Token，缓存命中和未命中未知。5 个节点完成，实际墙钟 2247 ms，累计节点执行 1744 ms，6 次工具调用、1 次定向修复、1 次人工构建审批。讨论和规划由测试夹具提供锁定输入，未测量模型用量或耗时。

## 缺陷与修复

**P1 · 项目创建或初始讨论响应丢失后，刷新重试可重复创建项目。** 浏览器让服务端实际完成 POST 后丢弃响应，然后在同一标签页刷新并重新输入原内容。丢失项目响应时旧逻辑留下两个项目，原项目没有初始讨论。丢失初始讨论响应时同样留下两个项目，原项目已有一场讨论。

根因是请求键只在新建组件的实例中保留。最小修复复用 F3 的待确认请求键机制。项目按规范化请求内容的摘要关联，初始讨论按已创建项目关联。会话存储仅保留摘要作用域和幂等键，整页刷新后重新输入相同内容可继续原请求，得到确认后释放键。两个故障点复测均仅产生一个项目和一场讨论。得到确认后，主动用相同输入发起独立项目仍可成功。

- `frontend/src/AppShell.tsx` 延续项目与初始讨论的请求键。
- `frontend/src/requestIntent.ts` 从 `frontend/src/execution/startIntent.ts` 提升为共用请求键存储。
- `frontend/src/execution/ExecutionWorkspace.tsx`、`frontend/tests/executionEvents.test.mjs` 调整共用函数引用，保留原有 Run 键行为及回归覆盖。

## 实际验证

| 验证 | 结果 |
| --- | --- |
| 桌面浏览器基础流程 | 通过。实际创建、重命名、归档、恢复、切换四个工程工作区、刷新和浏览器前进／后退，深浅主题可切换。最终构建未捕获页面异常或错误级控制台输出。 |
| 故障回归 | 用既有测试覆盖模型超时、规划截断、重复请求、暂停取消、进程退出与恢复、冻结版本失效、项目／Run 隔离、产物篡改缺失和交付失败。另以实际 HTTP SSE 连接读到第 8 条后断开，携带 `Last-Event-ID` 续读，合计 76 条，序号与事件 ID 一致且无重复。 |
| 全量后端 | 944 通过，9 跳过，331 子测试通过，19 条警告，耗时 566.10 秒。 |
| 前端与构建 | `node --test` 对全部 `frontend/tests/*.test.mjs` 的 71 项通过。TypeScript `--noEmit` 与 Vite `build --configLoader native` 通过。保留既有依赖模块指令及大分块提示。 |
| SQLite | 隔离项目和交付库 `PRAGMA integrity_check` 为 `ok`，`PRAGMA foreign_key_check` 无返回行。旧库迁移、重启与备份由全量回归中的平台测试覆盖。 |
| 工程卫生 | `git diff --check` 通过。跟踪文件路径检查未发现测试库、临时文件、构建目录或相应调试输出。相对 Markdown 文件路径检查未发现失效链接。常见密钥模式扫描只命中一处已有敏感信息过滤的测试值，未发现实际凭证。 |

全量后端命令为 `./.venv/Scripts/python.exe -B -m pytest -q -rs --tb=short tests backend/tests spec_handoff/tests observatory/prototype/tests --basetemp .tmp/f5-final-full`。警告来自测试夹具类收集、Starlette TestClient 和 Python 3.14 路径 API 弃用。

| 跳过位置 | 数量 | 原因 |
| --- | --- | --- |
| `tests/pm_core/test_real_provider.py` | 1 | 未启用 `FLOWSTUDIO_PM_ENABLE_REAL_VALIDATION`。 |
| `tests/test_change_execution.py` | 4 | 可选模拟基准未启用。 |
| `tests/test_change_impact.py` | 1 | 在线质量评估未启用。 |
| `tests/test_design_observability.py`、`tests/test_engineering_handoff.py` | 2 | 未运行外部 SE-lib 联调服务。 |
| `tests/test_spec_patch.py` | 1 | 需要已配置的真实模型及在线对照开关。 |

## 尚未验证与停止条件

正式模型案例、实际在线成本和质量，以及 RAG 能力边界仍待真实验收。浏览器阻止会话存储时，待确认请求键可在同一工作台生命周期内使用，整页刷新后无法延续。已知 P1 已修复，当前检查未确认其他 P0 或 P1。本轮停在 F5。
