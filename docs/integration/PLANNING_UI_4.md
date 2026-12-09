# UI-4 规划审核、版本与工程交付验收

UI-4 基于 UI-3 的 `9824833` 开发于独立工作树。审计时集成分支 `integration/r2` 位于 `760f0cb`，包含第三部分的计划兼容性查询及执行入口。UI-4 的实现仅变更规划前端和回归资料。

## 变更与复用

- `PlanningReviewCenter.tsx` 和 `review-center.css` 将审核、需求追踪、版本历史、差异和工程交付放在同一抽屉。四层校验通过现有 `GET /validation` 读取并重新计算。阻断、警告和待处理分开展示。界面将工程语义层标为确定性规则，并说明现有接口没有独立模型审核结果。
- `WorkflowReview.tsx` 保留草稿版本、签收规格、冻结基准和增量差异摘要的门禁。确认假设后提交原 `POST /freeze`，服务端继续处理并发冲突。冻结成功后打开新版本的工程交付。冲突时提供重新读取版本及重新检查。
- `review-model.ts` 从源规格、任务和工作包派生需求追踪，保留后端覆盖结论。诊断只使用真实任务 ID、结构化边引用或明确的任务数组路径。定位后复用 UI-2 选择、视口与上下游高亮。无法投影的草稿使用任务画布，缺少目标的诊断保留原始范围。
- `PlanReviewTools.tsx` 和 `change-model.ts` 复用 UI-3 的 TaskDiff，用于后端增量差异及当前项目历史版本对比。历史对比和画布标记只读。删掉的任务在清单里显示，现存任务在 `canvas.tsx` / `workflow-canvas.tsx` 和两个图入口组件上标记。
- `EngineeringPackagePanel.tsx` 直接读取冻结版本的 Engineering Plan Package，复用 JSON 下载和以 Hash 登记交接的接口。登记、能力绑定和执行就绪各自呈现。集成分支的 `execution-compatibility` 响应匹配当前计划与包 Hash 时提供 `/projects/{projectId}/execution?plan={planId}`。没有该接口时保留真实的执行准备数据链接。
- 界面参考 [GitHub 审核门禁](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches)、[GitLab 质量诊断](https://docs.gitlab.com/ci/testing/code_quality/)、[Vercel 交付记录](https://vercel.com/docs/deployments)、[Figma 版本历史](https://help.figma.com/hc/en-us/articles/360038006754-View-a-file-s-version-history) 与 [Terraform Plan](https://developer.hashicorp.com/terraform/cli/commands/plan)。

## 实测

测试项目运行于真实 FastAPI 和隔离 SQLite，模型响应由明确标识的离线提供器生成。使用 Node.js 24 构建后，可在仓库根目录运行 `python tests/fixtures/ui4_review_fixture.py` 复现三个验收项目。

- 浏览器实测正常审核、普通警告、真实阻断、未覆盖需求筛选、签收规格来源、定位工作包子图与任务检查器、假设确认及冻结。双标签保存新修订后实际提交旧修订，服务端拒绝冻结。重新读取后成功冻结 v2。
- 浏览器实测历史冻结只读、版本切换的未保存保护、派生草稿、任意版本比较、项目切换和局部提案生成/放弃。重新签收规格后，影响分析显示 2 项受影响、1 项保留。实际发起增量规划并打开候选，验证节点图和任务画布差异标记，完成增量差异复核后才可冻结。
- 在浏览器实际下载 `engineering-plan-v2.json` 并登记交接，确认响应中的包已登记而执行尚未就绪。使用集成分支的 `compile_package` 检查浏览器下载的原文件，校验包 Hash、版本和工作流契约均通过。集成后端搭配 UI-4 构建的浏览器实测确认，执行入口携带准确的项目和冻结计划 ID，且状态仍显示尚未就绪。未绑定执行器，也未启动外部 Agent。
- 真实深色浏览器截图采用 1440×900，浅色检查采用 820×740。前端测试 46/46 通过，含 4 项 UI-4 新增测试。原有交付、增量、工作流、局部修改和渐进规划 API 回归 51/51 通过。集成分支另有 1 项原生执行交接契约测试通过。TypeScript、Vite 生产构建和 Git diff 检查通过。Vite 仍提示主包体积。

浏览器未调用在线模型，也未实际执行工程任务。当前 API 没有逐条需求的人工审核或执行验收结论。后端允许部分编辑后的冻结计划使用扁平工程投影，交付摘要如实显示返回的模块数。历史列表使用现有接口提供的版本范围。

## 真实浏览器截图

- [规划审核中心 · 深色](assets/planning-ui-4/review-dark.jpg)
- [阻断诊断及范围](assets/planning-ui-4/blocked-dark.jpg)
- [需求追踪](assets/planning-ui-4/trace-dark.jpg)
- [版本历史](assets/planning-ui-4/versions-dark.jpg)
- [新版规格与影响分析](assets/planning-ui-4/impact-dark.jpg)
- [增量版本差异](assets/planning-ui-4/incremental-dark.jpg)
- [节点画布差异高亮](assets/planning-ui-4/canvas-diff.jpg)
- [冻结并发冲突](assets/planning-ui-4/freeze-conflict.jpg)
- [工程规划交付包](assets/planning-ui-4/package-dark.jpg)
- [规划审核中心 · 浅色窄窗口](assets/planning-ui-4/review-light-narrow.jpg)
- [集成后端返回的开发执行入口](assets/planning-ui-4/package-integrated.jpg)
