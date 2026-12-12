# UI-3 规划检查器与局部协作验收

UI-3 从 `codex/planning-ui-2` 的 `3b62e44` 建立独立分支。审计时集成工作树上有执行运行时的未提交改动，UI-3 开发在另一工作树。沿用 UI-1 的检查器区域、工作区状态和运行历史入口，以及 UI-2 的任务定位、节点图与关系语义。

## 实现与复用

- `PlanningInspector.tsx` 与 `inspector.css` 提供统一的头部、属性、动作、阅读视图和关闭按钮。工程任务默认显示概览，可切换依赖、产物和验收。工作包读取真实目标、关联需求、模块接口、任务及跨包关系。冻结工作流和运行期节点共用检查器外观，冻结工程内容只读。
- `WorkflowReview.tsx`、`WorkflowDraftView.tsx`、`DraftNodeGraph.tsx`、`workflow-canvas.tsx`、`canvas.tsx` 统一接入任务、包、依赖、诊断和实施骨架。继续使用双画布、已有检查器宽度及窄窗口抽屉。依赖可跳转到两端，显示端口、产物及匹配的诊断。工程任务编辑继续调用 `forms.tsx` 的 TaskEditor 和原服务端版本检查。实施约束保存在既有任务描述字段中。
- `ChangePanel.tsx` 将修改请求限制到当前草稿和任务或工作包。快捷建议只填充输入。草稿输入和待审提案按项目、草稿、对象缓存于本次应用会话。提交沿用局部修改接口，应用校验基准版本、目标及后端校验结果。
- `TaskDiff.tsx`、`change-model.ts` 与 `PlanReviewTools.tsx` 复用语义 Diff。文本显示前后值，依赖、产物、验收和需求按条目展示，原始 JSON 在高级详情。
- `PlanningActivity.tsx` 与 `activity-model.ts` 以实际 Run 事件和检查点组织阶段，分页按事件 ID 去重。历史切换隔离状态，失败及补充信息置顶。复用 `PlanningWorkspace.tsx` 的取消、重试、打开候选和按 Run 轮询。
- 参考了 [Codex 变更审核](https://learn.chatgpt.com/docs/code-review)、[Linear 任务](https://linear.app/docs/issues)、[Cursor 局部编辑](https://cursor.com/docs/inline-edit/overview)、[Figma 上下文属性](https://help.figma.com/hc/en-us/articles/360039832014-Design-prototype-and-explore-layer-properties-in-the-right-sidebar) 和 [GitHub PR 审核](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/reviewing-changes-in-pull-requests/reviewing-proposed-changes-in-a-pull-request)。

## 浏览器验收

验收使用真实 FastAPI、独立 SQLite 和明确标识的离线提供器。没有调用在线模型。使用 Node.js 24 构建前端后，在仓库根目录运行 `python tests/fixtures/ui3_canvas_fixture.py` 可启动 8020 端口的独立测试项目。

- 任务概览、依赖、产物、验收均在浏览器检查。通过上游链接跳转，在任务编辑模式保存名称、取消临时修改，版本切换保护可选择继续编辑或放弃修改。
- 检查了工作包摘要、跨包任务、进入子工作流、控制边检查器、端口信息及冻结计划只读。深色采用 1440×900，浅色采用 1150×800 并实测抽屉打开和折叠。
- 通过快捷建议填表，切换任务确认输入隔离，返回原任务保留输入。生成和阅读语义化提案，确认后草稿由 r2 变为 r3，验收条件实际更新。双标签并发保存随后拒绝旧提案，禁用应用。重新读取后确认草稿到 r5，旧提案仍不可应用，可显式放弃。跨项目切换保留各自计划范围。
- 真实活动覆盖等待补充、已验证工作包、阶段失败、运行取消、恢复尝试和新运行完成。一次取消后的恢复运行由后端返回 Token 预算不足。随后经界面新发起渐进式规划，实测跑完并打开候选草稿。
- 前端测试 42/42 通过，含 4 项新增语义差异、版本保护、活动去重和终态分类回归。局部修改、分阶段规划和增量 API 回归 17/17 通过。生产构建保留 Vite 主包体积告警。

前端按 HTTP 结果显示等待和失败。直接规划模式的中间产物和阶段更少，活动按接口提供的实际数据展示。助手缓存为当前应用会话，刷新后不会恢复输入或未确认提案。模型生成结果仍受实际模型配置、规划输入及已有边界校验约束。

## 真实浏览器截图

- [任务阅读 · 深色](assets/planning-ui-3/task-read-dark.jpg)
- [任务编辑](assets/planning-ui-3/task-edit-dark.jpg)
- [工作包检查器](assets/planning-ui-3/package-dark.jpg)
- [依赖检查器](assets/planning-ui-3/edge-dark.jpg)
- [局部规划助手](assets/planning-ui-3/assistant-dark.jpg)
- [修改提案与语义差异](assets/planning-ui-3/proposal-dark.jpg)
- [过期提案拒绝](assets/planning-ui-3/stale-proposal.jpg)
- [实时规划活动](assets/planning-ui-3/activity-live.jpg)
- [失败状态](assets/planning-ui-3/activity-failed.jpg)
- [取消状态](assets/planning-ui-3/activity-canceled.jpg)
- [任务阅读 · 浅色窄窗口](assets/planning-ui-3/task-read-light-narrow.jpg)
