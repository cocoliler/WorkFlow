# 观测工作区开发指南

从项目左栏点「观测」，或打开 `/projects/<projectId>/observation`。工作区共享应用主题、项目切换和侧栏折叠。右侧检查器由当前选择打开。

| 文件 | 职责 |
| --- | --- |
| [ObservationWorkspace.tsx](ObservationWorkspace.tsx) | 视图选择、项目上下文、项目时间线和事件检查器 |
| [RunView.tsx](RunView.tsx) | 总览、工作流、Agent、分析、回放、复盘和历史的页面框架 |
| [observation.css](observation.css) | 工作区范围内的布局、主题及窄屏处理 |

## S4 接入顺序

1. 先建立当前项目的 Run 列表及快照读口，以服务器归属验证项目和 Run。将 Run ID、冻结规格、计划版本、绑定及状态放进总览。
2. 工作流和回放共用现有规划 React Flow 画布的只读模式。画布拓扑绑定冻结版本，节点只读取对应快照。Agent 视图按真实执行实例列出活动和 Attempt。
3. 给执行流定义独立的 Run 游标。项目流的 `next_cursor` 仅作项目日志分页。窗口切换以及切换项目时取消挂起请求，清除越界选择。
4. 检查器扩展为 Run、任务、尝试和调用详情。接入日志、Diff、审批、测试和产物时，使用受控读取和服务端动作校验。历史回放固定到真实事件序号，使用独立于实时状态的快照。
5. 分析展示可核对的计数与分母。未采集的耗时和 Token 保留缺失状态。复盘先呈现事实与证据，再展示可区分的建议。

现有项目时间线使用 `GET /api/v1/projects/{project_id}/events`。可通过创建项目、签收规格或冻结计划验证实际事件。前端构建与离线回归命令见仓库 README。

## 重现截图与浏览器回归

在仓库根目录创建并构建本地环境后，使用独立临时数据库和端口启动验收服务。先在一个 PowerShell 窗口运行以下命令，保持服务开启。

```powershell
$evidence = Join-Path ([IO.Path]::GetTempPath()) ('workflow-observation-' + [guid]::NewGuid())
New-Item -ItemType Directory -Path $evidence | Out-Null
$env:DISCUSSION_DB = Join-Path $evidence 'workspace.sqlite3'
$env:DISCUSSION_AGENT_MODE = 'simulation'
$env:DISCUSSION_INITIAL_DRAFT_MODE = 'draft_first'
$env:DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT = '0'
npm.cmd --prefix frontend run build
.\.venv\Scripts\python.exe scripts/seed_project_workspace_browser.py $env:DISCUSSION_DB
Write-Output $evidence
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 18976
```

在另一个 PowerShell 窗口运行浏览器检查，把第二个参数换成上一步打印的完整临时目录，并按本机情况调整 Chrome 路径。

```powershell
node scripts/check_project_workspace_browser.mjs 'C:/Program Files/Google/Chrome/Application/chrome.exe' '<临时目录>' 'http://127.0.0.1:18976'
```

脚本验证项目流程和观测视图，将 PNG 写入该临时目录。验收结束可在启动服务的窗口按 Ctrl+C 停止服务。

[观测功能专项开发交接](../../../docs/integration/OBSERVABILITY_IMPLEMENTATION_SPEC.md) · [来源研究、事件映射和截图](../../../docs/integration/OBSERVABILITY_UI_DESIGN.md)
