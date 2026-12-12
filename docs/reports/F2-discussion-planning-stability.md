# WorkFlow F2 讨论与规划稳定性审计

## 基线

2026-12-09 从干净的 F1 本地提交 `71cfab8` 切出 `fix/f2-discussion-planning`。该提交继承远程审计基线 `4074b0d`，包含已完成的 F1 请求、路由和状态修复。本轮保持既有初稿预算、签收条件、冻结契约、工作流画布与执行核心。

## 缺陷与修复

| 位置 | 修复前的触发与表现 | 根因和最小修复 | 修复后 |
| --- | --- | --- | --- |
| `frontend/src/PlanningWorkspace.tsx` 初始及增量加载 | 增量通知保留在当前工作区后，改变规格选择会重建加载回调。源码可确认两个加载 effect 都依赖该回调，可能同时读取。两个读路径的响应也可能乱序。 | 同一作用域保留一轮元数据加载。增量通知只选中对应运行并触发共同读取。新读请求取消其对应的旧读请求，离开工作区终止尚未完成的读取。 | 浏览器验证一次增量通知仅发出一轮元数据读取并选中对应 Run。有效历史选择保留，已不在最新列表中的选择回退。 |
| 同文件，运行轮询和写命令 | 浏览器注入一次短暂 HTTP 503，后续轮询读取成功，旧错误仍然可见。源码确认写命令和轮询共用运行列表，取消前的在途请求可能晚于取消后的读取。 | 列表错误随成功读取清除，和写命令错误分别保留。写入使用同步在途保护和既有幂等键，开始时取消在途列表读取，成功后用服务端回执更新现有 Run。活跃状态变化和卸载会清理轮询。 | 浏览器通过故障恢复、终态停止轮询、取消后释放旧的 `RUNNING` 响应三个检查。后台保留已提交的服务器操作。 |
| `frontend/src/Workbench.tsx` 规格交接 | 浏览器延迟原讨论的交接响应，切到设置再释放，旧响应仍导航到规划。 | 交接读写未使用现有会话取消信号，也未加入已有写入令牌。复用两者，忽略离开讨论后返回的结果。 | 同一延迟场景保持在设置页。有效交接的门禁、规格版本和调用参数沿用原有行为。 |

## 七项专项检查

| 专项 | 实际结论 |
| --- | --- |
| F2.1 初稿 | 离线通过。检查了初稿策略、角色提供方、执行与分段恢复。超时、截断、损坏 JSON、失败重试和阶段留存由现有回归覆盖。未改动模型预算和生成机制。 |
| F2.2 讨论 | 离线通过。会话消息读取沿用顺序游标，页面已有取消、恢复与阅读锚点保护。运行失败和状态切换由讨论回归覆盖。长消息时间轴下的完整交互组合未单独复测。 |
| F2.3 签收与交接 | 离线通过。正式评审门禁、已有签收及历史导出沿用原机制。复测了交接迟到响应及现有导出、版本、交接回归。 |
| F2.4 请求竞争 | 已修复。浏览器用明示的测试响应覆盖轮询恢复、终态、旧响应和增量通知。 |
| F2.5 规划一致性 | 离线通过。任务删除清理依赖与输入引用，编译器阻断循环、缺失引用和无效编排。既有测试覆盖冻结后不可变、候选更新及增量范围。 |
| F2.6 画布 | 真实 Chrome 验证缩放、节点检查器、850 像素窗口无横向溢出和深浅主题。补验真实拖动保存，布局回执版本由 0 增至 1，刷新后的节点坐标与服务端回执一致。另使用分层冻结规划夹具，分别缩放主图和子工作流，往返后两边均恢复各自的视口。大图自动布局后的重叠及多层子图组合仍未逐项浏览器验收。 |
| F2.7 工程规划包 | 离线通过。现有测试核对签收规格、冻结版本、摘要、依赖及执行门禁。历史冻结版本及规划包契约未改动。 |

## 实测

后端基线使用下列清单的前 11 个文件，113 项通过、1 项跳过、6 个子测试通过。修复后执行全部清单，170 项通过、1 项跳过、35 个子测试通过。跳过项需要运行中的 SE-lib。

```powershell
$tests = @(
  'test_host_working_draft.py','test_discussion_stress.py','test_signed_spec_export.py',
  'test_engineering_handoff.py','test_planning_service.py','test_incremental_planning.py',
  'test_staged_planning.py','test_workflow_review.py','test_workflow_compiler.py',
  'test_engineering_plan_package.py','test_adaptive_draft.py','test_role_provider.py',
  'test_role_runner.py','test_initial_outline.py','test_discussion_agent_execution.py',
  'test_planning_changes.py'
) | ForEach-Object { "tests/$_" }
./.venv/Scripts/python.exe -B -m pytest -q -rs --tb=short @tests --basetemp .tmp/f2-after
node --test frontend/tests/*.test.mjs
node frontend/node_modules/typescript/bin/tsc --noEmit -p frontend/tsconfig.json
npm --prefix frontend run build
```

前端基线与修复后均 69 项通过，TypeScript 和 Vite 生产构建通过。生产构建保留既有分块大小及依赖指令警告。

新增 `scripts/check_f2_stability_browser.mjs` 使用 Chrome 的 DevTools 端点和两份独立 SQLite 夹具。规划服务使用 `test_added_requirement_and_outside_scope_are_distinguished` 的数据库副本。讨论服务使用 `test_web_project_repairs_failed_test_then_builds_and_accepts` 的已签收数据库副本。脚本拦截指定浏览器请求消费测试响应，服务端无需在线模型，既有业务数据继续从真实 API 读取。四个浏览器检查均通过。

```powershell
node scripts/check_f2_stability_browser.mjs http://127.0.0.1:9766 http://127.0.0.1:8768 http://127.0.0.1:8767
```

**结论**　F2 本地稳定性验收通过。修改限于讨论交接、规划页面的请求与状态控制，以及上述回归和报告。真实 DeepSeek 与在线 SE-lib 未配置，在线链路及表中未逐项复测的交互仍待验证。
