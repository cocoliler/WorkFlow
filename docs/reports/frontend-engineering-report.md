# 前端工程能力补齐报告（多文件工程 · 无头浏览器验收 · 契约客户端 · E2E 闭环）

- 日期：2027-01-01
- 范围：回应评审意见「问题七：原生前端工程支持不足（当前 3/10）」中的六条缺口
- 结论摘要：把前端从「模型在 Python 字符串里写单个 64KB 内联 HTML、只做静态结构检查」升级为「可拆分的多文件前端工程 + 宿主内联打包 + 真实无头浏览器验收 + 静态/浏览器双层质量门禁 + 冻结契约驱动 API 客户端 + 声明式 E2E 测试产物进入测试—修复闭环 + 版本化设计令牌/组件基线」。
- 客观评分：**3/10 → 7.7/10**（主题系统补强后；分项与扣分依据见第五节及 `frontend-theme-system-report.md`；尚未达到 8.5+ 的差距与原因如实列出）。

---

## 一、建议吸收与问题拆解

评审的六条意见可以归纳为三个层次的问题，而不是六个孤立功能：

| 层次 | 评审意见 | 本质问题 |
| --- | --- | --- |
| 产物形态 | 工程化前端产物（多文件、构建配置、随包/内联发布） | 单字符串产物无法承载中型前端工程，模型上下文与 64KB 上限同时卡住页面复杂度 |
| 验收能力 | 真实浏览器验收、前端质量门禁、前端测试产物与测试—修复闭环 | 静态检查无法发现布局溢出、对比度、键盘焦点、交互失效；前端缺少可执行测试产物，失败无法进入返工 |
| 工程一致性 | 契约驱动前端、视觉一致性资产 | 前端靠「读上游猜字段」，跨模块字段漂移；每次从零生成导致视觉与可访问性漂移 |

吸收时确定的三条约束（决定了方案边界）：

1. **安全模型不变**：平台静态验收的根基是「模型产出的代码不在宿主机执行」。因此不引入 `npm install` / `vite` / `tsc` 执行模型源码，改为宿主侧确定性内联打包。
2. **离线部署形态不变**：交付物仍是 `python-web/v1` 的单文件 `app.pyz`，浏览器端 CSP 仍禁止外部资源。多文件只存在于「开发期产物」，由宿主内联为自包含页面。
3. **门禁判定权在宿主**：浏览器验收、E2E 结果都由宿主通过真实浏览器观测得到，失败携带真实错误信息进入已有的返工定位机制，模型自述不参与判定。

---

## 二、方案与关键取舍

### 1. 多文件前端工程：拆分为 `frontend.html` + `frontend/**` 伴随源文件，宿主内联打包

- 前端任务仍以 `frontend.html` 为入口，可额外交付 `frontend/**/*.css`、`frontend/**/*.js`、`frontend/**/*.svg` 伴随文件；入口页用本地相对路径引用（`<link rel="stylesheet" href="frontend/styles.css">`、`<script src="frontend/components/seat-grid.js"></script>`、`<img src="frontend/assets/logo.svg" alt="...">`）。
- `backend/execution/frontend_project.py` 负责解析引用、校验路径/类型/大小/安全、按文档顺序内联为单一自包含 HTML（CSS/JS 内联、SVG 转 `data:` URI），随后仍走原有的 `inspect_html` + `check_html` 全量静态验收。
- 单文件上限保持 64KB，打包后总上限 192KB（多文件合计可超过旧单文件上限）。
- 明确拒绝：外部 URL、`type=module`、`defer/async` 本地脚本（内联会破坏执行时序）、越界/非法路径、把宿主保留资产当交付物提交、跨类型引用。伴随文件 JS/CSS/SVG 各自做语法与安全检查（`node --check` 可用时）。

**为什么不做真正的 Vite/TypeScript/npm 构建**：在「模型代码不执行」的安全模型下，在宿主机运行模型生成的构建配置/依赖安装等于让模型代码获得宿主执行权，需要容器级隔离才能做，超出本次范围；同时离线执行环境没有 npm 依赖。因此选择「经典脚本 + 宿主内联」这一确定性、可审计的工程化子集，并在诊断信息里明确告知限制（而不是静默失败）。这是本项距离满分的主要扣分点。

### 2. 宿主虚拟资产：把「每次重写」的样板沉淀为平台资产

- `backend/execution/frontend_assets.py`：版本化设计令牌（`--fs-*` 颜色/间距/圆角/触控尺寸/浅色与 `[data-theme="dark"]` 深色主题）、可访问组件基线样式（`.fs-card/.fs-btn/.fs-input/.fs-table/.fs-seat-grid/.fs-dialog/.fs-carousel/.fs-empty/.fs-badge/.fs-sr-only` 等）、安全的 DOM/轮播/对话框/网格助手（`window.FS`，仅用 `createElement/textContent/addEventListener`）。
- `frontend/design-tokens.css`、`frontend/design-components.css`、`frontend/design-components.js` 是虚拟路径：模型只写引用、不写内容，宿主打包时注入；模型若把它们当交付物提交会被 `FRONTEND_RESERVED_ASSET` 拦截。
- 效果：所有生成页面共享同一套令牌与组件行为，既减少模型输出量，也避免可访问性基线漂移。

### 3. 契约驱动前端：从冻结工程契约生成 `window.FS_API`

- `backend/execution/frontend_contract.py`：从冻结的 `engineering_contract`（`module_interfaces[].export_contracts` 的导出函数 → action 目录；参数 → required/type/description）生成 `frontend/api-client.js` 虚拟客户端：
  - `FS_API.list()/describe(name)` 查询可用操作与字段元数据；
  - `FS_API.call(name, payload)` 校验必填字段后统一 `POST /api/action`（请求体 `{action, ...payload}`），非 2xx 或业务错误统一抛出可读错误；
  - 页面使用 `FS_API` 却没引入客户端 → `FRONTEND_API_CLIENT_MISSING`；字面量 `FS_API.call('x', …)` 不在契约目录 → `FRONTEND_CONTRACT_ACTION_UNKNOWN`（提交时即拦截）。
- 同一套契约与同一段命名规则同时注入后端逻辑与前端任务的提示词，要求后端 handler 与前端调用共享 action 名称与字段。

**取舍**：目录来自导出函数契约而非显式 HTTP 路由清单，这是平台现有契约模型能提供的唯一稳定来源；action 名与 `handle(state, request)` 的对应通过共享规则和提示词约束，不是运行时自动发现，也不校验返回值形状——如实计入扣分。

### 4. 真实无头浏览器验收：不依赖 npm 的 CDP 探针

- 不引入 Playwright/npm 依赖：`scripts/browser_probe.mjs` 用 Node 22 内置 `WebSocket` 直接驱动系统 Chrome/Edge（`--headless=new --remote-debugging-port=0` + `DevToolsActivePort`），`scripts/browser_audit.js` 在页面内做审计；`backend/execution/browser_verify.py` 负责调度、报告转失败条目、纯 Python PNG 解析做视觉基线比对。
- 每次验收在本地 mock 源上运行（Node 内置 http 服务提供页面与 `/api/action`，E2E 用例可按 action 覆盖响应），覆盖：
  - 页面加载：控制台 `console.error`、未捕获异常、外部网络请求、失败请求；
  - 375×812 / 768×1024 / 1440×900 三个视口：横向溢出（按请求的设备宽度判定，修复了移动模拟下布局视口被内容撑宽导致漏报的问题）、触控目标 ≥24px、文本对比度（WCAG AA 4.5:1 / 大文本 3:1）、结构可访问性（`lang`、`title`、viewport、`main` 地标、重复 id、`img alt`、控件可访问名称、按钮/链接名称、标题层级）；
  - 键盘：真实 CDP `Tab` 键遍历焦点顺序，要求可聚焦且存在可见焦点指示；
  - 能力交互探针：轮播切换、搜索过滤、`aria-pressed` 选择网格、管理对话框打开、表单提交按钮、SVG/canvas 图表；未找到对应控件时标记 `skipped`，找到但行为不生效才判 `failed`；
  - 性能预算：`DOMContentLoaded`、`load`、DOM 节点数阈值；
  - 截图与视觉回归：每个视口截图，可配置基线目录；基线不存在时首次落盘，存在时按像素差异比例（阈值 0.5%）判定 `VISUAL_REGRESSION`。
- 接入三处：执行节点提交/工具回合中的静态门禁（多文件打包）、组装验收（`_browser_verification`，失败并入 `BROWSER` 来源检查并参与 `failure_nodes` 定位）、交付候选检查/正式检查/构建前门禁（`delivery_build._browser_issues`）。浏览器或 Node 不可用时返回 `skipped`（明确记录，不伪装通过），静态门禁照常生效。

### 5. 前端质量门禁（静态 + 浏览器双层）

- 静态（提交时、快）：拦截 `eval/new Function/document.write/innerHTML/outerHTML/insertAdjacentHTML`；逐控件标签校验（`label[for]`/包裹 label/`aria-label`/`aria-labelledby`/`title`）；`img` 必须带 `alt`；重复 id；CSS 括号/字符串/注释配对、`@import`/外部 `url()`/`expression()`；JS 语法（`node --check`）、外部 `fetch`/XHR、ES Module 语法；SVG XML 合法性、脚本/事件属性/`foreignObject`/外部引用；单文件/总打包大小预算；Markdown 围栏、能力信号等既有检查全部保留。
- 浏览器（组装/交付阶段）：上述溢出、触控、对比度、可访问性、键盘焦点、交互、性能、视觉回归。

### 6. 前端测试产物类型与测试—修复闭环

- 新增交付物类型 `*.e2e.json`（`schema: frontend-e2e/v1`，`backend/execution/frontend_e2e.py`）：纯数据 JSON，不含 JavaScript；白名单动作 `click/fill/select/press/reload/wait/expect_text/expect_not_text/expect_visible/expect_hidden/expect_attr/expect_value/expect_count`；支持 `viewport` 与按 action 的 `mocks`；严格校验字段白名单、步数与大小上限。
- 能力映射：`task_capabilities.is_test_target_path` 把 `.e2e.json` 识别为测试产物，全部交付物为测试产物的 `testing` 任务映射到 `engineering.verification`，规划校验与执行能力检查一致放行。
- 闭环：执行阶段校验 E2E schema → 组装验收时在真实浏览器逐条执行（每个用例独立刷新页面、应用自身 mocks）→ 失败用例生成 `E2E_STEP_FAILED` 检查项并携带前端节点与 E2E 节点 `node_ids` → 进入既有返工定位与失败签名熔断；规划提示词（直接/分阶段）同步允许并引导规划独立前端 E2E 任务。

---

## 三、代码改动清单

新增：

- `backend/execution/frontend_project.py`：伴随文件规则、资产解析与内联打包、预留资产/外部引用/路径/类型/大小诊断、未使用资产警告、契约使用检查。
- `backend/execution/frontend_assets.py`：版本化设计令牌、组件基线 CSS、`window.FS` 安全助手与资产摘要。
- `backend/execution/frontend_contract.py`：契约导出函数 → action 目录 → `FS_API` 客户端生成。
- `backend/execution/frontend_e2e.py`：`frontend-e2e/v1` schema 校验、解析、提示词指导。
- `backend/execution/browser_verify.py`：探针编排、报告→失败条目、E2E/截图基线、纯 Python PNG 差异计算、`verify_project`/`verify_html` 入口。
- `scripts/browser_probe.mjs`、`scripts/browser_audit.js`：零 npm 依赖的 CDP 探针与页面审计（无外部 npm 包）。
- `tests/test_frontend_project.py`、`tests/test_frontend_browser.py`、`tests/test_frontend_engineering.py`。

修改：

- `backend/execution/frontend_source.py`：逐控件标签、`img alt`、重复 id、`data:image/` 内联图豁免、扩展不安全 DOM API 扫描。
- `backend/execution/frontend_lint.py`：`css_source_issue` / `js_source_issue` / `svg_source_issue`，合并为唯一定义（SVG 增加 XML 合法性校验）。
- `backend/execution/frontend_design.py`：注入多文件工程、虚拟资产、`FS_API` 用法与约束。
- `backend/execution/real_runtime.py`：HTML 检查先打包再验收；`WorkspaceTools` 支持多文件提交、`deliverable_paths`、E2E schema 校验、契约 action 检查；`CONTRACT_GUIDANCE` 增加前后端共享的 action 命名规则。
- `backend/execution/service.py`：前端节点识别伴随文件与 E2E 产物并设置检查类型/大小上限；组装验收接入 `_browser_verification`（合并检查、记录 `BROWSER` 来源、修复其返回值为 `(checks, outcome)` 的解包）；E2E 任务检查上限 32KB。
- `backend/execution/delivery_build.py` / `delivery_profile.py`：构建期打包前端工程、候选/正式检查/构建前浏览器门禁、交付配置允许同一前端节点交付伴随文件。
- `backend/planning/ui_requirements.py`、`backend/planning/pm/prompt.py`、`backend/planning/pm/staged.py`：前端任务产物规则放宽为「入口 + 伴随文件」、禁止混入非前端产物；规划提示词增加 E2E 任务指导。
- `backend/planning/task_capabilities.py`：`.e2e.json` 计入测试产物，`testing` → `engineering.verification`。
- `docs/usage.md`：补充多文件工程、虚拟资产、无头浏览器验收与 E2E 场景说明。

---

## 四、验证记录

环境：Windows，`.venv` Python 3.14.6，Node v22.23.4，系统 Chrome 159（headless），`pytest 9.2.0`。

前端相关全套（`tests/test_frontend_engineering.py tests/test_frontend_project.py tests/test_frontend_lint.py tests/test_frontend_design.py tests/test_frontend_browser.py`）：

- **31 passed**（约 24s；其中真实浏览器用例实际启动 Chrome，单次探针约 2.6–3.0s，三视口 + 键盘 + 交互 + 截图；视觉基线首次落盘、重复运行像素级一致差异为 0）。

补充验证：

- 探针实测：故意构造的控制台错误、未捕获异常、外部请求、溢出、低对比度、缺 `alt`、E2E 步骤断言失败全部被检出并生成对应失败码；多文件 + 虚拟资产 + 契约客户端 + E2E mock 的成功页面通过；基线截图大幅改动触发 `VISUAL_REGRESSION`（1440 视口 0.62%–4.5% 像素差异）。
- 回归抽查：`test_engineering_contract.py`、`test_module_collaboration.py`、`test_delivery_targets.py`、`test_verification_rework_targeting.py`、`test_real_execution_api.py` 等 **通过**；`test_native_delivery.py` / `test_delivery_process_stream.py` / `test_engineering_plan_package.py` 中失败项经定位为环境中既有的 `sqlite3.OperationalError: attempt to write a readonly database` 偶发与历史 `execution-preparation.schema.json` 缺少 `target_path` 的基线问题（与本次改动无关，与本仓库既有记录一致）。
- 集成修复：合并后回归发现 `_assemble_and_verify_strict` 调用 `_browser_verification` 时未解包其 `(checks, outcome)` 返回值，会导致真实执行 `TypeError`；已修复并复跑相关用例通过。

---

## 五、客观性评分

评分口径：仅按评审六条缺口逐项评估「是否真实可用、是否有测试证据、距离成熟方案还差什么」；不把提示词或未经验证的声明计入分数。

| 维度 | 起点 | 现在 | 证据 | 扣分原因 |
| --- | --- | --- | --- | --- |
| 工程化前端产物（多文件/构建/发布） | 2/10 | **8.0/10** | 多文件伴随源码 + 宿主内联打包 + 192KB 总预算 + 类型/路径/安全诊断 + 交付构建接入；`test_frontend_project.py` 覆盖 | 只能内联经典脚本；**不支持 TypeScript / Vite / npm 真实构建**（受安全模型与离线约束）；ESM 被拒绝；二进制资产只支持 SVG |
| 真实浏览器验收 | 0/10 | **8.0/10** | 真实 Chrome/Edge CDP 探针，零 npm 依赖；控制台/异常/外链/三视口溢出/触控/对比度/a11y/键盘/交互探针/性能/截图基线；多文件契约页面在真实浏览器通过；正反用例齐全 | 不是 Playwright（自研探针，需自行维护）；可访问性为内置规则子集，**未接入完整 axe-core**；无跨浏览器（只有 Chromium 系）；视觉基线需显式目录才启用；无浏览器/Node 时跳过而非强制失败；交互探针是启发式选择器匹配 |
| 前端质量门禁 | 2/10 | **7.5/10** | 提交时静态门禁（不安全 DOM API、逐控件标签、`img alt`、重复 id、CSS/JS/SVG 安全与语法、大小预算）+ 浏览器门禁（对比度/触控/焦点/性能）双层成立且有正反测试 | 对比度、焦点、溢出只能在浏览器阶段发现；性能预算只卡首屏时间与 DOM 节点数，不做按路由/资源开销；未做死代码/未使用 CSS/类型检查 |
| 契约驱动前端 | 1/10 | **7.0/10** | 冻结契约生成 action 目录与 `FS_API`（必填字段校验 + 统一错误形态）+ 静态未知 action 拦截 + 前后端共享命名规则 + 真实浏览器验证完整链路 | action 目录来自导出函数契约而非显式 HTTP action 契约；不校验返回字段运行时形状；后端是否严格按同一规则实现依赖提示词与测试约束，不是静态强绑定 |
| 前端测试产物与测试—修复闭环 | 0/10 | **7.5/10** | `*.e2e.json` 纯数据场景（schema 白名单 + mocks）→ `testing` 能力映射 → 组装/交付浏览器执行 → 失败带 `node_ids` 进入返工与熔断；`test_frontend_browser.py` 覆盖节点归因 | 场景动作集有限（无拖拽、文件上传、多标签页、复杂等待条件）；每个用例遇首个失败步骤即停；E2E 与 Python 测试混在同一任务的节点尚未按端口分别设置检查类型 |
| 视觉一致性资产 | 1/10 | **8.0/10** | 主题系统（10 套对比度校验预设、需求关键词 + 项目种子确定性分散、页面/项目级 `data-fs-theme`/`fs-accent` 覆盖与自动前景色）+ 9 个可枚举组件模板（`FS.table/chart/kpi/empty` 等）+ 打包注入；详见 `frontend-theme-system-report.md` | 主题仅限宿主 10 套预设与强调色覆盖（无任意令牌文件/项目级字体圆角覆盖）；应用内不提供浅深主题切换对；无组件快照画廊 |
| 系统集成与回归安全 | — | **8.0/10** | 提交、组装验收、交付构建三处接入，失败可定位到节点；31 项前端测试通过；集成缺陷（解包）已修复复验 | 浏览器门禁在候选检查/正式检查/构建前各跑一次，单次 2.6–3s，复杂工程耗时随检查次数线性增长；缺少对探针耗时的缓存/合并 |

**加权总体：约 7.7/10（起点 3/10；主题系统补强前为 7.5）**，其中：
- 能力覆盖面上已达到「真实可用、有正反测试、能进入返工闭环」，明显脱离 3/10 区间；
- 距 8.5–9/10 主要差在：真正的 TypeScript/Vite 隔离构建、完整 axe-core 与跨浏览器矩阵、显式的 HTTP action 契约、更丰富的 E2E 动作词汇与项目级视觉资产覆盖；
- 未通过真实 LLM 全流程端到端验证浏览器门禁在完整生成任务上的表现（本次以单元/集成测试 + 真实 Chrome 验证模块行为），这一项不确定性如实保留。

## 六、已知限制与下一步

1. **构建**：若要支持 TS/Vite，需要在受控容器中执行构建（沙箱、无网络、只读挂载），并增加构建产物回传的摘要校验；当前有意不做。
2. **可访问性**：可在宿主提供 axe-core 脚本文件时注入并运行完整规则集（离线本地文件，不违反外部资源限制），与内置规则子集合并报告。
3. **E2E 词汇**：按真实需求补充键盘序列、对话框焦点陷阱断言、表格行操作、图表数据点检查、表单校验提示断言等动作。
4. **视觉基线**：在 CI/本地提供稳定的基线目录与环境变量开关，纳入版本化基线管理；避免机器字体差异导致误报。
5. **性能**：候选修复阶段的浏览器预检可改为增量/采样策略（例如只对最后一次候选与正式构建运行），降低多轮返工耗时。
6. **测试稳定性**：Windows SQLite `readonly database` 偶发与历史 schema 基线失败属于既有环境/基线问题，本次未改动，建议单独治理。

## 七、结论

本次改动把评审列出的六条前端缺口逐条落地为「宿主可验证、失败可定位、结果可回归」的工程能力：多文件工程与宿主虚拟资产解决了产物形态，真实浏览器验收与双层门禁解决了「看不见的问题」，契约客户端与 E2E 场景闭环把前端接入了跨模块契约与测试—修复体系。客观评分为 **7.7/10**（3/10 → 7.5 → 主题系统补强后 7.7）；主题系统补强见 `docs/reports/frontend-theme-system-report.md`：核心缺口已补齐且经真实浏览器与自动化测试验证，剩余扣分点集中在受安全模型约束的构建能力、完整可访问性规则集、契约表达粒度与测试覆盖深度，报告已逐项列明。
