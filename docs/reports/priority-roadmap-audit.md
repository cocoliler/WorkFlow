# 优先级改造项完成度核查（P0-1 ~ P1-4）

日期：2027-01-01　范围：按「优先级 / 改造内容 / 目标」表逐项核查当前代码与测试证据。

## 结论速览

| 优先级 | 改造内容 | 目标 | 结论 | 完成度估计 |
| --- | --- | --- | --- | --- |
| P0-1 | 统一工程接口契约 | 消除模块不兼容 | **已完成（有残余）** | ~90% |
| P0-2 | 统一规划与执行能力映射 | 保证规划可执行 | **已完成** | ~95% |
| P0-3 | 增加真实项目运行环境 | 自动启动生成的软件 | **基本完成（范围受限）** | ~80% |
| P0-4 | 建立测试与自动修复闭环 | 让模型能够自行解决 Bug | **主体完成** | ~85% |
| P1-1 | 动态预算与上下文管理 | 降低执行失败率 | **大部分完成（仍有差距）** | ~80% |
| P1-2 | 增量执行与产物复用 | 降低重复开发成本 | **大部分完成（仍有差距）** | ~78% |
| P1-3 | 原生前端工程支持 | 提升页面质量 | **已完成（边界明确）** | ~80% |
| P1-4 | 浏览器自动验收 | 验证完整业务流程 | **已完成（环境缺失时跳过）** | ~85% |

8 项均有落地代码与自动化测试。P1-1/P1-2 已在后续补强（见 `p1-dynamic-budget-and-artifact-reuse-report.md`）：内容感知估算+在线校准+耗时自适应+确定性历史摘要+成本面板，以及跨 Run 内容寻址产物缓存与下游缓存复用；仍分别有约 20%/22% 的差距（校准不跨 Run 持久化、非真实 tokenizer、抽取式摘要；节点级缓存、依赖 node_id 一致、无命中率/失效面板）。

## 逐项核查

### P0-1 统一工程接口契约 — 已完成（残余：返回形状与显式 action 契约）
- 实现：`backend/planning/pm/staged_contracts.py`（ `EngineeringContract`：数据模型/API/状态枚举/模块接口与 `export_contracts` 参数名顺序、返回字段、错误码）；`contract` 阶段生成并冻结；`backend/execution/contract_check.py`（重复建表/跨包符号/时间格式/签名）、`contract_verify.py`（生成 AST 契约测试）、`interface_check.py`（L2 真实导入 + 运行期签名/导出唯一性）、`delivery_build.py`（`CONTRACT_TESTS_FAILED` 构建门禁与组装契约规则复扫）。
- 测试：`tests/test_engineering_contract.py`、`tests/test_module_collaboration.py`、`tests/test_layered_acceptance_loop.py`（本次复核 5 passed）。
- 残余：不校验返回字段运行时形状与业务语义；前端 action 名由导出函数/端点约定推导，契约中无显式 `/api/action` action 清单。

### P0-2 统一规划与执行能力映射 — 已完成
- 实现：单一映射源 `backend/planning/task_capabilities.py`（规划与执行共用；backend/frontend 等别名归一为 `engineering.implementation`；`testing` 仅当全部产物为测试源码——`.py` 测试或 `.e2e.json`——映射 `engineering.verification`；其他专家型能力保留拦截）；`compiler.py` 在冻结前抛 `EXECUTION_CAPABILITY_UNSUPPORTED`；规划提示词约束 category/stage。
- 测试：`tests/test_engineering_plan_package.py::test_real_planning_blocks_unsupported_task_capability_before_freeze`、`::test_planner_generated_task_categories_bind_to_native_executor`、`tests/test_frontend_engineering.py::test_frontend_e2e_scenarios_map_to_verification_capability`（本次复核均通过）。
- 残余：design/review/integration/documentation/packaging/release 仍无法原生执行，靠提示词引导改为实现任务。

### P0-3 增加真实项目运行环境 — 基本完成（范围受限）
- 实现：交付物为可运行 `python app.pyz`（`--serve` 真实本地 HTTP 服务、状态持久化、CSP、`--check` 功能校验、`--smoke` 冒烟、`--http-check` 真实 HTTP 重跑冻结用例）；L4 `service_probe.py` 在临时副本真实启动生成服务并探测 `/`、`/health` 与契约 `api_endpoints`，404/5xx/不可达判失败并归因模块；支持 Flask/FastAPI 默认端口提示与 `PYTHONPATH` 工作目录导入修复。
- 测试：`tests/test_layered_acceptance_loop.py`（服务启动、健康检查、API 500 拦截、修复后转 PASS）、`tests/test_native_delivery.py`、`tests/test_delivery_process_stream.py`、`tests/test_delivery_targets.py`。
- 残余：运行环境仅离线 `python-web/v1`（Python 标准库单进程 HTTP）；无数据库/多服务/容器/Node 运行时；入口与端口识别为静态启发式。

### P0-4 建立测试与自动修复闭环 — 主体完成
- 实现：宿主执行 L1–L5（编译、真实导入、单元测试、真实服务与 API、浏览器/E2E）；失败经 `repair.py` 归因到层/模块/节点并生成结构化修复任务（落库 `execution_repair_tasks`、`repair.diagnosed`/`repair.task.created` 事件、交付页展示）；定向撤回失败节点及下游后重跑，再执行全量 L1–L5 回归（`regression.started/completed`）；同签名熔断与 3 次尝试上限，最终失败 Run 标 `ACCEPTANCE_FAILED` 并保留报告；缺测试/缺服务验证也会生成修复任务（如 `L3_TESTS_MISSING`）。
- 测试：`tests/test_layered_acceptance_loop.py`（含闭环诊断→修复→全量回归与耗尽失败）、`tests/test_verification_rework_targeting.py`、`backend/tests/test_execution_rework.py`、`backend/tests/test_assembly_verify.py`（本次复核共 50 passed）。
- 残余：模块归因依赖路径/文本/契约 owner 启发式，复杂失败回退全量；修复动作由模型重写节点完成，非宿主自动生成并验证补丁；无真实 LLM 长跑验证。

### P1-1 动态预算与上下文管理 — 部分完成
- 已有：`compiler.node_budget` 按产物数/输入数/委派/前端动态派生调用次数、工具次数、token 与时长；`run_budget_limits` 随返工尝试放大；`Budget` 支持子会话预留、余额合并与透支；`_context_tokens`/`_output_token_cap`/`_over_context_limit` 统一 token 口径；`_compact_context` 超限时保留前两条消息与工作状态、保留最近读取结果、按阈值裁剪并发布 `agent.context.compacted`；重复读取结果折叠为引用 `agent.context.reused`。
- 测试：`backend/tests/test_execution_fixes.py`（预算派生/上限）、`tests/test_real_execution_runtime.py`（压缩与引用事件，该文件存在已知基线失败）。
- 差距：仍是静态系数估算（`TOKENS_PER_MODEL_CALL=12000`、`BYTES_PER_TOKEN=3`），无真实 tokenizer/按模型校准；压缩是确定性截断而非摘要；无在线耗时/成本自适应，无用量趋势面板。

### P1-2 增量执行与产物复用 — 部分完成
- 已有：节点级检查点恢复（`load_checkpoint` + `graph_runner` 跳过已完成节点、`run.checkpoint_restored`）；定向返工只撤回失败节点及下游，其余已验证据保留（`_rework_scope`/`retract_outputs`）；阶段输入经摘要校验复用（`stage_inputs`/sha256 CAS）；规划层增量重规划（`incremental_review` 仅评审差异）。
- 测试：`tests/test_execution_control.py`（checkpoint restored）、`tests/test_incremental_planning.py`、`tests/test_verification_rework_targeting.py`。
- 差距：没有跨 Run 的内容寻址产物缓存/记忆化（相同任务再次运行仍重新调用模型）；下游节点即使未变化也按依赖重跑；增量主要体现为断点恢复与定向重跑，不是通用产物复用。

### P1-3 原生前端工程支持 — 已改善（边界明确）
- 实现：`frontend/**/*.css|js|svg` 伴随源文件 + 宿主内联打包（单文件 64KB / 打包 192KB）；宿主虚拟资产（主题令牌、组件样式、`window.FS` 助手、契约 `FS_API` 客户端）；10 套对比度校验主题 + 需求关键词/种子确定性分散 + 页面级 `data-fs-theme`/`fs-accent` 覆盖；9 个可枚举组件模板（表格/图表/KPI/空状态等）；静态安全/CSS/JS/SVG 门禁。
- 测试：`tests/test_frontend_project.py`、`tests/test_frontend_engineering.py`、`tests/test_frontend_theme.py`（前端全套 38 passed）。
- 边界：不支持 TypeScript/Vite/npm 真实构建（安全模型禁止宿主执行模型代码）、ESM 与 defer/async 本地脚本受限、资产仅 SVG；无应用内浅深主题切换与组件快照画廊。

### P1-4 浏览器自动验收 — 已完成（缺失环境时明确跳过）
- 实现：`scripts/browser_probe.mjs` + `browser_audit.js`（零 npm 依赖，Node 22 内置 WebSocket 直连系统 Chrome/Edge CDP）与 `browser_verify.py`：控制台/未捕获异常/外链请求、375/768/1440 视口溢出、触控尺寸、对比度、a11y 结构、键盘焦点、能力交互探针、性能预算、截图与纯 Python PNG 视觉基线；`*.e2e.json` 纯数据场景（动作白名单 + 按 action mock）真实执行；失败映射到 L5 与前端/E2E 节点进入返工；接入组装验收与交付构建门禁。
- 测试：`tests/test_frontend_browser.py`、`tests/test_frontend_engineering.py`、`tests/test_frontend_theme.py`、`tests/test_layered_acceptance_loop.py`。
- 边界：仅 Chromium 系；可访问性为内置规则子集（未接完整 axe-core）；无浏览器/Node 时 SKIPPED（不伪装通过）；视觉基线需显式目录；交互探针为启发式选择器；无运行中逐层实时面板。

## 综合判断

- 「消除模块不兼容 / 保证规划可执行 / 自动启动生成软件 / 自行解决 Bug」四个 P0 目标都已有宿主侧强制机制与回归测试，可视为**已改善并落地**（P0-3 的运行环境范围限于离线 Python Web）。
- P1 中前端工程与浏览器验收已就绪；**动态预算/上下文管理**与**增量执行/产物复用**属于部分实现：基础机制存在且有效，但离「按模型与实时用量自适应」「跨 Run 内容寻址复用」仍有明确差距，是下一阶段最值得投入的两项。
