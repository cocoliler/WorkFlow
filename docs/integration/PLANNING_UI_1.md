# UI-1 规划工作台审计与验收

审计基线为 `main` 的 `ba6800e4e095ee2f94eb8bd9aaa45ce90603c21b`。开发使用独立分支 `codex/planning-ui-1`。

## 审计与改动

- `AppShell` 和 `WorkspaceOutlet` 提供项目上下文、全局导航及工作区视口。`ContextSidebar` 保留项目选择和宽度调节。规划侧栏现在只展示规格入口、实施骨架、工作包和可搜索的任务索引。
- 基线将启动表单、运行记录和任务索引堆放在左栏。新版从顶部打开独立启动弹窗和历史弹窗，沿用实际签收状态、模型选项、策略、取消及重试流程。
- 基线在节点图前依次显示计划、交付、校验、工作流来源和图详情。新版将版本、视图、审核和交付入口集中在顶部。导出、派生及重新编排进入更多菜单，详细校验和图详情按需展开。
- 两套 React Flow 渲染组件保留各自的操作。任务画布保留小地图、手形平移、注释和 PNG 控件。各视图共用画布工具区和版本选择，节点图改用工作区剩余高度。
- 任务检查器和冻结工作流检查器共用 `InspectorRegion` 与宽度设置。较窄窗口使用覆盖式抽屉。通过树或图选择任务时同步定位。主题颜色来自规划范围内的既有主题变量。版本切换继续检查 `WorkspaceMemory` 持有的未保存状态。

界面参考了 Linear 的工具分组、n8n 的画布优先布局、Figma 的层级导航联动、Dagster 的依赖图阅读方式，以及 React Flow 的视口与控制器。 [Linear](https://linear.app/now/how-we-redesigned-the-linear-ui) · [Linear 视觉更新](https://linear.app/now/behind-the-latest-design-refresh) · [n8n](https://docs.n8n.io/) · [Figma](https://help.figma.com/hc/en-us/articles/360040449873-Select-layers-and-objects) · [Dagster](https://dagster.io/docs/) · [React Flow](https://reactflow.dev/learn/concepts/built-in-components)

## 浏览器截图

同一演练项目、同一冻结计划和工程工作流用于 1440×900 前后对比。基线节点图固定为 460 px，顶部约在 580 px。新版在同尺寸下从 173 px 开始，画布高度为 696 px。

| 视口 | 验收截图 |
| --- | --- |
| 1440×900 深色工程总图 | [改造前](assets/planning-ui-1/before-1440.jpg) · [改造后](assets/planning-ui-1/after-1440.jpg) |
| 1280×800 深色子工作流 | [检查器抽屉](assets/planning-ui-1/after-1280.jpg) |
| 1920×1080 浅色子工作流 | [并排检查器](assets/planning-ui-1/after-1920-light.jpg) |

## 验收结果

- 浏览器验证了空状态与签收门禁、使用离线 Provider 发起渐进规划、历史记录打开候选、实施骨架和子工作流、三视图切换、检查器展开关闭及键盘调宽、布局保存、未保存修改的两种版本切换操作、冻结计划 v2、工程交付入口、深浅主题和跨项目切换。
- 任务画布的小地图可见，注释、手形平移和 PNG 导出控件仍可访问。本轮验证了控件保留与位置，实际注释编辑和 PNG 文件导出未单独复测。模型调用验收使用本地离线 Provider。
- 前端 32 项测试、TypeScript 检查及生产构建通过。构建仍提示主包超过 Vite 的默认体积建议。
