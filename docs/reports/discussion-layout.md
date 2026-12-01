# 讨论区视觉与布局验收

中间讨论区采用统一的画布和 840px 内容上限。角色头像用低饱和色和线性图标区分，正文通过留白组织。工作草稿与冻结候选规格使用相近的版式，状态与操作均读取现有数据。候选规格随讨论流滚动。

## 调研依据

- 将讨论作为执行、反馈和审阅的主入口，底部保留紧凑输入区。 [OpenAI Codex App](https://openai.com/index/introducing-the-codex-app/)
- 回复与消息操作在需要时出现，详情可以展开。 [Slack Threads](https://slack.com/help/articles/115000769927-Use-threads-to-organize-discussions)
- 长讨论的正文与定位工具分开呈现，引用仍可追溯。 [Discourse 轮次导航源码](https://github.com/discourse/discourse/blob/main/frontend/discourse/app/components/topic-timeline/container.gjs) · [Discourse 引用处理源码](https://github.com/discourse/discourse/blob/main/lib/cooked_post_processor.rb)
- 使用中性色分配界面层级，统一角色图标的线宽、端点和网格。 [Linear UI Refresh](https://linear.app/changelog/2026-03-12-ui-refresh) · [Lucide 图标设计指南](https://lucide.dev/guide/design/icon-design-guide)

## 实际截图

| 场景 | 截图 |
| --- | --- |
| 改动前，1440×900 深色 | [查看](assets/discussion-layout/01-before-1440.png) |
| 改动后，1440×900 深色 | [查看](assets/discussion-layout/02-after-1440.png) |
| 1920×1080，两侧收起，浏览历史 | [查看](assets/discussion-layout/03-1920-history.png) |
| 1280×720 浅色，两侧展开 | [查看](assets/discussion-layout/04-1280-light.png) |
| 模拟 Agent 正在执行 | [查看](assets/discussion-layout/05-running.png) |
| 超长消息 | [查看](assets/discussion-layout/06-long-message.png) |
| 多 Agent 连续发言 | [查看](assets/discussion-layout/07-consecutive-agents.png) |
| 冻结候选规格待签收 | [查看](assets/discussion-layout/08-candidate.png) |

## 验证范围

Edge 使用本地历史会话与独立的模拟会话数据库。验证了侧栏及规格面板收起后恢复、轮次跳转、候选稿打开规格、长文本完整呈现，以及模拟 Agent 返回时保留历史滚动位置。14 项前端测试、TypeScript 检查、Vite 生产构建和 Git 空白检查通过。真实模型调用为 0。

在 1280px 两侧同时展开时，正文会随中栏宽度折行。验收覆盖 Edge 桌面窗口，实体触屏和屏幕阅读器未验证。
