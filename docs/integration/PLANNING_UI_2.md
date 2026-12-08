# UI-2 工作流画布验收

UI-2 基于 UI-1 提交 `98cd7a2`，在 `codex/planning-ui-2` 独立工作树开发。开发前核对了集成工作树和 UI-1 工作树。审计覆盖两套画布、工作区布局和侧栏、真实节点目录、控制边、数据绑定与工作包编译器。

## 实现与复用

- `workflow-canvas.tsx` 和 `workflow.css` 提供统一节点外观、控流与数据端口、选中与校验样式、三档语义缩放。工程审核和验证来自既有任务类别或阶段，运行期仍使用签收声明中的节点类型。
- `workflow-relations.ts` 和 `WorkflowScopeDetails.tsx` 区分控制、产物和工作包汇总关系。边详情展示端口和产物。跨包入口按真实任务 ID 下钻，校验问题可定位到存在的边或节点。未声明为节点输出的数据源保留其原始契约。
- `WorkflowReview.tsx`、`DraftNodeGraph.tsx` 和 `WorkflowDraftView.tsx` 复用规划侧栏与检查器，协调包摘要、双击下钻、面包屑、任务搜索与版本保护。子图视口按项目、工作流、层级存储在当前浏览器，主图继续使用原有服务端布局契约。
- `canvas-navigation.tsx`、`canvas.tsx` 和 `canvas-tools.ts` 共享选择、平移、缩放、适配、小地图和 PNG 导出。节点画布的注释入口进入任务画布的放置模式，复用既有注释保存。冻结计划的工程内容只读，允许保存布局。
- `workflow.ts` 保留真实控制 DAG，用邻接表计算分层，再按上下游位置稳定排序。数据边与跨包产物绑定不参与拓扑排序。自动布局支持恢复已被覆盖的手动位置，拖动只在结束时写回工作区。
- 设计参考包括分组导航、依赖聚焦、节点配置和端口语义。 [n8n 画布分组](https://docs.n8n.io/build/understand-workflows/workflow-components/canvas-groups.md) · [Dagster 资产选择](https://dagster.io/docs/guides/build/assets/asset-selection-syntax) · [Dify 知识检索节点](https://github.com/langgenius/dify-docs/blob/main/en/self-host/use-dify/nodes/knowledge-retrieval.mdx) · [Blueprint 节点与连线](https://dev.epicgames.com/documentation/unreal-engine/nodes-in-unreal-engine) · [React Flow 性能](https://reactflow.dev/learn/advanced-use/performance)

## 浏览器和测试

本地 FastAPI 使用隔离 SQLite 和测试计划。前后对照使用同一离线规划提供器生成相同的三包校验场景。10、30、60、100 项场景明确标为测试数据，运行期 RAG 来自仓库的签收规格和运行流测试夹具。本轮没有调用在线模型。

- 验证包摘要、子图进入与返回、任务 ID 搜索定位、跨包跳转、直接和传递高亮、关闭聚焦、数据边的源产物与目标槽位、低高缩放、小地图开关、拖动、自动布局、恢复手动布局和保存。
- 验证草稿有添加任务入口，冻结工程图无该入口且可移动卡片。版本切换时先保留未保存内容，再显式放弃并切换。节点工作流的注释入口切到任务画布放置模式。实测注释编辑和保存，以及 PNG 下载（3744×628）。
- 核对深色、浅色、1150×800 检查器抽屉及沉浸模式。签收运行流显示检索、LLM 和真实数据边。
- Node.js 24 前端测试 38 项通过，其中新增 6 项，覆盖关联边、无效端点定位、任务身份、工程验证分类、语义缩放和分层布局。TypeScript、Vite 生产构建、Git diff 检查通过。Vite 保留大包体积告警。

| 任务数 | 全局节点 / 关系 | 定位后的子图节点 | 浏览器打开并切到节点工作流 | 浏览器交互组合 | 布局及依赖算法均值 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 10 | 11 / 18 | 11 | 949 ms | 2139 ms | 0.04 ms |
| 30 | 8 / 7 | 7 | 948 ms | 2194 ms | 0.10 ms |
| 60 | 14 / 17 | 7 | 619 ms | 2166 ms | 0.13 ms |
| 100 | 12 / 14 | 12 | 942 ms | 2146 ms | 0.17 ms |

浏览器交互组合含缩放、平移、自动布局、搜索、定位、高亮和拖动，计时包括浏览器桥接与页面等待，未测量帧率、P95 或低端设备。原任务画布另一次实测同时呈现 100 个工程任务和 119 条边。工作包依赖链很长时，全图适配后的文字仍小，依靠下钻、搜索或局部放大阅读。PNG 延续位图绘制，保留标题和连线路径，呈现与屏幕组件存在差异。画布注释沿用任务画布的位置与布局。

在仓库根目录使用已安装依赖和 Node.js 24，先运行 `node --test frontend/tests/*.test.mjs` 与 `npm --prefix frontend run build`，再运行 `python tests/fixtures/ui2_canvas_fixture.py`。终端输出测试项目的 URL 路径，服务监听本机 8019。

## 真实浏览器截图

| 画面 | 截图 |
| --- | --- |
| UI-1 全局基线，1440×900 | [查看](assets/planning-ui-2/before-global.jpg) |
| UI-2 全局，1440×900 | [查看](assets/planning-ui-2/after-global.jpg) |
| 深色工作包摘要 | [查看](assets/planning-ui-2/package-dark.jpg) |
| 深色子工作流 | [查看](assets/planning-ui-2/subflow-dark.jpg) |
| RAG 实施骨架与低缩放 | [查看](assets/planning-ui-2/low-zoom.jpg) |
| 高缩放节点 | [查看](assets/planning-ui-2/high-zoom.jpg) |
| 上下游连线聚焦 | [查看](assets/planning-ui-2/dependency-focus.jpg) |
| 1150×800 浅色抽屉 | [查看](assets/planning-ui-2/light-narrow.jpg) |
| 100 项任务的沉浸式实施骨架 | [查看](assets/planning-ui-2/complex-100.jpg) |
| 签收 RAG 运行期工作流 | [查看](assets/planning-ui-2/runtime-rag.jpg) |
