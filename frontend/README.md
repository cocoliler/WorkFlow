# Design Room 前端工作台

React、TypeScript 和 Vite 实现的讨论与规格审阅界面。左侧管理会话和协作团队，中间显示讨论，右侧查看工作草稿与共识规格。

## 使用工作台

真实模式下，初稿生成与自动恢复都显示为主持人的一项工作。展开「执行记录」可查看章节进度、恢复次数和已报告的 token 用量。局部失败或本次恢复额度用尽时，点击「继续生成」从检查点恢复。通过完整校验的版本才进入工作草稿和评审。

执行失败时，工作台显示可用的校验路径或模型 HTTP 状态。流程引用错误会定位到步骤和引用类型。打开共识规格标题栏的版本菜单可切换当前稿与历史稿，菜单在深浅主题下均使用不透明背景。

- **会话**：左栏可新建协作、搜索最近会话、查看参与角色和切换主题。桌面可折叠左栏，窄屏通过标题栏图标打开会话抽屉。
- **阅读**：讨论标题优先使用当前工作草稿或候选规格的产品名，再回退到会话标题。简洁模式突出关键发言和问题，可通过轮次入口查看其余消息。标准模式优先显示可读摘要，按需展开原文与依据。详细模式展开正文、来源与执行记录。
- **引用与澄清**：可点按作者和消息编号跳转。质疑问题按条展示真实状态、回应和关闭记录。相同的澄清回答按题号合并，原始问答与可编辑回答仍可打开。
- **输入**：统一输入框支持提问、分析和修改需求，可引用消息、议题或规格条目。需求修改可选择全局或局部范围。
- **规格**：标题栏可打开工作草稿和右侧规格面板。规格面板可查看历史候选版本、需求差异和评审，并进入专注审阅。签收后的正文可导出为 FlowStudio JSON。
- **演示**：在讨论标题栏的「更多操作」选择「会议室演示」，通过「讨论工作台」返回。

## 本地开发

需要 Node.js 22.12+。先按[根 README](../README.md#运行本地原型)启动 8000 端口的后端，再从仓库根目录运行以下命令。

```powershell
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run dev
```

打开 Vite 终端显示的本地地址。开发服务器将 `/api` 代理到 `127.0.0.1:8000`。生产构建输出到 `frontend/dist`，可由 `backend.main` 提供。

```powershell
node --test frontend/tests/*.test.mjs
npm.cmd --prefix frontend run build
```

构建会先运行 TypeScript 检查，再产出 Vite 静态文件。

## 代码入口

| 部分 | 文件 |
| --- | --- |
| 布局、会话切换与增量同步 | [Workbench.tsx](src/Workbench.tsx)、[DiscussionSidebar.tsx](src/DiscussionSidebar.tsx)、[discussions.ts](src/discussions.ts) |
| 阅读模式、Markdown、澄清与历史问题 | [discussionTimeline.ts](src/discussionTimeline.ts)、[DiscussionMessageText.tsx](src/DiscussionMessageText.tsx)、[ClarificationRecord.tsx](src/ClarificationRecord.tsx)、[ChallengeIssues.tsx](src/ChallengeIssues.tsx) |
| 输入框与引用操作 | [AgentComposer.tsx](src/AgentComposer.tsx)、[ComposerParts.tsx](src/ComposerParts.tsx)、[directedInteractions.ts](src/directedInteractions.ts) |
| 规格审阅与版本差异 | [DiscussionSpec.tsx](src/DiscussionSpec.tsx)、[SpecChanges.tsx](src/SpecChanges.tsx)、[ReviewFindings.tsx](src/ReviewFindings.tsx) |

会话快照和增量消息来自[讨论 API](../backend/discussions/README.md)。浏览器保存最近打开的会话及阅读偏好，讨论、草稿与评审由后端持久化。
