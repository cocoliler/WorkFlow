# A2 开发就绪与工程交接

## 基线审计

Design Room 远端默认分支在 `b4d2b33`。A2 基于工作区中的 A1 实现，使用已存在的交付目标、来源引用和候选规格投影。SE-lib 实际接收端核对到默认分支 `1ff5a3b4c5f37b8a52e8409a8b85b1fcc22fb551`。

| 现有字段 | 现有职责 | A2 用法 |
| --- | --- | --- |
| `GapReport.readiness` | 讨论、评审、规划预览、签收提示 | 保持原语义。工程阻断由后端独立投影判断 |
| `GapReport.progress` | 检查和整改进展 | 交付深度显示工程阻断和可延期建议 |
| `delivery_status` | FlowStudio 正文导入预检及评审显示 | 用于判断可试验性规划，与正式交接状态单独显示 |
| `review_verdict` | 指定冻结稿的独立评审 | 工程交接接受无阻断发现的 PASS 或 REVISE，补丁稿仍经过原有同哈希评审和签收 |
| `signed` | 用户已签收指定正文版本 | 原签收事务、历史正文和 v1.0 导出继续可用 |
| `handoff_ready` / 提交回执 | 后端判断正式交接资格及实际接收结果 | 先核对版本、评审、签收和工程阻断，再由显式提交取得 SE-lib 回执 |

Stage 05 的缺口指纹、停滞保护、报告历史和变更入口继续作为整改基础，Stage 06 的工作台和版本选择继续作为入口。

## 参考项目与实现选择

- GitHub Spec Kit 把需求质量检查、跨成果一致性和实施计划放在不同工件上。A2 复用缺口报告检查规格质量，具体实施步骤留给下游。[检查清单](https://github.com/github/spec-kit/blob/main/templates/commands/checklist.md) · [跨成果分析](https://github.com/github/spec-kit/blob/main/templates/commands/analyze.md) · [实施计划](https://github.com/github/spec-kit/blob/main/templates/plan-template.md)
- OpenSpec 的可选探索和基于成果的提案适合保留当前自由讨论，发现问题时由用户选择进入现有变更链路。[OpenSpec 工作流](https://github.com/Fission-AI/OpenSpec/blob/main/docs/workflows.md)
- arc42 的约束、模块关系、重要决策及可验证质量场景适合作为按项目适用的检查。A2 只提取现有记录，简单项目可以使用单个模块。[约束](https://docs.arc42.org/section-2/) · [模块视图](https://docs.arc42.org/section-5/) · [决策](https://docs.arc42.org/section-9/) · [质量](https://docs.arc42.org/section-10/)
- GitHub Actions 通过版本化产物交接执行结果，并保留失败重试能力。A2 固定已签收正文和附加上下文，下游请求失败时继续使用原快照和幂等键。[产物共享](https://docs.github.com/en/actions/how-tos/writing-workflows/choosing-what-your-workflow-does/storing-and-sharing-data-from-a-workflow) · [重试](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs)

## 确定性规则

规则组 `engineering-readiness/v1` 运行于候选规格的 `handoff_ready` 深度。每条规则使用 `GapRule` 的适用条件、严重度、处理建议和关闭条件。结果按报告、版本、对象和依据持久化，复用 Stage 05 的指纹和稳定缺口 ID。确定性刷新调用模型次数为零。

| ID | 适用条件和关闭依据 | 级别 |
| --- | --- | --- |
| `engineering.scope` | 正式工程交接。需有目标及首版必需需求 | 阻断 |
| `engineering.platform` / `engineering.artifact` | 正式工程交接。记录目标平台和可验收制品。支持明确标注的扩展值 | 阻断 |
| `engineering.compatibility` | 已声明的常见制品和平台或平台独占约束。消除明确不匹配 | 阻断 |
| `engineering.network_conflict` | 正文已声明离线或持续联网。消除相互矛盾的约束 | 阻断 |
| `engineering.acceptance` | 必需需求逐项检查。记录触发操作后的可观察结果 | 阻断 |
| `engineering.runtime` | 已识别平台。补充实际适用的运行环境 | 重要 |
| `engineering.module_responsibility` / `engineering.integration` | 有关联模块或多个模块。检查职责、流程交接或现有依赖 | 重要 |
| `engineering.dependency` / `engineering.assumption` | 草稿已记录外部依赖、交付相关假设。记录验证条件 | 重要 |
| `engineering.decision_trace` | 有交付要求或评分。保留有效引用 | 重要 |

一般建议保留在报告和包中，可延期。确实妨碍交付的重大假设可走现有正式问题和评审。数据库选择、详细类和文件、构建命令是下游实施内容。技术栈未定不会阻止头脑风暴。

候选的交付和可观察验收缺口可以在现有建议界面回答，再生成影响提案。用户仍需确认影响、预览并应用补丁。模型调用仍由现有增量执行决定，明确的验收文本或交付值可按规则应用。已签收基线的修订仍会生成新候选并独立评审。

## API 与包契约

以 `/api/v1/discussions/{session_id}/drafts/{draft_id}/engineering-handoff` 为基路径。

| 方法 | 用途 |
| --- | --- |
| `GET` | 返回当前性、可试验性规划、评审、签收、检查绑定、阻断、建议、工程包和接收回执 |
| `POST` action `prepare` | 用 `expected_state_version` 和 `report_id` 生成不可变工程包 |
| `POST` action `submit` | 显式选择下游 `project_id` 和 `expected_revision`，准备并提交已签收正文 |
| `GET /bundle` | 按指定版本下载已冻结工程包 |

工程检查由现有 `POST /discussions/{session_id}/spec-gaps` 产生，参数为 `kind: candidate`、`depth: handoff_ready` 和当前 `expected_state_version`。工程包固定选定版本的报告、审核、正文和工作草稿关联。已归档历史包重复导出保持字节一致。历史签收版本没有对应工程报告时，仍可用旧 JSON 导出。

工程包在现有 `export_handoff_bundle` 中使用外层版本 1.1。三个逻辑工件分别为 `spec_content`、`engineering_context` 和 `manifest`。正文继续通过现有 v1.0 严格 Schema 验证。工程上下文使用 JSON Pointer 引用已有正文，其中模块、假设、建议、选型依据和来源从指定版本提取。清单记录 `bundle_id`、项目、讨论、草稿、评审、输入版本、签收时间、工程检查及正文和上下文哈希，并保留需求来源映射。正文哈希使用双方相同的规范化 SHA-256。报告哈希关联的是含内部来源信息的被检查候选，清单中分别保存两个哈希。

## SE-lib 接口与故障恢复

服务端配置 `SE_LIB_BASE_URL`。如需工作台跳转，可同时配置 `SE_LIB_PLANNING_URL`。SE-lib 的项目前置资源由其应用创建，Design Room 与 SE-lib 的项目 UUID 可以不同。提交调用 `POST /api/v1/projects/{project_id}/spec-revisions`，发送 `{expected_revision, content}`，首次版本填 0。回执的规格 ID、版本号和哈希核验通过后，才标记 `SUCCEEDED` 并公布 `spec_revision_id`，供 `POST /api/v1/planning-runs` 使用。[SE-lib 规格接口](https://github.com/cocoliler/SE-lib/blob/1ff5a3b4c5f37b8a52e8409a8b85b1fcc22fb551/backend/app/api/specs.py) · [规划接口](https://github.com/cocoliler/SE-lib/blob/1ff5a3b4c5f37b8a52e8409a8b85b1fcc22fb551/backend/app/api/planning.py)

- 提交身份和幂等键从工程包、配置的下游服务、下游项目和期望版本稳定派生。同一请求的有限重试复用键和正文。已有成功回执会被直接复用。
- 超时或临时下游故障保留待确认回执。使用原参数重试，以恢复可能已提交但未收到响应的记录。回执缺失或不匹配也使用原参数核对。
- 明确收到版本冲突时保留该回执。用户核对 SE-lib 当前版本并显式填写新的期望版本后，可产生新的有条件提交。无自动覆盖行为。
- 下游离线或校验拒绝保留本地签收和工程包，回执包含状态和错误码。SE-lib 当前接口接收规格正文。工程附件作为独立包交付，规划器若要消费附件需通过包版本、正文哈希和 `spec_revision_id` 建立关联。

## A3 关联与验证入口

`engineering_bundle_frozen`、`engineering_submission_created` 和 `engineering_submission_finished` 写入既有 `discussion_events`。记录包含讨论、草稿、报告、工程包、提交和下游规格引用，以及动作时间、处理状态和错误码。普通签收沿用已有事件。一并使用 `discussion_events.id` 和既有业务 ID 就能对接后续公共观测契约。

本地真实联调使用 SE-lib 最新默认分支、真实 FastAPI 端点、独立 SQLite 和合成 EXE 规格。通过 `A2_TEST_SE_LIB_URL` 启用测试，并使用 `A2_TEST_ARTIFACT_DIR` 保存工程包、原正文和真实回执。默认测试替身独立覆验超时、版本冲突、校验拒绝、哈希不符及幂等。交接完成后可进入规划入口；完整规划运行和部署环境验证留待后续。

- 后端回归分两组执行，399 项常规测试和 4 项压力测试通过，6 项按原条件跳过。真实 SE-lib 联调包含在通过项内。
- 前端 24 项测试、TypeScript 类型检查和生产构建通过。浏览器实测了签收后仍有工程阻断、以及工程就绪后的包下载入口和提交表单。
- 真实 API 返回 HTTP 201 和规格版本 1。通过独立读取接口校验了完整正文和哈希，同一交接再次提交后下游仍只有一个版本。规格由合成需求和模拟角色生成，SE-lib 接收与回读使用真实服务。

## A2 文件清单

| 范围 | 实际新增或修改 |
| --- | --- |
| 工程规则和整改 | `backend/discussions/spec_gaps.py`、`gap_service.py`、`impact_service.py`、`execution_service.py`、`patch_service.py` |
| 工程权威投影和交接 | 新增 `backend/discussions/engineering_handoff.py`，扩展 `routes.py`、`repository.py`、`schema.sql` |
| 导出与契约 | `spec_handoff/signoff.py`、新增 `tech/artifacts/schema/engineering-handoff.schema.json`、`.env.example` |
| 前端 | 新增 `frontend/src/EngineeringHandoff.tsx`，扩展 `DiscussionSpec.tsx`、`SpecGapCard.tsx`、`SpecOverview.tsx`、`Workbench.tsx`、`discussions.ts` |
| 回归 | 新增 `tests/test_engineering_handoff.py`，更新 `backend/tests/test_acceptance.py` 的公开路由契约 |
