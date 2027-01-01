# 评分追优优化报告（对接五项标准）

日期：2027-01-01

## 本轮目标

在第一轮多模块契约与前端能力基础上，继续补齐影响“前端工程、自动测试修复、系统集成、自主交付”评分的可执行能力：前端语法检查、定向返工、交付阶段契约门禁与规模配置。

## 完成内容

### 1. 前端工程与验证增强
- 新增 `backend/execution/frontend_lint.py`：
  - 提取内联 CSS/JS；校验 CSS 花括号、字符串、注释配对（`FRONTEND_CSS_SYNTAX`）；
  - 宿主机存在 Node.js 时使用 `node --check` 检查内联 JavaScript 语法（`FRONTEND_JS_SYNTAX`）；
  - 无 Node 环境时自动跳过并回退静态检查，不阻断其他平台。
- `backend/execution/frontend_source.py`：拒绝 `eval(`、`new Function(`、`document.write(` 等不安全内联脚本（`HTML_UNSAFE_SCRIPT`）。
- `backend/execution/real_runtime.py`：节点提交验收自动运行结构检查 + 前端 lint；修复反馈直接进入模型修复循环。
- `backend/execution/delivery_build.py`：构建打包前复检前端 lint，语法错误拒绝生成交付包。

### 2. 自动测试与定向修复
- `backend/execution/rework.py` 新增 `failure_nodes`：
  - 从编译输出、unittest 回溯、契约失败包信息定位失败产出的节点；
  - 仅映射到测试文件或无法定位时回退全量返工，避免漏修实现缺陷。
- `backend/execution/contract_verify.py`：契约失败时从断言消息提取失败工作包并映射对应节点 `node_ids`。
- `backend/execution/service.py`：组装验收返回的 `node_ids` 改为定向节点集合（定位失败则回退全体），使返工只重跑受影响节点及下游。

### 3. 系统自动集成增强
- 新增 `delivery_build._contract_issues`：
  - 将冻结工程契约与源码映射写入交付配置 `interface_contract`；
  - 在候选修复检查、正式检查与构建阶段运行跨模块契约测试，失败时返回 `CONTRACT_TESTS_FAILED` 并回传断言信息；
  - 构建门禁防止接口契约破坏的交付包流出。
- `backend/execution/delivery_profile.py` 根据 IR 中工作包归属与交付源文件映射生成 `package_files` 与契约投影。

### 4. 中型项目规模与并行
- `staged_contracts.py`：工作包上限 12 → 16，每包任务上限 18 → 24。
- `staged.py`：分阶段并行生成度可通过 `FLOWSTUDIO_PLANNING_PARALLELISM` 配置（1..4，默认保持 2）。

### 5. 测试
- 新增 `tests/test_frontend_lint.py`：富页面合法通过、CSS 括号错误、不安全内联脚本、Node 可用时 JS 语法错误拦截。
- 新增 `tests/test_verification_rework_targeting.py`：编译错误/契约包失败/unittest 回溯映射、测试文件回退、无定位回退。
- 扩展 `tests/test_module_collaboration.py`：契约失败节点定位、交付构建契约门禁正反用例。
- 回归结果：
  - 前端/契约/返工/工作流/执行修复核心集合：**116 passed**
  - 执行运行时契约与前端相关用例：**4 passed**
  - 交付目标配置回归：**通过**

### 6. 多文件前端工程与宿主虚拟资产（补齐前端工程缺口）
- 新增 `backend/execution/frontend_assets.py`：统一设计令牌（浅/深主题）、可访问组件样式与安全 DOM/轮播/对话框/网格助手 `window.FS`。
- 新增 `backend/execution/frontend_contract.py`：从冻结工程契约生成 action 目录与 `frontend/api-client.js` 虚拟客户端（`window.FS_API.call/list/describe`，统一走 `POST /api/action` 并校验必填字段）。
- 新增 `backend/execution/frontend_project.py`：支持 `frontend.html` 引用 `frontend/**/*.css|js|svg` 伴随源文件或虚拟资产，宿主内联打包为单页自包含 HTML（单文件 64KB、打包后 192KB 上限），校验路径/大小/外部引用/保留资产/SVG 安全/未使用资产警告。
- 执行工具提交、规划产物规则、交付配置与构建链路全部接入多文件打包与契约客户端注入；交付配置与规划校验允许同一前端节点交付伴随文件，拒绝混入 Python 产物或跨节点伴随文件。
- 新增 `tests/test_frontend_project.py`：多文件打包、虚拟资产与 API 客户端、缺失/外部/保留/未使用资产诊断、契约 action 目录、执行节点多文件提交、多文件交付构建与 HTTP 冒烟、交付配置与规划规则约束；前端/契约/返工回归 **36 passed**。

### 7. 真实无头浏览器验收与前端 E2E 场景闭环
- 新增 `backend/execution/browser_verify.py`、`backend/execution/frontend_e2e.py` 与 `scripts/browser_probe.mjs` / `browser_audit.js`：通过 Node 内置 WebSocket 驱动系统 Chrome/Edge DevTools 协议，无需 npm 依赖。
- 浏览器验收覆盖：控制台与未捕获异常、外部网络请求、375/768/1440 视口布局溢出、触控尺寸、对比度、可访问性、键盘焦点、能力交互探针、性能预算、截图与视觉基线差异（纯 Python PNG 解析）。
- 前端 E2E 场景为纯数据 JSON（`*.e2e.json`，schema `frontend-e2e/v1`），限制动作与字段白名单、可按 action 配置 mock，在真实浏览器逐条执行并把失败映射回前端与 E2E 节点。
- 执行工具提交校验 E2E 场景 schema；组装验收、交付检查与构建阶段接入浏览器门禁；组装失败节点定位包含浏览器失败产物归属。
- 修复移动视口模拟下布局视口可能被内容撑宽导致横向溢出漏报的问题：溢出与触控审计改为对照请求的设备宽度；并修复探针 Node 进程退出延迟与 `_browser_verification` 返回值解包问题。
- 补充 `tests/test_frontend_engineering.py`（质量门禁正反例、伴随文件安全、契约 action 拦截、E2E 能力映射、多文件契约页面真实浏览器 E2E）与 `docs/reports/frontend-engineering-report.md`（含客观性评分 3/10 → 7.5/10）。
- 新增 `tests/test_frontend_browser.py`（真实浏览器正反验收、E2E 通过/失败/非法 schema、节点归因、交付门禁、运行时 E2E 提交校验），6 项全部通过。

## 仍存在的限制（离稳定 8 分的距离）

1. 前端已支持 `frontend/**` 伴随源文件、宿主虚拟资产与真实无头浏览器验收，但仍受安全模型约束不支持 TypeScript/Vite/npm 真实构建、ES Module 与完整 axe-core 规则集；视觉基线需显式配置目录，浏览器/Node 缺失时浏览器门禁跳过，详见 `docs/reports/frontend-engineering-report.md`。
2. 契约测试验证接口归属、唯一性、函数参数名/顺序，不验证返回字段运行时形状与业务语义。
3. 交付自动修复仍受验证代理默认关闭、返工最多 3 次与同签名熔断限制；系统集成仍仅支持离线 `python-web/v1`（无数据库/多服务/部署 Profile）。
4. 自主交付的签收、冻结、启动、最终验收门禁仍保留人工确认；尚无自动验收策略、多模型容错与成本面板。
5. Windows 环境 SQLite 偶发 `readonly database` 抖动仍存在，影响整套测试稳定性，非本次业务逻辑引入。
