# FlowStudio S1 工作台交付

完成日期：2026-12-03。分支：`codex/s1-workbench`。视觉对照固定在 muti-agent-discussion `5f7181572b59c73ed36d97e7705e0bfaaa9af208`。S1 在 WorkFlow 的本地独立工作副本实施，继承其 S0 文档及讨论主工程历史。

## 变更

- AppShell 提供轻量阶段导航，讨论默认打开。ThemeProvider 继承原主题存储键，ProjectContext 沿用讨论服务已有项目 UUID，API 客户端沿用同源 URL、超时、中止、幂等请求头和错误转换。
- ProjectSidebar 组合 DiscussionSidebar 及 LocalDiscussionHistory。历史按服务器记录的 project_id 分组，保留原有新建、搜索、会话菜单、协作团队、设置、折叠和移动抽屉。新建协作默认沿用当前项目，也可在新建表单中指定另一个 UUID。
- Workbench 的导出改为 DiscussionWorkspace，保留现有讨论消息、Markdown、角色活动、Composer、评审、签收和事件订阅。切换阶段时保持已挂载，停用隐藏区的交互。非讨论阶段使用空状态，InspectorPanel 提供独立的检查器开关。
- DiscussionSpecInspector 保留原阅读、定位、专注、版本选择与导出。规划、执行、交付阶段分别提供检查器接入位置。不同阶段的检查器开关相互独立。

## 测试

| 入口 | 实际结果 |
|---|---|
| `npm ci` 与 `npm run build`（frontend） | Node 24.21.0，TypeScript 检查与 Vite 构建通过。Vite 报告 JS chunk 超过默认大小阈值 |
| `node --experimental-strip-types --test tests/*.test.mjs`（frontend） | 24 通过 |
| `python -m pytest -q -rs backend/tests spec_handoff/tests --basetemp .tmp/s1-backend-test` | 135 通过，1 个 Starlette TestClient 弃用警告 |
| `node scripts/check_app_shell_browser.mjs <chrome.exe> docs/integration/s1-screenshots <S1 URL> <baseline URL>` | 通过。两个独立 FastAPI 实例和模拟数据库。浏览器覆盖工作草稿、后台讨论完成、独立评审、签收持久化、阶段切换无额外写命令、未发送文本/讨论 DOM/滚动偏移/规格面板保持、同项目双会话、侧栏折叠、搜索焦点和窄屏 Escape 行为 |
| `node scripts/check_spec_evolution_browser.mjs after 18829 18839 <截图目录>` | 通过。真实浏览器操作模拟后端，覆盖工作稿、需求变更分析、确认计划、补丁预览与应用、独立复审、v1→v2 和历史版本。390、1024、1280、1440、1920 像素宽度下 Composer 与检查项可用 |

## 截图

相同测试输入的两套 1440 × 900 截图使用独立模拟数据库。窄屏抽屉为 390 × 844。

| 场景 | 证据 |
|---|---|
| 深色讨论与工作草稿 | [改前](s1-screenshots/01-before-dark.png) · [改后](s1-screenshots/03-after-dark.png) |
| 浅色讨论与工作草稿 | [改前](s1-screenshots/02-before-light.png) · [改后](s1-screenshots/04-after-light.png) |
| 规划空状态和检查器 | [规划检查器](s1-screenshots/05-planning-inspector.png) |
| 窄屏项目历史和协作团队 | [移动抽屉](s1-screenshots/06-mobile-drawer.png) |
| 多角色讨论、未发送文本和待签收规格 | [评审后的工作台](s1-screenshots/07-reviewed-light.png) |

## 后续边界

完整 SE-lib 规划、wf-observability 执行、持久化计划/运行/交付实体及统一数据库留待后续阶段。当前通过既有项目 UUID 关联会话，规划、执行、交付只暴露扩展位置。阶段选择随页面生命周期保存，刷新回到讨论。切换到另一条会话时仍沿用主工程会话切换行为。浏览器测试使用模拟 Agent，真实模型和容器执行未运行。
