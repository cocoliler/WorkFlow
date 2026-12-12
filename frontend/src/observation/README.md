# 观测工作区开发指南

从项目左栏点「观测」，或打开 `/projects/<projectId>/observation`。工作区共享应用主题、项目切换和侧栏折叠。右侧检查器由当前选择打开。

| 文件 | 职责 |
| --- | --- |
| [ObservationWorkspace.tsx](ObservationWorkspace.tsx) | 视图选择、项目上下文、项目事件时间线与事件检查器 |
| [RunView.tsx](RunView.tsx) | 运行选择与全部 Run 视图：总览、只读工作流、Agent、事件、分析、回放、复盘、历史 |
| [runModel.ts](runModel.ts) | 读契约类型、请求封装、状态文案、时长格式化与拓扑分层 |
| [observation.css](observation.css) | 工作区范围内的布局、主题及窄屏处理 |

## 数据来源

九个视图都读同一份 FlowStudio 侧契约，不直接访问观测服务：

| 视图 | 读取 |
| --- | --- |
| 运行总览 / 工作流 / Agent / 分析 | `GET /api/v1/projects/{project_id}/runs/{run_id}` |
| 事件时间线 / 历史回放 | 快照 + `GET .../runs/{run_id}/events?after_seq=&limit=` |
| 事后复盘 / 运行分析中的 Token | `GET .../runs/{run_id}/report` |
| Run 历史 / 选择器 | `GET /api/v1/projects/{project_id}/runs?after=&limit=`，使用 `next_cursor` / `has_more` 分页 |
| 运行分析 / 事后复盘的账本证据 | `GET .../runs/{run_id}/evidence?at_seq=` |
| 项目事件（独立来源） | `GET /api/v1/projects/{project_id}/events` |

后端 `backend/observation/` 在转发前校验 `run_refs` 是否属于当前项目，所以页面拿不到跨项目数据，也不需要在前端做归属过滤。

## 行为约定

1. **选择与隔离**：Run 选择保存在组件内，切换项目立即清空 Run、快照、事件、报告、筛选与检查器；在途请求通过 `AbortController` 取消。
2. **实时与恢复**：先读快照，再按 `after_seq` 补读事件；事件按稳定 `event_id` 去重，`has_more` 时提供「加载更多事件」。
3. **回放隔离**：`at_seq` 独立于实时状态；只有「历史回放」视图会带该参数，离开视图即恢复最新快照。前后跳转取已加载的事件序号，不写任何状态。
4. **口径**：完成比例 = 成功任务数 ÷ 冻结计划任务数，分母为 0 显示「不适用」；任务耗时是全部 Attempt 之和，墙钟耗时单列；Token 缺失为 `null`，已采集到的 0 显示为 0，并显示记录覆盖；无可信价格数据时成本为「未采集」。
5. **空状态**：没有登记的 Run、观测服务离线、快照读取失败、事件为空各有独立文案；观测离线时已登记的 Run 仍列出，并标记 `observed: false`。历史列表和事件时间线均支持游标续读。

## 验证

```powershell
# 仓库根目录
.\.venv\Scripts\python.exe -m pytest tests/test_observation_api.py -q
npm.cmd --prefix frontend run build
.\scripts\run-observatory.ps1     # 另开窗口
```

登记一条真实运行：

```powershell
$run = (Invoke-WebRequest http://127.0.0.1:8010/api/v1/runs -Method Post -ContentType application/json `
  -Body '{"profile_id":"lightweight-service-v1","scenario":"retry"}' -UseBasicParsing).Content | ConvertFrom-Json
$body = @{ run_id = $run.run.id; plan_revision_id = '<冻结计划 ID>' } | ConvertTo-Json
Invoke-WebRequest "http://127.0.0.1:18978/api/v1/projects/<项目 ID>/runs" -Method Post `
  -Headers @{ 'Idempotency-Key' = [guid]::NewGuid().ToString() } -Body $body -ContentType application/json
```

浏览器截图回归脚本 [scripts/check_project_workspace_browser.mjs](../../../scripts/check_project_workspace_browser.mjs) 仍然可用，需要本机 Chrome；没有浏览器时以接口级验证为准。

[观测功能专项开发交接](../../../docs/integration/OBSERVABILITY_IMPLEMENTATION_SPEC.md) · [来源研究、事件映射和截图](../../../docs/integration/OBSERVABILITY_UI_DESIGN.md) · [E/F 接入与读契约](../../../docs/integration/WF_OBSERVE.md)
