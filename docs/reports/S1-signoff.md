# 规格签收与整改验收记录

2026-12-13。分支 `fix/f5-final-acceptance`，基线 `a06e7ee740b99e1c4f86633e28d5db170fc00cf7`，开发前无未提交改动。仅修改讨论编排、变更和补丁上下文、规格交付校验、讨论界面及相关测试。无数据库迁移。未修改规划或执行实现。

本地原数据库只读检查了 5 个会话，分别处于评审、澄清、完成、讨论、暂停。不存在与持续拒签完全相同的待确认样本。已有评审中样本为输入 2、状态版本 35、候选 V3，尚无本版评审。未在原数据库重跑或尝试签收。下列均为临时 SQLite 和模拟模型结果，浏览器通过本地生产构建访问。

## S1　停止与诊断

| 验证 | 记录 |
|---|---|
| 基线 | 默认签收回执重放和持续拒签对照测试各通过 1 项。持续拒签保留 V3，无澄清问题。 |
| 路由 | 仅有效 NEEDS_INPUT 发起澄清。按当前评审的阻断项派发，自动上限为未配置 2、显式 0 禁用。限制、停滞及补丁等待原因随评审序列化。旧评审没有原因时仅提示仍有阻断。 |
| 浏览器 B | 固定评审器保留所有发现为 open。会话 e6a1e068，输入 1，V3 REVISE，两轮后 revision_limit，17 条角色尝试。AC-FR-01 指向 FR-01，关闭条件为用有效输入执行预约并核对预期结果。刷新仍显示 1 项阻断，展开可见产品经理与证据。直接 confirm 回归验证业务拒绝、快照不变、签收数为 0。 |
| 恢复 | 评审失败仅重试冻结稿。原有人工退回入口保留。停止后不合成用户决定，未新增调度器。 |

## S2　定向整改

| 验证 | 记录 |
|---|---|
| 来源与意见 | 浏览器在同一 V3 上分别提交“保留本地导出”和空意见。刷新后保留两份计划。核对 change_requests，两条新增提案均为 review_remediation 且 source_ref 匹配同一 V3 评审。展开影响报告可见 AC-FR-01、关闭条件及意见。 |
| 上下文 | 通过目标筛选评审发现和回应证据，执行任务消息参与复用指纹。针对性测试确认改变意见会改变指纹。相同目标及条件的 I-07 和 I-08 仍分别派发。 |
| 案例 A | test_offline_remediation_requires_changed_text_and_independent_review 先以补丁写入在线校验依赖，固定评审器拒签。绑定 I-07 创建整改提案、分析并确认影响计划。手工构造正文补丁，改为断网本机预约及查询、冲突不重复写入、保留本地导出。预览不推进，应用后先进入 reviewing，新评审验证 I-07 后才可签。重启核对正文和签收哈希。 |
| 限制 | A 使用 API 和手工补丁，未验证模型自行生成离线修改或完整浏览器补丁链。固定评审器按夹具检查正文，不能代表通用语义验证能力。 |

## S3　签收门禁

| 验证 | 记录 |
|---|---|
| 共享检查 | 引擎和交付层共用 signing_problems。GET 复用正文报告，按活动稿返回 signoff_readiness。补丁缺哈希、正文变化、跨会话评审、待执行任务和有无模块报告的阻断 REVISE 均拒签。建议项可保留。 |
| 浏览器成功组 | 14418f11，输入 1，V2 PASS，13 条角色尝试。工程预检显示 2 项受阻，二次确认仅签收，刷新显示 V2 已签收。数据库 completed，稿件和评审引用相符，签收正文重算摘要前缀 16e72a7093df。 |
| 浏览器 C | a84818d8，初始要求同时离线和联网。主持人询问首版运行方式，选择自由填写“首版仅本机，移除云同步。运行环境改为必须离线。”输入升至 2，V2 PASS，13 条角色尝试。检查技术与开发约束后从侧栏预检，两个入口均显示 2 项工程阻断。仅签收后刷新成功，存储引用和摘要核对通过，前缀 5f189809113b。独立评审 NEEDS_INPUT 与旧答案替换另由接口测试覆盖。 |
| 故障 | 对 assemble 和事务内 _sync_derived 注入异常，重读仍可签且无签收记录。同请求同键重放一致，另一旧版本请求返回 409。未实际同时点击双标签页或在浏览器断网丢包。 |
| 兼容 | 旧客户端继续使用 delivery_status。前端缺资格字段时只接受已有同稿评审且 ready 的候选。工作草稿沿用原拒绝提示。历史视图锁定签收。 |

## S4　回归与边界

| 命令或范围 | 结果 |
|---|---|
| `.venv/Scripts/python -m unittest discover -s backend/tests -p "test_acceptance.py" -v` | 19 通过 |
| `RUN_CHANGE_BENCHMARK=1` 下执行下方 pytest | 336 通过，7 个子测试通过，跳过 1 项线上模型对照 |
| `python -m pytest -q tests/test_project_design.py` | 21 通过，包括设计冻结、导出、规划读取与重启 |
| `python -m pytest -q tests/test_spec_patch.py tests/test_engine_guards.py spec_handoff/tests/test_signoff.py` | 补充用例后 56 通过，同一线上对照跳过。包含前述 A、双问题、绑定失败测试 |
| 针对性回归 | 失败评审恢复、更新意见导致指纹改变、澄清后旧确认 409 等分别复跑通过。测试组重叠，未累加。 |
| `node --test frontend/tests/*.test.mjs` 与 `npm --prefix frontend run build` | Node 24.21.0，89 通过，构建成功。Vite 提示大分块及依赖的 use client 指令被忽略。 |
| `git diff --check` | 通过 |

```powershell
$env:RUN_CHANGE_BENCHMARK="1"
.venv/Scripts/python -m pytest -q tests/test_engine_guards.py tests/test_discussion_agent_execution.py tests/test_discussion_v3.py tests/test_discussion_v3_convergence.py tests/test_spec_patch.py tests/test_change_execution.py tests/test_signed_spec_export.py spec_handoff/tests tests/test_design_stages.py tests/test_adaptive_draft.py tests/test_working_draft_policy.py backend/tests/test_acceptance.py
```

分段成稿、旧 ID、失败单元恢复和规划读取分别有测试覆盖，尚未把案例 D 所有条件串成同一次长流程。未运行付费真实模型，未测线上成本、真实项目恢复或长时间停滞观察。浏览器记录的角色尝试数不是付费调用数。资格检查自身无模型入口。

发布时先更新兼容后端，再更新前端。展示异常可先回退前端，保留严格门禁。整改异常可回退变更上下文组后再分析，保留原提案、历史评审和签收记录。无需回滚数据库，禁止通过删除数据或放宽签收来恢复。
