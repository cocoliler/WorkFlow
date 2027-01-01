# 前端主题系统与组件模板库补强报告（解决「默认主题千篇一律」）

- 日期：2027-01-01
- 触发问题：上一份评分表指出「视觉一致性资产 1 → 7.0」的扣分点为「仅一套默认主题；组件模板偏样式与通用行为，未形成表格/图表/空状态等可枚举模板库与项目级覆盖」。
- 目标：让生成的每个项目都有与其需求匹配、彼此不同、且通过可访问性校验的视觉主题；同时把重复手写的组件沉淀为可枚举模板。

---

## 一、问题拆解与方案

### 1. 为什么会千篇一律

原来的 `frontend/design-tokens.css` 只有**一套固定浅色令牌**（加一个未被使用的 `[data-theme=dark]` 变量块），无论项目是影院票务、森林农场还是精品时尚，页面都拿到同一组颜色、圆角与字体；组件也只有少量样式类和一个通用 JS 助手，表格/图表/空状态仍靠模型每次手写，既容易漂移，也难以枚举和验收。

### 2. 方案：主题目录 + 确定性主题解析 + 项目级覆盖 + 模板库

**A. 10 套对比度校验的主题预设（`backend/execution/frontend_assets.py`）**

- 浅色 7 套：`slate` 中性石板、`terracotta` 暖陶橙、`forest` 森系绿、`ocean` 海蓝、`plum` 梅紫、`paper` 纸本墨（衬线字体 + 小圆角）、`blossom` 柔粉。
- 深色 3 套：`cinema` 影院黑金、`midnight` 午夜靛蓝、`noir` 极简黑白。
- 每套包含完整令牌：`bg/surface/surface_alt/ink/muted/line/accent/accent_ink/success/warning/danger/danger_ink`、4 色图表色板 `chart-1..4`、圆角、阴影、字体栈；测试逐项校验 WCAG AA 对比度（正文与弱化文本 ≥4.5:1、主文本 ≥7:1、强调色前景/背景 ≥4.5:1、状态色/危险按钮前景 ≥4.5:1）。

**B. 项目主题如何确定（不是随机换色）**

解析优先级（`frontend_project.resolve_theme`）：

1. **页面显式声明**：`<html data-fs-theme="cinema">` 或 `<meta name="fs-theme" content="cinema">`（未知主题报 `FRONTEND_THEME_UNKNOWN` 并列出可用主题）。
2. **上下文主题**：调用方传入的 `theme`（如 `ui_design.theme`）。
3. **需求/契约关键词**：`select_theme` 按优先级匹配（影院/电影/深色→cinema；午夜/赛博/电竞→midnight；黑金/奢华/时尚→noir；森林/自然/生态→forest；暖色/餐饮/咖啡/手作→terracotta；海洋/旅行/医疗→ocean；艺术/美妆/婚庆→plum；母婴/宠物/甜品→blossom；纸本/出版/阅读/极简→paper），同时支持显式写法如「主题：plum」。
4. **项目种子确定性分散**：没有任何主题词时，用项目内容（签收文本 / 冻结契约）的 SHA-256 在浅色主题族中稳定选一套——同一项目每次生成一致，不同项目大概率不同，从机制上消除「所有项目共用一个默认主题」。

`ui_design_context` 新增 `theme`（主题 id/标签/明暗/来源/依据）进入规划与执行提示词；执行指导语会写明「Resolved project theme: <id>」，并指引模型引用宿主令牌或声明主题 meta。

**C. 项目级覆盖（品牌强调色与主题固定）**

- 页面可用 `<html data-fs-theme="ocean" data-fs-accent="#0f766e">` 或 `<meta name="fs-accent" content="#rrggbb">` 覆盖；宿主校验 `#rrggbb` 格式、按亮度自动选择 `--fs-accent-ink`（白或深墨）并校验对比度 ≥4.5:1，对比度不足或格式错误报 `FRONTEND_THEME_INVALID`，不会静默产出不可读页面。
- `frontend/design-tokens.css` 由打包器按解析出的主题**每次渲染**（而非固定文件），`asset_digests(theme)` 可按主题审计资产摘要。

**D. 可枚举组件模板库（CSS 类 + `window.FS` 渲染助手）**

| 模板 | 入口 | 可访问性要点 |
| --- | --- | --- |
| 数据表格 | `FS.table(el, {caption, columns, rows, emptyText})` / `.fs-table-wrap .fs-table` | 表头 `scope=col`、caption、空数据自动切换空状态、窄屏横向滚动容器 |
| 图表 | `FS.chart(el, {type: 'bar'|'line'|'donut', title, labels, values})` / `.fs-chart` | `role=img` + 完整文本 `aria-label`、图例清单、`<details>` 数据表替代、颜色走 `--fs-chart-*` |
| 指标卡 | `FS.kpi(el, [{label, value, hint}])` / `.fs-kpi-grid .fs-kpi` | 语义 `article` + 标题层级 |
| 空状态 | `FS.empty(el, {title, message, actionLabel, onAction})` / `.fs-empty` | 标题 + 说明 + 可选操作按钮 |
| 载入态 | `FS.setBusy(button, busy, label)` | `disabled` + `aria-busy` + 文案切换 |
| 原有轮播/弹窗/选择网格/轻提示/表单 | `FS.carousel`、`FS.bindDialogs/openDialog/closeDialog`、`FS.rovingGrid`、`FS.toast`、`.fs-field/.fs-input/...` | 沿用上一轮实现，全部仅用 `createElement/textContent`，通过 `js_source_issue` 安全门禁 |

指导语逐项列出模板 API 与主题覆盖方式（`frontend_design.py` `_THEME_AND_TEMPLATES_GUIDANCE`，总指导长度 9.5KB < 16KB 上限），并修正能力手册中「在 :root 自定义全部颜色」的旧说法为「消费宿主主题令牌，不硬编码调色板」。

**E. 与既有门禁/契约的一致性**

- 无需改动服务编排与交付构建：打包器在所有路径（提交校验、组装浏览器验收、交付构建）都以同一 `contract` 与页面声明解析主题，因此三处 `frontend/design-tokens.css` 渲染结果一致；页面显式 `data-fs-theme`/`fs-theme` 则三处都以其为准。
- 浏览器验收自然覆盖主题：深色 `cinema` 页面通过对比度、可访问性、交互与 E2E 验收（测试见下）。

---

## 二、改动清单

- `backend/execution/frontend_assets.py`（重写，v1.0 → v2.0）：10 套主题预设目录、`select_theme`、`theme_tokens`、`contrast_ratio`/`accent_ink_for`、`render_tokens_css`、体积化 `--fs-chart-1..4`，组件样式与 `window.FS` 新增 `table/chart/kpi/empty/setBusy`，`COMPONENT_TEMPLATES` 可枚举模板目录，`asset_digests(theme)`。
- `backend/execution/frontend_project.py`：`resolve_theme`（页面声明 > 显式上下文 > 契约关键词/种子）、`_page_theme_declarations`、`virtual_sources` 按主题渲染令牌、`bundle_project`/`bundle_from_files` 新增 `theme` 参数并返回 `theme` 解析信息、`FRONTEND_THEME_UNKNOWN`/`FRONTEND_THEME_INVALID` 诊断。
- `backend/planning/ui_requirements.py`：`ui_design_context` 新增 `theme`（签收主题词驱动，无主题词时按签收文本确定性分散）。
- `backend/execution/frontend_design.py`：基础指导与能力手册改为「消费宿主主题令牌」，新增主题/模板库指导（项目主题、10 个预设 id、`data-fs-theme`/`fs-accent` 覆盖、9 个组件模板 API）。
- `docs/usage.md`：更新宿主虚拟资产、主题预设、覆盖方式与组件模板说明。
- `tests/test_frontend_theme.py`（新增 7 项）：全预设令牌对比度校验；主题关键词/确定性分布/显式优先；按主题渲染与强调色覆盖/自动前景；页面 `data-fs-theme`/meta/未知主题/非法强调色诊断；契约关键词与上下文选择及页面优先；`ui_design_context` 主题与指导语模板枚举（<16KB）；真实浏览器中原生渲染 `cinema` 深色主题页面（`FS.kpi`/`FS.chart`/`FS.table`/`FS.empty`/`FS.toast`），通过对比度/可访问性/交互验收并跑通「刷新后空状态」E2E 场景。

---

## 三、验证结果

- `tests/test_frontend_theme.py`：**7 passed**（含真实 Chrome 深色主题页面 + E2E，约 7s）
- 前端全套（theme / engineering / project / lint / design / browser）：**38 passed**（约 34s）
- 真实浏览器实测：`cinema` 深色主题页面三个视口无溢出、对比度与可访问性通过、`analytics_dashboard` 交互探针通过（识别 `FS.chart` 生成的 SVG 图形）、E2E 用例两段断言通过。
- 主题分布抽样：30 个不同项目种子在浅色主题族中产生 ≥4 种主题；10 条主题词样例全部命中预期预设。

---

## 四、客观性评分（本次补强）

| 维度 | 补强前 | 补强后 | 依据与扣分 |
| --- | --- | --- | --- |
| 视觉一致性资产 | 7.0/10 | **8.0/10** | 10 套对比度校验主题 + 需求驱动/种子分散的主题解析 + 项目级主题与强调色覆盖（自动前景色、非法拦截）+ 9 个可枚举组件模板（表格/图表/KPI/空状态/载入态等）并接入真实浏览器验收。扣分：主题局限于宿主预设与强调色覆盖，不支持项目级任意令牌文件或字体/圆角/密度组合覆盖；未提供应用内浅/深主题切换对（每项目一套主题）；组件无独立快照测试画廊，主要通过真实页面 E2E 覆盖；`ui_design.theme`（签收文本解析）与打包器契约关键词/种子解析在「无主题词且页面未声明」时可能选中不同的浅色主题（同为对比度合格主题，但指导语所示 id 与最终令牌可能不一致，模型应声明 `data-fs-theme` 或仅使用 `var(--fs-*)` 规避）。 |
| 总体（加权） | 7.5/10 | **7.7/10** | 仅视觉资产一项由 7.0 升至 8.0，其余维度不变，整体从 7.5 小幅提升到约 7.7；距 8.5+ 仍差：受安全模型约束的 TS/Vite 隔离构建、完整 axe-core 与跨浏览器矩阵、显式 HTTP action 契约、E2E 动作词汇与组件级视觉回归。 |

## 五、限制与下一步

1. **应用内主题切换**：若产品需要用户自选浅/深主题，可为关键预设补一组同名暗色/亮色孪生令牌与 `data-fs-scheme` 切换块，并由浏览器对比度审计同时检查两套变量。
2. **项目级令牌文件**：可在保留虚拟资产的前提下允许前端任务交付 `frontend/theme.json`（仅声明预设 id 与有限令牌覆盖，宿主校验对比度后渲染），把「品牌定制」从页面 meta 提升为工程配置。
3. **主题解析一致性**：让 `ui_design.theme.id` 在规划阶段写回契约/交付包，使指导语与打包器使用同一来源，消除无主题词场景的 id 偏差。
4. **组件快照回归**：为 9 个组件模板建立固定 DOM 注入夹具，在真实浏览器中做截图基线，覆盖浅/深主题各一套。
