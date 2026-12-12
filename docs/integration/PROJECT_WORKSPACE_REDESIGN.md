# WorkFlow S3-R2 项目工作区改版

## 源仓库基线

| 仓库 | 本地分支及 SHA | 锁定前端依赖 |
| --- | --- | --- |
| WorkFlow 改前 | `main` / `9ef132a96e47b3d572d7f00188a279ef176f578e`（以 `9ef132a` 为基线） | React/React DOM 19.3.1、Vite 7.3.8、TypeScript 5.9.3、XYFlow 12.12.1 |
| muti-agent-discussion | `main` / `5f7181572b59c73ed36d97e7705e0bfaaa9af208` | React/React DOM 19.3.1、Vite 7.3.8、TypeScript 5.9.3 |
| SE-lib | `main` / `1ff5a3b4c5f37b8a52e8409a8b85b1fcc22fb551` | React/React DOM 19.3.1、Vite 7.3.8、TypeScript 5.9.3、XYFlow 12.12.1 |
| wf-observability | `main` / `d2123ad1b9a08ccfdebfc6fc58e69b7ed9df77a3` | 原型前端采用原生 JS、HTML、CSS |

核对 WorkFlow 的 S1、S2、S3 报告及实际工作区代码。讨论源树中保留了会话布局、侧栏、主题、Composer、读取滚动与规格检查器。SE-lib 源树恢复重点包括 `main.tsx` 专业栏位、`forms.tsx` 结构化字段、`workspace-panels.tsx` 的索引和批次、`canvas.tsx` 与工具栏，以及 `backend-panel.tsx` 对版本、布局和运行的组织。上游客户端与原始浏览器存储分别对应旧服务端 DTO 和独立应用数据。wf-observability 的原型包含运行画布、事件时间线和按序回放，当前保留独立路由用于后续绑定真实执行。

## 实施

- **全局首页与项目 API**。使用已有 Project 服务创建、搜索、分页、最近访问、重命名、归档和恢复。项目摘要由服务端维护，阶段来自实际签收规格、运行或交付引用。访问阶段页不写入业务阶段。
- **项目路由**。首页、全局设置、项目概览和各阶段支持直接访问、刷新、浏览器前进和后退。讨论与已访问的规划工作区在同一项目内保持挂载。讨论会话和临时输入按 Project 隔离，规划有离开和切换版本的未保存提示。
- **讨论**。使用原讨论主体、侧栏、规格和 Composer 样式。新建讨论只向当前 Project 提交。签收后点「进入规划」会核对原有工程门禁并在符合条件时提交交接，保留原签收 JSON 导出与手动交接入口。
- **规划**。复用 SE-lib 的专业侧栏比例、工作区布局、任务表格、索引、并行批次和结构化 TaskEditor。恢复设计规格入口与布局管理，签收规格在规划内只读。保留 S3 画布、确定性编排、任务草稿与布局 CAS、冻结历史、过期影响和 S4 准备信息。
- **样式**。规划原始样式限定在规划根，保留 SE-lib 深浅主题变量和画布比例，主题偏好与讨论联动。版本和布局使用规划根内的侧栏插槽。讨论侧栏仅在讨论页显示。
- **数据库**。扩展 S2 项目表及列表响应，旧行补上更新时间。FastAPI 继续以同一个 SQLite 和同进程端口运行。归档保留历史，阻止新讨论与新规划入队，恢复后可继续。用本机旧库的 SQLite 备份副本验收升级，原项目及会话 ID 均保留。

## 视觉证据

在 Windows 上运行原讨论服务、原 SE-lib Vite 预览、改前 WorkFlow 和融合后 WorkFlow。截图为 Chromium 1440 × 900。讨论对照使用同一段会议室需求和模拟工作草稿。规划对照从原 SE-lib 的「从示例创建」读取同一份规格和三项任务，作为 WorkFlow 测试数据库的固定候选，由真实 API 编排与审核。

| 对照 | 截图 |
| --- | --- |
| 原讨论、改前 WorkFlow、S3-R2 | [原讨论深色](r2-screenshots/01-original-discussion-dark.png) · [S3 讨论深色](r2-screenshots/02-s3-discussion-dark.png) · [S3-R2 讨论深色](r2-screenshots/06-discussion-dark.png) |
| 新入口 | [项目首页](r2-screenshots/05-home-dark.png) |
| 工作流画布 | [SE-lib 原画布](r2-screenshots/03-original-planning-light.png) · [S3-R2 画布](r2-screenshots/07-planning-light.png) |
| 任务编辑 | [SE-lib 原编辑器](r2-screenshots/04-original-task-editor-light.png) · [S3-R2 编辑器](r2-screenshots/08-task-editor-light.png) |

讨论主要差异是新增项目级导航与同项目历史。规划主要差异是全局项目导航、已签收规格只读、统一服务侧栏以及服务端冻结控制；任务索引根据服务端批次分组。

## 测试与复跑

- Python `python -m pytest -q -rs tests backend/tests spec_handoff/tests --basetemp .tmp/r2-release`，552 通过、9 跳过。
- TypeScript 与生产构建 `npm.cmd --prefix frontend run build` 通过。前端 24 项测试通过，命令为 `node --experimental-strip-types --test tests/*.test.mjs`（在 `frontend` 目录）。
- Chromium 项目级测试验证首页创建与恢复、讨论签收、缺少工程条件时不越过门禁、签收后正式交接、同项目规划深链接、编辑和重编排、注释与布局恢复、PNG 导出、冻结和执行准备、项目搜索、归档与恢复、同项目讨论历史。浏览器回归使用独立的 SQLite 测试库。

从仓库根目录生成一个尚未存在的临时数据库，然后用项目现有 Windows 命令启动。浏览器脚本会修改此测试数据库。

```powershell
python scripts/seed_project_workspace_browser.py .tmp/r2-browser.sqlite3
$env:DISCUSSION_DB = (Resolve-Path .tmp/r2-browser.sqlite3).Path
$env:DISCUSSION_AGENT_MODE = 'simulation'
python -m uvicorn backend.main:app --host 127.0.0.1 --port 18946
# 在另一终端运行
node scripts/check_project_workspace_browser.mjs '<chrome.exe 路径>' .tmp/r2-browser-shots http://127.0.0.1:18946
```

## 验证边界

在线 PM 沿用已有配置，本轮使用固定候选与模拟讨论。原 SE-lib 的浏览器本地任意快照与写规格入口由 WorkFlow 服务端冻结版本和签收入口承接；直接导入任意任务 JSON 与无候选从零建立服务端草稿未接入。高级字段使用结构化编辑，服务端仍校验。跨项目或刷新时规划未提交变更需要确认，讨论正文通过浏览器临时缓存恢复。实际执行、观测回放及交付仍待接入。当前样式隔离使用现代浏览器 CSS `@scope`，Windows Chromium 已验证。
