# 讨论区消息阅读体验验收

## 源码审计

- 原有 `sections`、`paragraphs` 和 `blocks` 解析标题、句子及基础列表，无法处理完整 Markdown 结构。无摘要的历史长消息如果没有符合条件的首句，默认只有展开入口。
- `visibleMessages` 之前先过滤再渲染，简洁模式没有查看其他专业发言的入口。现有定位依赖稳定的消息编号和独立滚动区。
- `timelineEntries` 按相邻角色和轮次合并事件，原先未核对任务、议题或输入版本。完整复制已使用原始 `message.text`。

## 调研取舍

| 项目 | 实现及本项目取舍 |
| --- | --- |
| Codex Desktop | 在同一对话中处理执行和审阅。保留连续正文流，执行记录使用轻量展开行。 [产品资料](https://openai.com/index/introducing-the-codex-app/) |
| Discourse | 话题导航读取帖子流位置。保留轮次导航与稳定消息 ID，跳转时先展开父级。 [轮次导航源码](https://github.com/discourse/discourse/blob/main/frontend/discourse/app/components/topic-timeline/container.gjs) |
| Zulip | 按议题组织消息。采用真实轮次及连续议题分段，沿用消息原有顺序。 [议题说明](https://zulip.com/help/introduction-to-topics) |
| Streamdown | 针对未闭合的流式 Markdown 区块做补全。当前接收完整消息，采用完整区块边界做预览。 [Streamdown](https://github.com/vercel/streamdown) |
| react-markdown | 将 Markdown AST 转成 React 元素。采用该组件和 GFM 支持表格，项目引用使用已有定位接口。 [react-markdown](https://github.com/remarkjs/react-markdown) |
| assistant-ui | 滚动容器根据用户是否在浏览历史决定跟随最新消息。沿用 Workbench 的滚动判断，并在切换模式时尽量保留可见消息。 [Viewport](https://www.assistant-ui.com/docs/primitives/thread) |

## 渲染与兼容性

同一份原始消息先按连续轮次及议题分组，再生成发言或执行记录。简洁模式用轮内入口显示其余发言，标准模式默认展示正文或完整区块预览，详细模式展示全文与执行记录。摘要仅来自已有字段。对于没有明确分隔的长段落，显示完整段落。正文 HTML 以文本呈现，链接限 HTTP、HTTPS 和 mailto，远程图片以替代文本显示。普通长消息内的风险识别由消息类型、关联问题和风险关键词共同决定，旧消息若缺少这些标记，仍可能需要展开查看。

## 浏览器截图

- 相同历史会话的 [改动前](assets/discussion-reading/01-before.png) 与 [改动后](assets/discussion-reading/07-after.png)。
- 本地历史会话加测试消息的 [简洁](assets/discussion-reading/02-compact.png)、[标准](assets/discussion-reading/03-standard.png)、[详细](assets/discussion-reading/05-detailed.png)。
- [复杂 Markdown 与长文本](assets/discussion-reading/04-markdown.png) · [1280×720 浅色、规格面板展开](assets/discussion-reading/06-light-narrow.png)。

Edge 验证了超过 2000 字的历史消息预览、代码块、表格、引用、危险链接及 HTML、折叠轮次定位、模式切换保持展开、增量轮询保留历史位置。自动化测试另覆盖短消息、中等长消息和完整 Markdown 区块边界。测试期间真实模型调用为 0。

TypeScript 类型检查和 Vite 生产构建通过。生产 JS 主包约 528 kB，Vite 报告单包超过 500 kB。当前浏览器截图覆盖桌面尺寸与窄正文，实体触屏和屏幕阅读器尚未验证。

测试结果：17 项前端测试、11 项用户交互测试、59 项签收及导出测试通过。
