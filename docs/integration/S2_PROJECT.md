# S2 全局 Project、后端入口与数据契约

日期：2026-12-04（Asia/Shanghai）。基线为 S1 提交 `77e6485`。运行入口沿用 `uvicorn backend.main:app`，测试可用 `backend.main.create_app(db_path)` 注入独立数据库。浏览器仍以 S1 AppShell 为入口。

## 数据模型与所有权

```mermaid
erDiagram
    PROJECT ||--o{ DISCUSSION_SESSION : owns
    PROJECT ||--o{ SPEC_REVISION : owns
    DISCUSSION_SESSION ||--o{ SPEC_REVISION : signs
    SPEC_REVISION ||--o{ PLAN_REVISION_REF : anchors
    PLAN_REVISION_REF ||--o{ RUN_REF : freezes
    RUN_REF ||--o{ ARTIFACT_REF : produces
    PROJECT ||--o{ PLATFORM_EVENT : records
```

| 业务所有者 | 表和写入边界 |
|---|---|
| Projects | `projects`。服务端生成 UUID，名称经外层空白规范化。创建键唯一，相同键和名称返回原记录，换名称冲突 |
| Discussion | 所有原讨论表，包含 `discussion_sessions`、`spec_handoffs`、`spec_handoff_versions` 和 Agent 租约。会话持有既有 project_id。创建时同事务校验 Project，保留历史表结构和快照 codec |
| Specs | `project_spec_revisions`。同项目版本单调递增，`(session_id,draft_id)` 唯一，保留 review_id、签收时间、原 JSON 和原 SHA-256。签收使用既有 Design Spec 及独立评审规则 |
| Planning / Execution / Delivery | 分别拥有 `plan_revision_refs`、`run_refs`、`artifact_refs`。三个内部注册端口接受类型化输入，通过项目与上游 ID 的复合外键拒绝跨项目关联。相同 ID 同内容可重传。业务正文、调度状态、文件发布仍由未来模块实现 |
| Platform | `platform_events`、`platform_migrations`、`project_migration_issues`。演示入口仍拥有旧 `sessions` 表 |

App 工厂注册 Projects、Discussion、Demo 路由，统一启动时序为讨论 schema 升级 → Project 迁移 → 中断清理 → 讨论租约恢复。SQLite 连接保留 WAL、foreign_keys、busy timeout 和 `BEGIN IMMEDIATE`。签收、项目规格登记、事件追加、原回执和原幂等记录使用同一连接和事务。模块通过注入的端口写入其拥有的表。规划、执行、交付通过 `app.state.services` 获得同进程注册和项目范围读端口。产品入口注入 `LocalEngineering`，复用原交接检查及回执；相同签收稿重复交接读取已有规格版本。旧 HTTP 适配代码保留给独立契约联调入口。

## HTTP、配置和事件

- 入口 `POST /api/v1/projects` 创建项目，需 UUID 格式的 `Idempotency-Key`。 `GET /api/v1/projects/{id}` 可读项目。讨论创建继续使用 `/api/v1/projects/{id}/discussions`，未注册 ID 返回 404。AppShell 从服务端获取项目，浏览器缓存用于恢复选择。
- `GET /api/v1/projects/{id}/spec-revisions` 按版本读签收，支持 `after` 和 `limit`；末尾附规格 ID 可读单个版本。候选稿仍通过原讨论接口查看。
- `GET /api/v1/projects/{id}/events` 支持 `after`、`limit`、`next_cursor` 和 `has_more`，游标为共享账本 SQLite 序号，同项目可有间隔。对应 `event-schema` 路由返回生成的 JSON Schema。事件信封固定包含 `event_id`、`project_id`、`source`、`event_type`、UTC `timestamp`、`correlation_id`、`payload`、`schema_version`。S2 事件覆盖项目/会话创建、规格签收及三类资源登记。原讨论 SSE 和审计账本仍用于讨论状态追踪。
- `Settings` 统一读取 `DISCUSSION_DB` 和模型环境设置，实际模型凭据只进入 Provider。应用错误沿用 `error.code/message/issues/request_id`，编排拒绝保留原 decision 信封。请求返回 `X-Request-Id`，应用日志记录请求 ID、项目 ID、方法、状态和异常类型。新增事件使用 ID、版本等元数据。生产运行可加 `--no-access-log`，避免 Uvicorn 额外记录 URL 和查询参数。

## 迁移记录与回滚

1. 停止旧应用，确认环境变量 `DISCUSSION_DB` 指向实际库。先执行 `python -m backend.platform.backup <旧库> <仓库外新备份文件>`。工具使用 SQLite backup API（含已提交 WAL），拒绝覆盖并执行 `quick_check`。使用同一命令复制到独立演练库。
2. 用 S2 和演练库启动。迁移版本 1 在一个事务中建表、按旧 `project_id` 和最早会话时间注册项目，并按签收时间、会话 ID、草稿 ID 回填版本。缺正文、摘要不匹配、不可关联来源记入 `project_migration_issues`，源记录保留。迁移记录保存成功与跳过数量。
3. 核对项目数、签收摘要、原会话读取及 `PRAGMA quick_check`。在演练库重启，确保 migration row、版本 ID 和事件保持一致，再切换正式库。S2 迁移已在测试副本执行，未向现有用户数据库运行。
4. 回滚前归档 S2 库及其新增数据，停止进程，把升级前备份复制到另一个新文件，并将旧版本的 `DISCUSSION_DB` 指向该文件。恢复点是原快照，其后新增写入需要另行迁移。合同测试实测备份文件可还原，旧会话和签收哈希保持一致。

## 风险及后续

- 应用当前沿用单机本地部署与可信终端边界，项目范围校验不等于多用户鉴权。本阶段以单实例运行，避免独立程序绕过注册端口写同一文件。
- 旧会话未重建表，Project 关联由同事务应用端口校验，新建引用表使用 SQLite 外键。旧库可能存在缺失或不规范来源，迁移问题需要人工审核。演示数据与讨论 Project 无关。
- 统一账本目前只记录已接入的业务事实，完整运行事件、回放、交付文件和真实 Provider 端到端仍待后续。签收时的摘要与导出校验在事务内执行，长历史库上线前应演练耗时。
- .env、用户项目目录、数据文件及临时测试结果应保存在仓库外或已忽略目录。提交中只包含代码、测试和文档。

## 验收证据

| 检查 | 结果 |
|---|---|
| `python -m pytest -q -rs tests backend/tests spec_handoff/tests --basetemp .tmp/s2-full-final` | 411 通过、8 跳过，退出码 0。跳过项为可选 benchmark、在线比较或需独立 SE-lib 测试实例 |
| 重点回归：Project、签收导出、变更执行、讨论 API | 38 通过、4 个 opt-in benchmark 跳过 |
| 前端构建和测试 | TypeScript 与 Vite 通过，24 项前端测试通过 |
| Chromium 工作台 | 服务端生成项目，第一条讨论完成独立评审并签收，第二条讨论沿用相同项目，阶段切换回归通过 |
| Chromium 规格修订 | v1 → v2、补丁应用、独立复审和历史规格读取通过 |
| 合成旧库迁移 | 同一旧项目 2 条会话可读，导入 1 个有效签收版本，记录 1 条缺正文旧回执。重启后摘要、版本 ID 和事件一致。备份恢复保留旧会话及签收摘要 |
