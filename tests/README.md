# 集成测试与本地演示

从仓库根目录运行测试。Python 和 Node.js 环境及依赖安装见[本地启动说明](../README.md#运行本地原型)。

## 回归入口

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests -v
.\.venv\Scripts\python.exe -m unittest discover -s spec_handoff/tests -t . -v
node --test frontend/tests/*.test.mjs
```

| 测试 | 覆盖 |
| --- | --- |
| [讨论执行](test_discussion_agent_execution.py)、[引擎门禁](test_engine_guards.py) | 自动执行、问题收敛、待人工处理、重试和版本保护 |
| [工作草稿](test_host_working_draft.py)、[用户交互](test_user_interactions.py) | 先生成工作草稿、澄清、定向分析和需求修改 |
| [初稿恢复](test_adaptive_draft.py)、[模型适配](test_role_provider.py)、[角色运行器](test_role_runner.py) | 模拟长稿分段、流程引用检查、异议级别校验、HTTP 错误分类与整合任务缩减重试 |
| [表达规范](test_role_reading_guidance.py)、[角色模拟](test_role_simulation.py) | 角色指令、输出 Schema、模拟执行与关键证据保留 |
| [签收导出](test_signed_spec_export.py) | 签收版本、JSON 下载、旧版回执和哈希 |
| [全生命周期优化](test_workflow_optimization_integration.py)、[组件回归](../backend/tests/test_workflow_optimization.py) | 规格门禁、任务契约、跨修订复用、节点检查点续跑、流式文档、canonical vectors、多文件工件、Node/浏览器门禁、Release 与质量视图 |
| [完整贪吃蛇基准](test_workflow_optimization_benchmark.py)、[基准脚本](../scripts/benchmark_workflow_optimization.py) | 真实本地 Node/Chromium 的 T1–T4 复用、T5 文档重跑、验证缓存、冷复验、Release 来源完整性与关闭复用对照 |
| [模板核心](../backend/tests/test_execution_templates.py) | Template Pack Schema、可信加载、摘要冻结、路径/链接防护、受限渲染、任务契约与节点/验证缓存失效 |
| [模板与 Profile UI](../frontend/tests/templatePackages.test.mjs) | binding 变量默认值、release 变量隔离、路径/JSON 校验和仅发送允许字段 |
| [讨论 API](../backend/discussions/README.md#测试)、[规格交付](../spec_handoff/README.md#10-测试)、[前端](../frontend/README.md#本地开发) | 持久化、交付校验、阅读模式、输入框和需求差异 |

自适应初稿包含 pytest 用例。需要同时运行 unittest 与 pytest 用例时，可在本地开发环境中执行。

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest -q tests backend/tests spec_handoff/tests
```

完整贪吃蛇基准是需本机 Chromium 的显式选项，不会在普通测试中自动占用多次浏览器会话：

```powershell
.\.venv\Scripts\python.exe scripts\benchmark_workflow_optimization.py --repeat 1
```

## 会议室演示

启动本地工作台，在讨论标题栏的「更多操作」选择「会议室演示」。点击「启动会议室演示」，按底部操作依次查看并行发言、质疑、候选稿评审、定向修订和签收。可切换 v1 与 v2 查看差异，签收后点击「导出规格 JSON」，再按[交接说明](../spec_handoff/README.md#6-导出)检查下载正文。

演示使用固定剧本。要验证正式工作台的自动编排，从工作台新建讨论并使用默认的本地模拟 Agent。真实模型联调通过独立的服务端环境配置开启。
