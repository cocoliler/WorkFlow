# 阶段 5.2 前端二次优化验收

## 改动

默认输入框只显示正文、添加上下文、角色选择、交互模式和发送。输入框采用 14px 圆角和 94px 最小高度，浮层采用 10px 圆角。上下文浮层支持搜索，对象按议题、草稿、条目、评审意见、消息和会话操作分组。选择后在输入框上方显示可移除标签。选择条目时同时绑定其所属草稿，输入框只显示条目标签。

| 主入口 | 操作 | 现有接口类型 |
| --- | --- | --- |
| 提问 | 默认提问 | `question` |
| 提问 | 通过 @ 选择角色 | `ask_agent` |
| 专业分析 | 深入分析并选择角色 | `focused_analysis` |
| 专业分析 | 深入分析并由系统分派 | `team_delegation` |
| 专业分析 | 比较方案 | `compare_options` |
| 专业分析 | 第二意见 | `request_second_opinion` |
| 修改需求 | 提交全局或局部修改 | `requirement_change` |

模式和子类型使用原生 Popover API 承载自定义菜单，支持方向键、Enter、Escape 和外部关闭。Agent 选择器采用后端可调用角色和当前会话参与者的交集。第二意见可选其他后端可调用角色。草稿和问题使用业务 ID，专项请求附带当前输入版本和草稿版本。普通提问只提交其接口支持的关联字段。

## 修改文件

- [AgentComposer.tsx](../../frontend/src/AgentComposer.tsx) 负责编辑器、模式、@ 目标和标签位置。
- [ComposerMenu.tsx](../../frontend/src/ComposerMenu.tsx) 负责主题一致的键盘菜单及上下文搜索。
- [Workbench.tsx](../../frontend/src/Workbench.tsx) 连接会话对象、版本检查、草稿和原有交互接口。
- [directedInteractions.ts](../../frontend/src/directedInteractions.ts) 与 [discussions.ts](../../frontend/src/discussions.ts) 定义模式映射和读取到的对象字段。
- [workbench.css](../../frontend/src/workbench.css) 负责深浅主题、菜单和紧凑输入框样式。
- [directedInteractions.test.mjs](../../frontend/tests/directedInteractions.test.mjs) 验证七种交互映射、角色过滤和键盘导航规则。

## 验收

| 检查 | 结果 |
| --- | --- |
| 前端 `node --test frontend/tests/*.test.mjs` | 11 通过 |
| TypeScript `tsc --noEmit -p frontend/tsconfig.json` | 通过 |
| Vite 生产构建 | 通过 |
| 后端 `.venv/Scripts/python.exe -m unittest discover -s tests -p test_user_interactions.py` | 11 通过 |
| 浏览器与本地模拟服务 | 提问、定向提问、深入分析、自动分派、方案比较、第二意见和需求变更均经现有接口提交 |
| 版本隔离 | 前六项完成后输入版本与冻结候选稿均保持 v1，提交需求变更后输入进入 v2 |
| 浮层和文本恢复 | 键盘选择、Escape、按业务对象搜索、移除标签后保留正文，390px 窄屏菜单可点击且无横向滚动 |

服务使用本地模拟 Provider，真实模型调用数为 0。中文组合输入有事件保护，验收使用 Chromium 文本输入，未覆盖实体设备上的中文输入法和屏幕阅读器。现有会话响应只提供当前议题，因此议题入口显示当前议题。可引用消息来自当前输入版本且已加载到讨论流的记录。

## 运行截图

| 状态 | 截图 |
| --- | --- |
| 默认输入框 · 深色 | [查看](assets/composer-refinement/01-default-dark.jpg) |
| 三种主模式 | [查看](assets/composer-refinement/02-modes.jpg) |
| Agent 选择 | [查看](assets/composer-refinement/03-agent-picker.jpg) |
| 已选 Agent | [查看](assets/composer-refinement/04-agent-selected.jpg) |
| 上下文搜索 | [查看](assets/composer-refinement/05-context-menu.jpg) |
| Agent 和条目标签 | [查看](assets/composer-refinement/06-context-chips.jpg) |
| 专业分析子类型 | [查看](assets/composer-refinement/07-analysis.jpg) |
| 默认输入框 · 浅色 | [查看](assets/composer-refinement/08-light.jpg) |
| 修改需求 · 深色 | [查看](assets/composer-refinement/09-requirement.jpg) |
| 修改需求 · 浅色 | [查看](assets/composer-refinement/10-requirement-light.jpg) |

## 交互参考

- 按上下文公开操作并保留键盘路径。 [Linear contextual menus](https://linear.app/now/invisible-details)
- 编辑器、目标 Agent 与发送行为可各自更新。 [LibreChat ChatForm](https://github.com/LibreChat-AI/LibreChat/blob/main/client/src/components/Chat/Input/ChatForm.tsx) [assistant-ui Composer](https://www.assistant-ui.com/docs/primitives/composer)
- 专项工作由现有协调机制分派。 [Codex multi-agent concepts](https://developers.openai.com/codex/concepts/multi-agents)
- 搜索、选中状态、锚点定位和焦点关闭使用各自的交互模式。 [shadcn/ui Command](https://ui.shadcn.com/docs/components/base/command) [Radix Popover](https://www.radix-ui.com/primitives/docs/components/popover)
