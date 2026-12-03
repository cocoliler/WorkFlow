# 会话侧栏与 Agent 团队验收

## 设计与接口

- 左侧栏合并为一份会话列表，以选中状态标明当前会话。普通行无卡片边框，标题单行省略，鼠标悬停可查看完整名称。
- 会话列表沿用现有分页和删除接口。搜索在浏览器筛选标题和原始会话名，按需读取其余历史页。会话菜单提供复制标题、确认删除。
- 已打开会话优先使用当前草稿的项目名称。浏览器缓存已读取的草稿名称。首次访问的历史项根据接口已有标题提取名称。标题处理没有模型调用。
- 团队列表由当前会话参与者和当前输入版本的已派发专项任务组成。正在运行的任务优先于结束的任务，历史版本不会覆盖当前角色状态。团队分母是当前显示且状态已知的角色，分子是已完成或已发言的角色。等待用户审阅或补充由会话状态决定。
- Agent 详情沿用现有对话框。角色具备定向权限时可以把目标带入统一输入框。执行尝试、失败原因和近期消息按需展示。Token 数来自角色的已上报真实调用用量，缺失时不显示。
- 桌面侧栏宽 264px，折叠宽 52px。窄屏使用临时抽屉，支持 Escape 和 Tab 焦点循环。侧栏、团队折叠及当前会话均可刷新恢复。

## 修改文件

| 文件 | 改动 |
| --- | --- |
| [DiscussionSidebar.tsx](../../frontend/src/DiscussionSidebar.tsx) | 侧栏、搜索入口、折叠、团队列表和窄屏抽屉 |
| [LocalDiscussionHistory.tsx](../../frontend/src/LocalDiscussionHistory.tsx) | 会话搜索、选中状态、标题缓存和行操作 |
| [sidebarModel.ts](../../frontend/src/sidebarModel.ts) | 标题提取、会话合并与任务状态投影 |
| [SidebarIcon.tsx](../../frontend/src/SidebarIcon.tsx) | 侧栏与状态的线性图标 |
| [sidebar.css](../../frontend/src/sidebar.css) | 深浅主题、列表密度、响应式布局和详情样式 |
| [Workbench.tsx](../../frontend/src/Workbench.tsx) | 连接会话、角色详情和现有输入框 |
| [ComposerMenu.tsx](../../frontend/src/ComposerMenu.tsx) | 复用顶层浮层，支持会话行锚点 |
| [discussions.ts](../../frontend/src/discussions.ts) | 读取专项任务所属输入版本 |
| [workbench.css](../../frontend/src/workbench.css) | 清理旧会话卡片及旧侧栏样式 |
| [sidebarModel.test.mjs](../../frontend/tests/sidebarModel.test.mjs) | 标题、会话去重和状态优先级回归 |

## 验收结果

| 检查 | 结果 |
| --- | --- |
| 前端自动化 | 14 项通过 |
| TypeScript 类型检查、Vite 生产构建、Git 空白检查 | 通过 |
| 后端测试 | 82 项通过，包含历史分页和删除 |
| 定向交互回归 | 11 项通过 |
| 浏览器会话操作 | 实测新建、切换、标题搜索和空结果、键盘打开菜单、复制、确认删除测试会话 |
| 浏览器状态恢复 | 刷新后保留当前会话、侧栏和团队折叠状态 |
| 浏览器 Agent 操作 | 角色详情成功设置输入目标并发出定向问题。本地服务记录了运行中、已完成和超时失败 |
| 浏览器响应式 | 390px 窄屏抽屉可打开，菜单可点击，Tab 与 Shift+Tab 在抽屉内循环，Escape 关闭 |

运行使用隔离会话和本地模拟 Provider。失败场景由模拟 Provider 返回超时，侧栏读取真实任务状态。真实模型调用为 0 次。

## 当前边界

会话重命名、置顶及归档需要后端接口。团队状态包含会话当前快照中的主要任务和专项状态。实际设备上的触控和专用屏幕阅读器尚未单独测试。

## 运行截图

| 状态 | 截图 |
| --- | --- |
| 浅色侧栏 | [查看](assets/discussion-sidebar/01-light.jpg) |
| 深色默认侧栏、当前会话和团队 | [查看](assets/discussion-sidebar/02-dark.jpg) |
| 会话搜索 | [查看](assets/discussion-sidebar/03-search.jpg) |
| 会话更多菜单 | [查看](assets/discussion-sidebar/04-session-menu.jpg) |
| Agent 详情 | [查看](assets/discussion-sidebar/05-agent-details.jpg) |
| Agent 失败状态 | [查看](assets/discussion-sidebar/06-failure.jpg) |
| Agent 并列运行与失败状态 | [查看](assets/discussion-sidebar/07-running-and-failed.jpg) |
| 桌面折叠 | [查看](assets/discussion-sidebar/08-collapsed.jpg) |
| 窄屏临时抽屉 | [查看](assets/discussion-sidebar/09-mobile-drawer.jpg) |
| 多个历史会话 | [查看](assets/discussion-sidebar/10-history.jpg) |
| Agent 失败详情 | [查看](assets/discussion-sidebar/11-failure-detail.jpg) |

## 参考

- 导航采用较低对比度的中性色，让讨论主区域更突出。 [Linear UI refresh](https://linear.app/changelog/2026-03-12-ui-refresh)
- 会话导航与专项执行信息分开呈现。 [Codex App](https://openai.com/index/introducing-the-codex-app/) · [Claude Code](https://code.claude.com/docs/en/how-claude-code-works)
- 历史会话列表复用分页，菜单和窄屏导航独立处理。 [LibreChat 导航](https://www.librechat.ai/docs/features/navigation) · [LibreChat 会话列表源码](https://github.com/LibreChat-AI/LibreChat/blob/4700c44eb77c142b4f9f8b87476924f22890eb39/client/src/components/UnifiedSidebar/ConversationsSection.tsx)
- 可折叠分组和行级操作采用一致的按钮语义。 [shadcn/ui Sidebar](https://ui.shadcn.com/docs/components/base/sidebar) · [Sidebar Blocks](https://ui.shadcn.com/blocks/sidebar)
