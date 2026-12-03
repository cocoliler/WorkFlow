# 前端融合设计

状态：S0 设计。讨论工作台是产品视觉基线，请先在固定提交录制回归基准。

## 当前工作台

`frontend/src/main.tsx` 的 App 在 Workbench 和 Demo 间切换。`Workbench.tsx` 保存会话 ID、项目 ID、主题、规格折叠和阅读密度偏好，并协调消息分页、刷新、Agent 状态和交互。左侧 `DiscussionSidebar.tsx` 管理历史检索、团队、折叠与移动抽屉，中间通过 `DiscussionCards.tsx` 和 timeline 模型区分消息、决策、过程与产物，`AgentComposer.tsx` 管理输入、光标和 @ Agent 选择，右侧 `DiscussionSpec.tsx` 处理正文、历史、定位、评审、签收和导出。`visualHierarchy.css` 负责讨论视觉层次，现有样式还分到 workbench、sidebar、composer、discussionLayout 与 specPanel。

## AppShell 和路由

沿用讨论版式的字体、颜色、间距、边框密度和现有亮暗默认行为。产品顶部导航显示项目与「讨论」「规划」「运行」，运行页内含时间线、回放和复盘。讨论页保留原三栏及移动端交互，页面导航不重复会话侧栏。

| 路由 | 页面模块与入口 |
|---|---|
| /projects | 项目列表与进入最近项目 |
| /projects/:projectId/discussions/:discussionId? | DiscussionWorkspace 包装 Workbench，注入 server projectId、路由会话、主题和跳转回调 |
| /projects/:projectId/planning/:planRevisionId? | PlanningWorkspace 组合 WorkflowCanvas、任务导航、批次面板与导入预览 |
| /projects/:projectId/runs/:runId? | RunWorkspace 通过现有快照、事件和报告接口呈现任务、尝试、产物、人工动作及回放 |

签收后通过现有交付面板进入规划并定位到签收版本。运行入口使用已保存的计划版本和明确准备好的绑定。运行证据链接保留 run/task/attempt 或 seq，返回讨论定位到来源会话/规格。Demo 保留开发验收入口。

## 状态与交互

AppShell 持有当前注册项目、路由、主题与通用连接提示。服务端持有签收、计划、运行和项目历史。Workbench 保留输入、滚动锚点、@ 菜单、局部刷新、定向上下文和规格定位。切页未提交草稿按项目/会话隔离，可返回恢复。订阅在离页或切项目时关闭，重入从各自服务端 cursor 补齐并去重。动作使用现有域版本校验，历史回放禁写。缺失 ID、已归档项目、请求失败或断线恢复均应有显式状态。

讨论的 localStorage 仍保存 UI 偏好与最近导航指针。原 `design-room.project` 仅作为迁移/还原提示。SE `storage.ts` 的本地项目、快照与 UUID 生成保留在离线导入边界；自动覆盖服务器项目会造成多套历史。草稿编辑态与布局态分开，布局保存按 revision 与并发版本控制，画布拖动不改变 plan hash。SE 本地校验用于即时提示，发布与执行依据服务端重算。

## 样式与切换验收

保留主工程 CSS 导入顺序及 Workbench 原选择器。SE 和观测样式分别放在页面根类，避免第二套 :root、body 和通用 button 规则外溢。XYFlow 样式优先随规划入口加载，画布键盘与滚轮交互限制在聚焦区域。全局 tokens 来自讨论主题，其他页面映射自身变量。按 1280/1440/1920 和窄屏覆盖亮暗、长消息、连续 Agent 发言、生成中、错误和候选稿。补检焦点环、键盘 @ 导航、移动抽屉、滚动位置、规格跳转、浏览器前进/后退及从规划返回同一讨论。参照 [REGRESSION_PLAN](REGRESSION_PLAN.md) 的 F01–F03。
