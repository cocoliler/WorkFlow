# WorkFlow S3-R3 前端架构与产品体验

## 基线与参考源码

本阶段从 WorkFlow S3-R2 `bbeee72` 开始。曾实际运行改前 WorkFlow、原 muti-agent-discussion `main / 5f7181572b59c73ed36d97e7705e0bfaaa9af208`、原 SE-lib `main / 1ff5a3b4c5f37b8a52e8409a8b85b1fcc22fb551`，以及改后的单体应用。对照复用会议室预约讨论输入，并通过相同的原始 SE-lib 三任务预设生成固定规划候选。R2 顶部生命周期标签和规划页内部标签并存，讨论 DOM 在非讨论页仍保持挂载。规划任务详情关闭时会清除其编辑缓存。

Antumi 实际审阅基线是 `main / d4b099182fb0cf586fea91ce1db9c59de50d348e`。以下路径相对于 `packages/desktop/src/renderer/src`。其仓库使用 Apache-2.0，本阶段借鉴交互和组织方式，未拷贝 Antumi 源码。 [固定源码树](https://github.com/flyhero/antumi/tree/d4b099182fb0cf586fea91ce1db9c59de50d348e/packages/desktop/src/renderer/src)

| 审阅源码 | 采用的思路 |
| --- | --- |
| `App.tsx`、`components/Sidebar.tsx` | 功能导航与上下文面板分离，展示当前功能所需内容 |
| `components/SidebarNavigation.tsx`、`components/sidebar-navigation.css` | 窄图标导航、展开文本、低饱和选中反馈和固定入口。WorkFlow 用已有线性图标风格和项目级路由 |
| `components/SidebarTasks.tsx`、`components/SidebarSearch.tsx`、`sidebar-entries.ts` | 功能入口和会话搜索拆开。入口反馈取自实际项目与会话数据 |
| `sidebar-width.ts`、`components/Inspector.tsx`、`styles.css` | 宽度限制、指针及键盘调节、双击恢复和独立检查内容。延用 WorkFlow 与 SE-lib 的主题变量 |

## 实现与数据适配

- `AppShell` 负责路由、项目首页和全局偏好。最左侧 `GlobalNavigation` 包含首页、讨论、规划、执行、观测、交付，设置位于底部。默认 60px 图标栏，支持展开、悬停提示及方向键、Home、End。项目工作区顶部只显示项目、标题和概览入口。
- `ContextSidebar` 使用当前 Project 提供项目切换。讨论保留原 `DiscussionSidebar`、搜索、团队和历史，规划有规格、任务规划、工作流及版本与布局。各专业侧栏可折叠并在桌面尺寸下调整宽度。执行、观测及交付提供独立上下文章节，并明确显示真实的空状态。
- `WorkspaceOutlet` 按路由挂载专业工作区。切换阶段会卸载离开的工作区。讨论会话恢复仍从现有服务端读，Composer 文本沿用项目和会话级临时缓存。滚动、定向交互和规格选择的部分状态保存在当前标签页内存。规划标签、候选来源、任务选择、未提交的编辑和布局也按项目保存在标签页内存，尝试刷新或关闭时触发浏览器离开保护。后台讨论和规划运行继续由原服务器维护。
- 规划沿用原始 SE-lib 的工作区比例和样式、`TaskEditor`、`Field`、`Lines`、`Issues`、`TaskNavigator`、`BatchPanel`、画布及工具栏。版本与布局通过规划根内的插槽显示，保持原方案的同源数据和服务端 CAS。任务检查器可关闭、打开和调整宽度，关闭时编辑缓存保留。讨论保留原规格检查器和独立的宽度偏好。
- `GlobalSettings` 将通用、模型服务、Agent、外观、工作区和数据分为独立栏目。主题和功能栏偏好可用，模型栏目从现有规划选项接口读取配置状态和公开模型名。模型密钥由后端环境配置持有。业务 API、SQLite、PM Agent、编排算法和签收门禁沿用 R2。

## 视觉对照

截图来自实际 Windows Chromium。三种尺寸分别为 1280×800、1440×900、1920×1080。讨论对照为相同模拟讨论和暗色主题；专业规划对照为相同规格和三项任务的浅色主题。

| 对照 | 证据 |
| --- | --- |
| 首页 | [R2 改前](r3-screenshots/01-before-home.png) · [R3 首页](r3-screenshots/02-home.png) |
| 讨论和规格检查器 | [原讨论](r3-screenshots/03-original-discussion-1440.png) · [R2 改前](r3-screenshots/04-before-discussion.png) · [R3 1440](r3-screenshots/05-discussion-1440.png) · [R3 1280](r3-screenshots/05-discussion-1280.png) · [R3 1920](r3-screenshots/05-discussion-1920.png) |
| 规划活动与工作流 | [原 SE-lib](r3-screenshots/06-original-planning-1440.png) · [R2 改前](r3-screenshots/07-before-planning.png) · [R3 1440](r3-screenshots/08-planning-1440.png) · [R3 1280](r3-screenshots/08-planning-1280.png) · [R3 1920](r3-screenshots/08-planning-1920.png) · [R3 深色](r3-screenshots/08-planning-dark.png) |
| 任务表和检查器 | [原 SE-lib](r3-screenshots/09-original-editor.png) · [R2 改前](r3-screenshots/10-before-editor.png) · [R3 编辑器](r3-screenshots/11-editor.png) |
| 设置 | [R3 全局设置](r3-screenshots/12-settings.png) |

核对了讨论消息宽度、原团队区和右侧规格，规划核对了画布占宽、任务索引、节点、依赖连线、工具栏和表格检查器。更窄的画布依照 SE-lib 容器断点重排检查器，打开检查器后的宽度受工作区可用空间限制。

## 功能验收

| 检查 | 实测结果 |
| --- | --- |
| Python | `python -m pytest -q -rs tests backend/tests spec_handoff/tests --basetemp .tmp/r3-release`，552 通过、9 跳过。覆盖讨论、规划、项目隔离、旧存储与契约 |
| 前端 | `npm.cmd --prefix frontend run build` 通过，包含 TypeScript 与 Vite。前端 Node 测试 24 通过，命令为 `node --experimental-strip-types --test tests/*.test.mjs`（在 frontend 目录）。构建保留原有入口块大小和 XYFlow 指令提醒 |
| Chromium | 验证侧栏模式及键盘、无项目提示、项目创建与恢复、讨论滚动和未发送输入、签收门禁与同项目自动交接、任务和检查器调整、工作流布局未保存恢复、PNG 导出、计划冻结及刷新、主题、作用域、多窗口尺寸与项目归档。运行中换页后固定样例任务持续执行并只入队一次 |
| 本机服务 | `127.0.0.1:8009` 首页和设置路由均返回 200，服务加载当前前端构建，项目 API 返回 200 |

浏览器复跑沿用 [R2 的固定样例数据库生成与启动步骤](PROJECT_WORKSPACE_REDESIGN.md#测试与复跑)。测试数据库独立于日常使用库。R3 无数据库迁移。

## 范围与 S4

当前浏览器已验证模拟讨论及固定规划样例，在线 PM 与线上讨论模型未在本阶段实测。未提交的规划修改在当前标签页内恢复，跨整个页面刷新仍需先保存；刷新会有离开确认。全局设置仅提供真实可读配置和可写界面偏好，模型凭据继续由服务端维护。原有执行准备契约可作为 S4 的接入输入，实际执行调度、工具授权、Run/Attempt、观测回放和交付仍待实现。
