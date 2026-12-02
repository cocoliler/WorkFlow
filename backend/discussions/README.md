# 讨论工作台后端（API 与持久化）

讨论工作台的 HTTP、SQLite 持久化和 Agent 执行协调层。会话状态由[编排内核](../../discussion_orchestration/README.md)管理，角色契约与模型调用由 [Agent 角色模块](../roles/README.md)负责。

依据：`README.md` 分工表、`FLOWSTUDIO_DESIGN_INPUT.md` §5/§6、`architecture/API_SPECIFICATION.md`。

依赖：Python 3.11+、`fastapi`、`pydantic>=2`；签收门禁调用仓库内 `spec_handoff/`（成员 5）；存储用标准库 `sqlite3`，无额外驱动。

## 目录

```text
backend/discussions/
├── codec.py        # 引擎 dataclass <-> JSON（唯一反射引擎模型的文件）
├── schema.sql      # 表结构与索引，已有数据库由 repository.py 迁移
├── repository.py   # 事务、seq 镜像、CAS、幂等、调用尝试、草稿/评审/交接
├── schemas.py      # HTTP 出入参（对外字段只改这里）
├── errors.py       # ReasonCode -> HTTP 映射与错误信封
├── application.py  # 协调服务：幂等 -> 读状态 -> 调引擎 -> 单事务落库
├── agent_execution.py # 快照组装、自动执行、租约恢复与用量协调
└── routes.py       # /api/v1 路由与 install(app)
```

## 接线

```python
from backend.discussions.routes import install

install(app)                    # 只追加路由与异常处理器，既有 demo 路由原样保留
install(app, with_agents=True, with_export=True)  # 正式工作台的接线方式
```

存储路径由环境变量 `DISCUSSION_DB` 决定，默认 `backend/.data/discussions.sqlite3`。首次连接初始化表结构。启用 Agent 后，启动时扫描同一执行模式下可恢复的运行记录，并通过租约接续执行。默认执行模式为 `simulation`，可用 `DISCUSSION_AGENT_MODE=off` 进入手动联调。

轮次硬上限由 `DISCUSSION_MAX_DIRECTED_ROUNDS` / `DISCUSSION_MAX_REVISION_ROUNDS` 指定（定向补充默认 2 轮，修订轮次可配置）：定向补充超限返回 `ROUND_LIMIT`；评审再次退回且修订轮用尽时转人工澄清。价值分歧（`Issue.kind=value`）不走点名回应，直接进澄清卡交用户裁决。权衡分歧（`Issue.kind=tradeoff`）在成稿或切议题前自动派发一次主持人 `SCORING` 任务，按五个维度加权排名，会话详情里的 `scorecard` 返回各方案得分与被采纳方案。模拟模式下可用 `DISCUSSION_SIMULATE_DIVERGENCE=tradeoff`（或 `value`）复现这两条支路。记录员保留的 `agreements` / `alternatives` / `disagreements` 随草稿版本返回，仅用于展示，不进入导出正文。

## 接口

以下为讨论工作台主要路由。写命令还会核对相关版本号和会话状态。

| 方法 | 路径 | 成功码 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/v1/projects/{project_id}/discussions` | 201 | 创建会话；幂等键必填 |
| GET | `/api/v1/discussions/{id}` | 200 | 阶段、参与者、当前草稿与正文、草稿/评审历史、预算、`state_version` |
| GET | `/api/v1/discussions/{id}/messages?after_seq=&limit=` | 200 | 增量分页；`limit` 默认 20 / 最大 100，游标 `next_cursor` |
| POST | `/api/v1/discussions/{id}/messages` | 200 | 用户补充/回复，带上下文 `input_version` |
| POST | `/api/v1/discussions/{id}/actions` | 200 | `pause`/`resume`/`cancel`/`require_changes`/`submit_*` |
| POST | `/api/v1/discussions/{id}/confirm` | 200 | 签收：先过 `spec_handoff.sign_off` 门禁，通过后写 `spec_handoffs`（含正文与 `content_hash`） |
| GET | `/api/v1/discussions/{id}/export?draft_id=` | 200 | 默认导出已签收正文。指定版本可下载签收正文或通过结构校验的候选规格预览 |
| GET / DELETE | `/api/v1/discussions` / `/api/v1/discussions/{id}` | 200 | 列出会话供最近会话和搜索使用，或从本地历史移除某一会话 |
| GET | `/api/v1/discussions/{id}/drafts/{draft_id}` | 200 | 按需读取历史候选规格与版本信息 |
| GET | `/api/v1/discussions/{id}/working-drafts` 和 `/working-drafts/{draft_id}` | 200 | 工作草稿历史及单版正文 |
| GET | `/api/v1/discussions/{id}/issues/{issue_id}` | 200 | 读取当前或历史问题状态、关闭条件、来源和关联条目 |
| GET | `/api/v1/discussions/{id}/events` / `/activity` / `/draft-metrics` | 200 | SSE 变更通知、执行记录与草稿指标 |
| POST | `/api/v1/discussions/{id}/interactions` | 200 | 提问、定向分析及需求修改等统一交互 |

签收回执的 `handoff.export_url` 和已完成会话详情的 `export_url` 都指向下载入口。下载使用签收时保存的正文，哈希及交接信息保存在签收记录中。

下载不走 `JSONResponse` 直接序列化，而是复用 `spec_handoff.export`：契约字段顺序、2 空格缩进、UTF-8 无 BOM、LF 行尾，写出前再跑一次结构 + 1 MiB 校验（不通过返回 409）。因此下载到的 `design-spec.json` 可**直接**用 FlowStudio「导入规格 JSON」加载；响应头 `X-Content-Hash` 与 FlowStudio `content_hash()` 同算法，可用于比对 `SpecRevision.hash`。

创建会话、发消息、交互、调度和签收等写命令要求 `Idempotency-Key`（UUID），scope 为「HTTP 方法 + 资源路径」：同键同体回放原响应，同键异体返回 409 `IDEMPOTENCY_CONFLICT`，入参校验失败不占用键。

## 数据表

自适应初稿使用 `adaptive_drafts` 保存每个执行成功单元、恢复状态和用量。检查点受会话租约与输入版本保护。真实模式的其他角色用量预留由 `discussion_role_token_budget` 记录，和初稿共用讨论限额。会话读取仅公开进度与用量。详见 [恢复与预算设计](../../docs/reports/adaptive-draft-engine.md)。

当最新调用因输出校验失败时，讨论详情的 `participants[].error_code` 为 `invalid_output`，可选的 `diagnostic` 给出字段或规则。例如 `literal_error at findings/0/severity` 表示第一条评审发现的严重度枚举不合法。对应的调用记录保存在 `role_attempts`。旧记录可能缺少诊断或用量。

初稿章节引用不一致时，`draft_consistency` 的诊断可定位到待修章节和字段。上游模型拒绝请求时，诊断保存 HTTP 状态码，`error_code` 区分余额、无效请求、请求过大和上下文超限。讨论状态返回诊断，执行记录返回分类后的错误码。工作台 API 自身的 HTTP 错误单独处理。

`discussion_sessions`（整包 `session_state` + `state_version`）、`discussion_messages`（`PRIMARY KEY(session_id, seq)`）、`role_attempts`、`draft_revisions`、`review_results`、`spec_handoffs`（含签收正文 `content_json` 与 `content_hash`）、`idempotency_keys`、`discussion_events`、`discussion_runs`、`discussion_milestones` 和 `spec_handoff_versions`。

## 三条不可违背的实现约定

1. **`seq` 由引擎生成，数据库只镜像。** SQL 里不出现 `seq + 1`；投影序号不连续直接抛 `DuplicateProjection`，而不是静默写入。
2. **`session_state` 整包为唯一事实源。** 消息表是它的投影，只为 `after_seq` 分页、引用校验与历史查看服务；重启后从整包恢复，点名状态与轮次计数不丢。草稿与评审在每次写事务内投影到 `draft_revisions` / `review_results`。
3. **编排拒绝不是 HTTP 错误。** `decision.ok is False` 返回 200 + decision 信封（前端据此渲染阻塞原因与可用操作）；只有入参非法、版本冲突、幂等冲突、存储繁忙才走 4xx/5xx。

签收门禁由 `spec_handoff.sign_off` 判定（纯读、不改状态），拒绝时同样返回 200 + `decision.ok=false`，`result.findings` 给出 `code/path/message`，前端可定位到具体条目；**门禁在引擎推进状态之前执行**，所以被拒绝的请求不会留下半签收的会话。

## 错误码

404 `NOT_FOUND`、409 `REVISION_CONFLICT` / `IDEMPOTENCY_CONFLICT`、413 `PAYLOAD_TOO_LARGE`（1 MiB，ASGI 层拦截）、422 `VALIDATION_FAILED`、503 `STORAGE_BUSY`（SQLite 写锁超时）。

信封固定为 `{"error": {code, message, issues[], request_id}}`，`request_id` 缺省时自动生成。

## 测试

```bash
python -m unittest discover -s backend/tests -v
```

测试使用编排内核、SQLite 和 FastAPI TestClient。仓库根目录下的 `tests/test_discussion_agent_execution.py`、`tests/test_discussion_activity.py` 与 `tests/test_discussion_stress.py` 分别覆盖自动执行、活动记录和并发。

| 文件 | 覆盖 |
| --- | --- |
| `test_acceptance.py` | README 成员 3 的三条验收：重启后续读、同一写入重试幂等、跨会话引用拒绝 |
| `test_api.py` | 主要讨论路由、错误信封、幂等键强制、1 MiB 上限、`limit` 20/100 |
| `test_repository.py` | 事务、`seq` 镜像、CAS 冲突、`after_seq` 分页、换连接后重启往返 |
| `test_codec.py` | tuple/set/枚举键还原、未知字段保留、`codec_version` 信封 |
| `test_service.py` | 协调服务：幂等 → 读状态 → 调引擎 → 单事务落库 |
| `test_engine_contract.py` | 引擎行为前提：`last_seq` 从 1 起、枚举小写、创建会话进入待开题状态 |

## 消息读取约定

SSE 事件提示会话已更新，客户端随后重读会话快照并按 `seq` 增量分页，断连时使用轮询。消息可包含 `plain_summary`、澄清问题与回答、`replaces_answer_seq`、验证说明以及整合字段。正文、来源序号和问题状态在三种阅读模式中共用；界面的折叠、中文标签和引用跳转属于[前端展示](../../frontend/README.md)。
