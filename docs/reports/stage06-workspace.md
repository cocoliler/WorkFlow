# Design Room 规格演进工作台 · Stage 06.1

本轮交付源码审计、完整交互设计、共享视觉样式，以及前后真实浏览器对照。6.2 至 6.6 保留为独立实施步骤。

## 源码审计

开发基线为工作区的 `2e6f010` 及未提交的 Stage 01–05 实现。该提交与本地缓存的 `origin/main` 一致。Agent 角色配置分支 `6fd23a1` 仍独立，主线与该分支分别有 6 和 1 个独有提交。审计以实际运行的 API、源码和前次评估记录为准。[Stage 05 报告](stage05-spec-gaps.md)

| 区域 | 仓库现状 | 后续设计决策 |
| --- | --- | --- |
| 讨论主区与输入框 | `Workbench.tsx` 同时管理请求、状态、选版、消息定位、变更和输入；`AgentComposer`、`ComposerParts` 和 `ComposerMenu` 已支持显式模式、引用、键盘和按需菜单 | 保留一个输入框。后续按领域提取状态投影及交互控制，保持用户输入、选版及滚动位置 |
| 消息时间线 | `DiscussionCards`、`DiscussionActivity`、`DiscussionMessageText` 和 `discussionTimeline` 已有三档阅读模式、角色标识、聚合进度、来源定位；执行明细可展开 | 默认按角色突出结论和设计贡献，技术和流程细节保留在同一消息的展开层 |
| 导航与布局 | `DiscussionSidebar` 管理历史、团队和设置；`discussionLayout.css`、`workbench.css`、`specPanel.css` 和 `composer.css` 共同控制三栏及窄屏。阶段三至五的卡片各自声明表面、间距和层级 | 左栏导航与人员，中央决策与演进，右栏版本与成果。沿用现有折叠和专注模式，缩窄时由已有面板切换 |
| 变更 | ChangeRequest、ImpactReport、SpecPatch、执行计划和进度台账均有真实 API。影响报告以报告 ID 作为 React 键，重新分析会重建卡片。影响报告、执行状态和补丁各有自己的投影 | 6.3 按 change_id 稳定挂载，以报告 ID 校验操作。真实对象数、目标版本及评审对齐同一条变更 |
| 规格阅读 | `DiscussionSpec`、`WorkingDraftCard`、`WorkingDraftStructure` 和 `SpecOverview` 可查看多类成果；`SpecRequirements`、`specRevisionNotes` 的批注带会话、草稿、修订版与需求 ID，但提交时会组合为文本 | 6.4 在条目发起处保留结构化目标。历史只读，保持当前版本标签及返回入口 |
| 差异 | `SpecChanges` 与 `specDiff` 目前按稳定 ID 比较需求及验收条件。实际改名测试的补丁正确记录产品名变化，候选稿差异页仍显示 0 项需求条目变化 | 6.4 结合真实版本字段、补丁 lineage 与变更记录处理替代、拆合、流程和约束。关系不可确认时显示已知事实 |
| 评审与完成 | `ReviewFindings` 可显示评审结论和级别。后端已有评审、签收、部分非阻断处理与有限收敛路径，仓库未找到独立的 `ReviewPolicy` 契约。当前既有测试允许部分 `REVISE` 候选签收，补丁后另有匹配哈希及通过的严格门禁 | 6.5 先确定后端对必要整改、非阻断建议、签收能力及有限收敛的权威投影，再覆盖 UI 状态。运行状态和评审结论分开呈现 |
| 故障与恢复 | `discussions.ts` 提供统一 API 和错误类型，页面分别维护恢复提示。现有影响、执行、补丁、历史与导出各有错误入口 | 后续用一致提示说明原因、成果是否保存、影响的操作和可执行的恢复步骤，保留技术诊断 |

## 官方调研

| 来源 | 借鉴 | 适用边界 |
| --- | --- | --- |
| [Codex 界面与线程内审阅](https://openai.com/index/introducing-the-codex-app/) · [Codex 输入区公开源码](https://github.com/openai/codex/blob/main/codex-rs/tui/src/bottom_pane/mod.rs) | 主线保留对话，成果、差异、批注和确认紧贴相应决策；输入区及审批状态按需切换 | Design Room 的对象是已版本化规格，设计采用自己的三栏和领域状态 |
| [Claude Code 权限模式](https://code.claude.com/docs/en/permission-modes) · [会话恢复界面](https://code.claude.com/docs/en/how-claude-code-works) | 先审阅计划再执行，暂停或失败可接续同一会话 | 以项目基线和变更授权为准，避免引入工具权限配置面板 |
| [Cursor Review Changes 官方发布截图与说明](https://cursor.com/changelog/0-49) | 对话结束后就近查看差异，将修改反馈定位到具体内容 | 按规格对象和版本审阅，保留现有的统一安全合并 |
| [Linear 状态及活动界面](https://linear.app/docs/my-issues) | 克制的状态标签、规整间距和可追溯活动，历史活动与当前任务同时可读 | 讨论仍是主视图，工作台以规格交付为中心 |
| [GitHub 评审机制](https://docs.github.com/en/pull-requests/concepts/giving-reviews) · [版本化差异审阅](https://docs.github.com/en/pull-requests/how-tos/review-pull-requests/reviewing-proposed-changes-in-a-pull-request) | 整体评审与对象批注共存，已阅范围及版本有清楚边界 | 复用现有规格签收及导出契约，版本菜单保留历史只读 |

## 用户流程与状态边界

| 用户意图 | 主入口和关键反馈 | 写入边界 |
| --- | --- | --- |
| 开始项目、提问或指定分析 | 在讨论输入想法，查看工作草稿，再进入规格。普通提问与专业分析保留显式模式和版本引用 | 只有明确用户输入才改变项目要求，提问和分析使用现有只读上下文 |
| 修改现有规格 | 从输入框或需求条目提出修改，显示基线及触及对象；补充信息后确认计划，预览并应用补丁 | 真实应用才产生新版。范围、版本或授权冲突时重新定位基线 |
| 完善设计缺口 | 选择必要项或部分建议，业务问题集中呈现，可暂缓普通建议 | 缺口发现独立于执行；确认后仍经原有变更和补丁门禁 |
| 处理评审 | 评审定位到对象和证据。必要修订进入定向变更；需用户决定的业务事实进入待澄清 | 评审意见和用户决策分开留痕。必需条件满足时，可直接签收或继续可选完善 |
| 执行与恢复 | 默认显示当前阶段、真实任务数量和待操作事项。失败后定位具体任务，使用真实重试、暂停和恢复能力 | 预算或停滞保持原有成果并保留执行状态。确认旧基线失败时提示返回当前版本 |
| 历史与交付 | 右栏查历史及版本差异。签收只指向实际可签收的当前规格，然后导出 FlowStudio JSON | 历史只读，签收结果与版本及评审绑定，导出继续由现有接口校验 |

用户此前看到的账号修订停滞属于「已分析、待澄清」。后续 6.3 应把待回答事实和补充入口放在一起，6.5 再对接后端必要整改与可交付状态。现有真实业务门禁持续有效。

## 6.1 视觉实现

沿用 `visualHierarchy.css` 中按主题定义的导航、画布、右栏、输入域、弹层、分隔线及语义颜色。这次集中管理 8、12、16 和 28px 间距，8px 控件和 12px 成果表面圆角，以及 12px 辅助文字与 15px 正文。变更、补丁、执行、完善建议使用相同边框/标题/状态样式。补丁和执行在外卡片内以分隔线划分，成果卡片、评审结论和右栏标题采用同一视觉基础。窄屏控件可换行，聚焦、悬停、失败和待决保留可辨识的语义。

| 文件 | 改动 |
| --- | --- |
| `frontend/src/visualHierarchy.css` | 复用主题基础，新增共享表面、间距、焦点、状态标签及分节样式 |
| `frontend/src/changeImpact.css` 与 `frontend/src/specGaps.css` | 移除各自的重复表面规则，使用公共间距和辅助文字 |
| `frontend/src/ChangeImpactCard.tsx`、`frontend/src/SpecGapCard.tsx` | 接入共享表面、标题及状态标签 |
| `frontend/src/ChangeExecutionPanel.tsx`、`frontend/src/SpecPatchCard.tsx` | 使用同一分节样式，保留操作和数据绑定 |
| `scripts/check_spec_evolution_browser.mjs` | 真浏览器操作界面，检查版本隔离、键盘和响应式布局，并保存截图 |
| 本报告和 `docs/reports/assets/stage06/` | 调研、过程、升级前后截图及后续范围 |

本轮 API 请求、后端业务状态与持久化均沿用现有实现。设计与组装采用现有 React 和 CSS，未引入依赖。

## 浏览器截图与验收

每次运行使用独立的 SQLite 实例、FastAPI 和模拟 Agent 生成的会议室预约项目。浏览器通过真实界面进入改名影响分析、确认计划、生成并应用补丁，检查预览仍为 v1、应用后为 v2 且需求未变。历史版本浏览后，API 返回的当前候选稿始终是 v2。浅色与深色均有截图，键盘可打开模式选择，Esc 关闭并归还焦点。

| 浏览器画面 | 升级前 | 升级后 |
| --- | --- | --- |
| 讨论区与规格成果 · 深色 | [查看](assets/stage06/before-discussion-dark.png) | [查看](assets/stage06/after-discussion-dark.png) |
| 讨论区与规格成果 · 浅色 | [查看](assets/stage06/before-discussion-light.png) | [查看](assets/stage06/after-discussion-light.png) |
| 设计完善建议 | [查看](assets/stage06/before-suggestions-dark.png) | [查看](assets/stage06/after-suggestions-dark.png) |
| 影响与确认 | [查看](assets/stage06/before-impact-dark.png) | [查看](assets/stage06/after-impact-dark.png) |
| 补丁与执行 | [查看](assets/stage06/before-patch-dark.png) | [查看](assets/stage06/after-patch-dark.png) |
| 三栏和版本差异 | [查看](assets/stage06/before-diff-light.png) | [查看](assets/stage06/after-diff-light.png) |
| 历史规格 | [查看](assets/stage06/before-history-light.png) | [查看](assets/stage06/after-history-light.png) |
| 390px 窄屏 | [查看](assets/stage06/before-mobile-light.png) | [查看](assets/stage06/after-mobile-light.png) |

- 前端单元测试 24 项通过，TypeScript 类型检查和 Vite 生产构建通过。
- 后端接口、影响、补丁、执行、缺口、编排及交付测试 120 项通过、6 项跳过。跳过项为需显式启用的在线评估及模拟基准。
- 实测 1920、1440、1280、1024、390px 均无页面水平溢出，完善卡片和输入模式在检查场景可用。正文在深/浅画布上的静态对比分别约 15.26:1、15.28:1，辅助文字约 8.27:1、6.92:1。
- 两次构建均转换 322 个模块。CSS 从 76,487 增至 79,138 字节，压缩后约增加 0.47 kB。JS 从 586,092 增至 586,476 字节，生产构建仍有单包体积提示。真实模型延迟、长会话性能和完整辅助技术评估留待 6.6。

复跑时将两个构建分别接到使用临时数据库的本地模拟服务。从仓库根目录运行 `node scripts/check_spec_evolution_browser.mjs before 18981 18983 docs/reports/assets/stage06`，升级后对应参数为 `after 18991 18993`。默认 Chrome 支持传入其他 Chromium 路径。本次自动化宿主需要临时设置 `WORKBENCH_BROWSER_NO_SANDBOX=1` 才能完成本地 CDP 浏览器测试。

## 后续子阶段与当前限制

| 阶段 | 接入条件和仍需验证内容 |
| --- | --- |
| 6.2 | 确定角色贡献和证据的共同展示结构；测试长内容、Markdown、输入保存及三档阅读一致性 |
| 6.3 | 统一 ChangeRequest 的真实状态及复查授权；浏览器验收管理员审核、选择部分完善项、明确答复影响报告以及定向失败恢复 |
| 6.4 | 对齐对象 ID、补丁 lineage、基准和目标版本；扩展流程、关系、硬约束和拆合展示；目前浏览器只验证现有需求差异及历史只读 |
| 6.5 | 先验证 Stage 05.6 后端评审能力投影，覆盖建议可保留时的 PASS、必要整改和复评、签收、实际兼容导出；本轮接口和交付测试通过，独立浏览器异常恢复与最终导出流程尚未执行 |
| 6.6 | 在前四项稳定后扩展浏览器端到端矩阵、五档宽度完整操作、性能和辅助技术测试 |

当前的联调样本 v2 从真实模拟 Reviewer 得到 `revise`。截图保存该结果，浏览器 PASS、阻断修订后的 PASS 及已签收截图仍待对应子阶段验证。
