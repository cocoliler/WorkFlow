# 第一部分交接与评审回归记录

2026-12-12 · Windows NT 10.0.26200 · Python 3.14.6 · Node 24.21.0

基线为 5e153ee，验收代码为 e4e4163。使用隔离 SQLite 数据库、模拟模型和本地故障注入。没有运行付费 DeepSeek 验收，真实用量和账单待核对。暂不建议冻结第一部分。

## 最终验证

- 后端三个测试目录一起运行，987 项通过、9 项跳过、0 项失败，另有 211 个子测试通过。耗时 667.47 秒，19 条警告。跳过项包括 4 项可选模拟基准、2 项依赖运行中 SE-lib 的集成测试以及 3 项需显式开启的在线验证。
- 前端 79 项测试通过，TypeScript 类型检查和生产构建通过。Vite 提示部分构建分块超过 500 kB。
- 首轮暴露的旧快照恢复、编号需求标点、导出测试重复持锁问题均已在最终验证中覆盖。

## 结果

| 范围 | 复现与结果 | 改动及验证位置 |
|---|---|---|
| 交接保护 | 签收后立即删除由 200 变为 409，原会话可继续交接。新版已完成、旧版交接包损坏时仍拒绝。全部可用后连续删除两次均为 200，重启后规划内容、来源和哈希保持一致。并发测试分别让删除与签收、提交竞争。 | a103341、3321e1c、c170371。讨论仓储、应用服务、规划校验、项目版本查询和历史列表。见 tests/test_planning_handoff.py。 |
| 模块导出 | 旧版按“模块明细 → 独立评审 → 模块摘要”生成两个同名标题。现在仅保留前一个明细章节，无模块时为零章。同名不同 ID、依赖和重复 ZIP 正文通过。 | 4d80244。backend/discussions/project_design.py 和 tests/test_project_design.py。 |
| 约束语境 | 初测 7 个新增测试有 6 个失败。客户确认后、备选、不打算、不排除、双重否定均不提升为正向 APK。明确撤销仅影响对应交付物，保留平台和无关来源。Web 交接用例额外明确了“交付形式：可部署的 Web 应用”，满足原工程门禁。 | 1429bb6、4ac3e01、dd71514。初稿提取、生成及语义引用校验。见 test_delivery_targets、test_semantic_coordination、test_planning_handoff。 |
| 模块复用 | 四模块知识库初稿 5 次，改名预览 0 次，应用由 5 次降到 1 次。评审边界注入孤立模块修改为 2 次，缺来源、断依赖或切换模型各 5 次。三级依赖传播后与全量评审的覆盖及阻断集合一致。 | be06659、464ed1e、d4a4838。评审任务、检查点、角色契约及调度。见 test_project_design、test_design_stages。 |

上述调用次数只统计模拟提供方的独立评审请求，不能据此换算费用。缺少历史证据的旧检查点会继续执行原全量评审。全局结论仍须经过签收门禁。

## Windows 验收

- 四模块知识库用例要求提交问题后看到答案和原文出处。改名为“知识助手”的用例独立验证模块复用。
- 同库第二实例拒绝启动。正常退出与强制结束后均验证遗留任务恢复。e4e4163 修正导出测试的双启动方式，由工作台持有锁，嵌入式路由共享其服务。
- 同一批 50 个检查请求取消其中一个，其余共享同一报告，模拟提供方调用 1 次，记账 11 个测试 Token。超时和离线故障分别验证失败后重试。
- 默认数据库只读审计返回空列表，未修改存量数据。该结论只适用于检查时的本地库。

## 复现

在 FlowStudio 根目录运行，使用模拟模式并关闭在线执行开关。前端需要 Node 22.12 或更高版本。

```powershell
$env:DISCUSSION_AGENT_MODE = "simulation"
$env:FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK = "0"
.venv/Scripts/python.exe -m pytest -q --tb=short -rs tests backend/tests spec_handoff/tests
.venv/Scripts/python.exe -m scripts.audit_pending_signoffs backend/.data/discussions.sqlite3
Set-Location frontend
node --test tests/*.test.mjs
node node_modules/typescript/bin/tsc --noEmit
node node_modules/vite/bin/vite.js build --configLoader native
```

## 回退与待验收

按上表从新到旧选择相关提交回退，保留失败用例。删除校验出现异常时优先禁止含签收记录的删除。导出只需恢复渲染函数，历史归档保持原样。语义误撤销时停用自动撤销，保留原文。复用异常时跳过 seed_reviews 并使用全量评审，保持原预算。以上改动无需数据库迁移。

真实模型验收需有明确的费用上限、模型与本地凭据。使用独立数据库及合成输入，逐例记录项目、版本、耗时、请求次数、重试、输入输出 Token 并核对提供方账单。失败后切回模拟模式，不在报告中写入密钥。
