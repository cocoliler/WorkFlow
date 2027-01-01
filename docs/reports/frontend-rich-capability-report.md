# 富交互交付前端能力建设与闭环验证报告

日期：2027-01-01

## 问题与根因

此前交付项目的 `frontend.html` 只能满足“一个表单 + 结果区”的基础页面要求。结合需求中出现的真实产品形态（如深色电影主题首页、宽幅轮播、影片搜索筛选、可视化座位图、电子票、管理后台、数据可视化看板、移动端适配），主要存在四个缺口：

1. **需求没有转成界面能力清单**：规划只知道“需要前端”，不知道需要哪些具体交互能力。
2. **模型输出长度限制**：单次工具调用只能写出有限内容，富页面容易超过普通 16KB 产物上限或单次输出上限。
3. **工具调用次数与预算不足**：前端节点与普通实现节点使用同一预算（6 次模型调用 / 16 次工具调用 / 90 秒）。
4. **模块衔接缺少约束**：前端可能猜测后端字段，或前端任务未通过 `inputs` 绑定业务逻辑产物。

## 已完成内容

### 1. 需求驱动的界面能力识别与校验

- `backend/planning/ui_requirements.py`
  - 定义 10 类通用界面能力（与行业无关）：主题视觉、首页/主视觉、横幅轮播、搜索筛选、可视化选择网格、多步流程、票据/记录、管理后台、数据看板、移动端适配。
  - 从签收规格原文提取能力证据，保留“明确不另建前端”的退出条件。
  - 新增 `FRONTEND_TASK_UNWIRED` 警告：当前端任务未通过 `inputs` 绑定业务逻辑产物时提示先接线。
  - 补充“网站/网页端/首页/轮播/筛选/座位图/电子票/管理后台”等界面需求识别词。
- `backend/planning/se_contracts/codes.py`、`validation.py`、`orchestration/issues.py`
  - 注册 `FRONTEND_TASK_UNWIRED` 为可接受的警告码。

### 2. 规划阶段注入能力清单与前后端衔接要求

- `backend/planning/pm/prompt.py`、`backend/planning/pm/staged.py`
  - 规划提示词要求前端任务逐条覆盖 `ui_design.capabilities`，写清页面分区、导航/视图切换、控件标签、状态反馈、响应式与可访问性。
  - 要求业务逻辑任务在验收条件中列出 `POST /api/action` 的 action、请求字段与返回结构，供前端直接映射。
  - 要求前端任务通过 `inputs` 消费业务逻辑产物。
- `backend/execution/compiler.py`
  - 将 `ui_design` 写入任务上下文（前端任务带完整能力清单，其他任务只带精简摘要）。
  - 为 `frontend.html` 任务分配前端专用预算：14 次模型调用、48 次工具调用、每调用 18k token、180 秒；普通任务预算不变。

### 3. 执行阶段支持富页面的设计与分块写入

- `backend/execution/frontend_design.py`
  - 新增 10 类能力设计手册（playbook）：主题令牌、主视觉、可访问轮播、搜索筛选、数据驱动的选择网格、多步流程、票据卡片、管理后台、内联 SVG/CSS 图表、移动端适配。
  - 新增组合指导：先读取上游逻辑产物并使用真实字段；统一通过 `POST /api/action` 发请求；禁止不可信 `innerHTML`/`eval`；长页面分块写入。
  - 前端单产物上限提高到 **64KB**（普通产物仍为 16KB）。
- `backend/execution/real_runtime.py`
  - 新增 `append_candidate` 工具：在已有候选上追加下一块内容，返回新版本 SHA；`write_candidate` 写首块、`append_candidate` 追加、`submit` 提交，解决模型输出长度与整页重写问题。
  - 按节点检查配置支持 `max_bytes` 与 `capabilities`，写入/追加/读取/静态验收使用同一口径，避免大页面在读取阶段被旧的 16KB 限制拒绝。
  - 前端节点的系统提示按 `task_context.ui_design` 动态拼装对应能力手册。
  - 能力缺失、Markdown 围栏、缺失标题会被静态验收拦截并回传修复。
- `backend/execution/service.py`
  - 前端节点检查配置自动带上 64KB 上限、能力校验列表和对应能力设计指导。
- `backend/execution/frontend_source.py`
  - 新增 `feature_signals` 能力信号识别；`inspect_html` 支持 `required_capabilities` 并按需求能力逐项验收。
  - 保留原有校验并补充标题、Markdown 代码围栏检查。

### 4. 测试与文档

- `tests/test_frontend_design.py`：能力识别（覆盖电影票务全能力且验证通用性）、前后端接线诊断、规划提示词注入、能力信号与能力缺失拦截、能力手册、前端预算、富页面打包与 HTTP 冒烟闭环。
- `tests/test_real_execution_runtime.py`：新增 64KB 富页面三块追加写入的执行闭环测试，以及追加写入 SHA/大小上限测试。
- `docs/usage.md`：更新界面能力、分块写入、64KB 上限与静态验收说明。

## 测试结果

### 通过的核心测试

- `tests/test_frontend_design.py` + `tests/test_engineering_contract.py` + `backend/tests/test_execution_fixes.py`：**73 passed**
- `tests/test_real_execution_runtime.py` 相关用例：前端指导、富页面分块写入、追加限制等全部通过；整文件运行 **26 passed**。
- 富页面打包 + `python app.pyz --smoke` 闭环：**通过**（25KB 页面打包并成功经 HTTP 首页与 `/api/action` 冒烟）。
- 规划相关：`test_staged_planning.py` 多数通过，偶发失败均为既有 Windows SQLite `attempt to write a readonly database` 环境抖动；单独复跑可恢复通过。

### 已知但非本次引入的问题

- `tests/test_real_execution_runtime.py` 在基线检出上同样有 **8 项既有失败**（已在独立基线工作树对比确认，与本次改动无关）。
- `tests/test_native_delivery.py` 整套运行时 3 项因 Windows SQLite `readonly database` 环境抖动失败，堆栈定位在 `backend/platform/storage.py`；与前端逻辑无关。
- 既有 `test_simple_todo_package_is_flat_and_compatible_with_execution_preparation` 仍因历史 `execution-preparation.schema.json` 缺少 `target_path` 字段失败（改动前已存在）。

## 未完成 / 后续可选

1. **真实模型端到端未执行**：未调用真实 DeepSeek 服务生成一份完整富页面，当前使用模拟模型完成执行与打包闭环；模型实际输出质量、长页面 token 估算仍需真实项目跑一轮验证。
2. **未接入真实无头浏览器验收**：当前闭环为静态校验 + Python 包构建 + HTTP 首页/动作冒烟，没有在浏览器中真实点击轮播、选座、管理后台与看板；后续可增加无头浏览器交互验收。
3. **仍是单页单文件交付**：受 CSP 与交付模型约束，前端仍是一个内联 `frontend.html`，不支持外部图片/CDN/多静态资源；64KB 上限仍可能限制极复杂的多页面应用。
4. **后端统一入口未变**：前端仍通过单一 `POST /api/action` 适配业务动作，没有按工程契约生成独立 REST 路由。
5. **兜底页面未升级为富页面**：需求明确“不另建前端/使用 JSON 输入框”时仍回退到通用操作工作台，这是有意保留的降级路径。
