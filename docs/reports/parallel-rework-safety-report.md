# 并行调度与返工安全修复报告（P1-01 / P1-02 / P1-03）

- 日期：2027-01-01
- 对应问题：
  - **P1-01** 并行智能体存在候选产物提交冲突（`CANDIDATE_CONFLICT`）
  - **P1-02** 自动返工范围过大（六个任务全部进入返工）
  - **P1-03** 返工开始时提前撤销成功产物（有效产物记录被删除、节点状态被重置）

## 一、问题核查与根因

### P1-01 候选提交冲突

先核对「多智能体是否共享工作区/全局版本」：

- 并行图节点并不共享工作区：`_execute_node` 在 `parallel_limit(ir) > 1` 时为每个节点分配 `run_workspace/nodes/<attempt_id>` 独立目录（`service.py`），委派子会话再分配 `workspace/agents/<child_job_id>` 独立目录。
- 候选版本是**按产物、按节点**的内存状态（`WorkspaceTools.candidates` 只保存本节点自己的候选）与磁盘修订文件（`<stem>.vN.<ext>`）；不存在跨节点共享版本号或“一个节点提交导致其他节点版本失效”的路径。`execution_evidence` 也按 `(run_id, node_id, deliverable_id)` 隔离。
- 实际可复现的冲突来自节点内的工具协议瑕疵：
  1. `_run_tool` 对**省略 `expected_sha256` 参数**的写调用直接抛 `CANDIDATE_CONFLICT`（即使首次写入、没有任何候选），模型容易被反复拒绝后把节点打成 `CANDIDATE_CONFLICT`；而该字段在首次写入时语义就是 `null`。
  2. 冲突被拒后，模型已生成的正文被直接丢弃，只能整份重新生成，既浪费 token 又可能降级实现。
  3. 同一批工具调用里只要有一个产物发生冲突，本轮所有后续提交 **无论是否已在该批内解决**、无论针对哪个产物，都被 `SUBMISSION_DEFERRED` 拦截，形成不必要的跨文件提交互斥。
  4. 委派 `adopt_agent_output` 的冲突提示没有说明「expected 应是原始父候选 SHA 而非子产物 SHA」，也没有提示已校验的子产物仍保留；模型在并行子任务多时容易混淆两者。

### P1-02 自动返工范围过大

返工范围由多处叠加放大：

1. `_rework_scope` 把 `control_edges`（执行顺序边）与 `artifact_ref`（数据依赖边）一起做全量传递闭包：失败节点一旦是顺序链上游，整条链上早已成功的所有任务都被纳入返工。
2. `rework.failure_nodes` 在只命中测试文件（例如断言在 `tests/test_csv.py`）时返回空列表，调用方回退为「全部产物节点」，六个任务全部进入返工；测试文件导入的被测模块没有被识别。
3. `_assemble_and_verify_strict` 与 `repair.build_tasks` 的 fallback 均把全部 entry 节点作为候选，修复任务也按全部节点铺开。

### P1-03 返工开始时提前撤销成功产物

`_prepare_attempt` 在返工回合开始时对范围内所有节点直接 `DELETE FROM execution_evidence`、把 `SUCCEEDED` 节点改为 `PENDING` 并在共享工作区删除旧文件。随后若本轮模型调用硬失败/取消/未完成替换，上一轮已成功的证据与文件已经消失，运行失败后有效产物列表变空（例如第一轮曾成功生成的模块从产物列表消失）。同时审批/暂停恢复会再次进入同一尝试的 `_prepare_attempt`，重复撤回本轮已经成功替换的节点。

## 二、方案与改动

### P1-01：按产物隔离冲突 + 保留并重放被拒内容

- **省略参数语义修正**（`backend/execution/real_runtime.py`）：`write_candidate` / `write_and_submit` / `adopt_agent_output` / `rebase_candidate` 允许省略 `expected_sha256`，等价于 `null`：首次写入直接成功；已有候选时仍按版本冲突返回 `current_sha256`。
- **草稿保留 + `rebase_candidate` 工具**：冲突时把被拒正文保存为该产物的草稿并返回 `draft_preserved` / `draft_sha256`；新增 `rebase_candidate(deliverable_id, expected_sha256)`，校验当前 SHA 后直接以草稿内容创建新修订，无需模型重新输出整份代码；模型也可选择 `read_content` 后自行合并。任意成功写入/续写会清理旧草稿。
- **按产物解决冲突**：同一批工具调用内用「未解决产物集合」替代全局冲突标记，冲突只阻塞提交并明确列出未解决产物；该产物在本批内以正确 SHA 写成后立即解除，其他产物的写入与提交不再被连坐；重复出现同一 `(产物, 当前 SHA)` 冲突仍终止，防止无进展循环。
- **委派冲突提示**：`CANDIDATE_CONFLICT` 的委派提示明确 `expected_sha256` 是子会话启动时的父候选 SHA（不是子输出 SHA），子产物仍保留，可重试 adopt 或读取后合并。
- **回归**：新增用例覆盖省略首写参数、冲突草稿保留 + rebase 重放、同批冲突解决后提交、两个隔离工作区同名产物并行写入互不干扰；原生交付重试用例（含真实冲突与后续正确提交）继续通过。

### P1-02：证据驱动的最小返工范围

- **失败归因**（`backend/execution/rework.py`）：
  - `failure_nodes` 不再因只命中测试文件而放弃定位，改为返回测试节点；路径匹配允许相对路径出现在绝对路径尾部（Windows 反斜杠统一处理）。
  - 新增 `imported_nodes(root, entries, failing)`：只读取组装目录内失败测试文件的 Python `ast`，解析 `import/from ... import`，映射到产出本地模块的节点（不执行任何模型代码）；用于把「仅测试断言失败」精确定位为「测试节点 + 被测实现节点」。
  - 新增 `fallback_nodes(entries, checks)`：证据确实无法定位时按层选择最小集合（仅 L5→前端节点、L3→测试节点、`L3_TESTS_MISSING`→测试节点或服务入口节点，最后才退到代码产物节点），不再默认返回全部 entry。
- **组装验收归因**（`service.py`）：`_assemble_and_verify_strict` 合并 `failure_nodes` 与 `imported_nodes`，仅在仍为空时使用 `fallback_nodes`；修复任务构建的 `fallback_nodes` 也改用已收敛的 `outcome["node_ids"]`，不再以全部 entry 铺开。
- **返工范围收敛**（`service.py::_rework_scope`）：下游只在两类情况下进入本轮范围：
  1. 通过 `artifact_ref` 数据绑定实际消费失败节点产物的节点（输出变化可能影响下游，且可被跨 Run 产物缓存命中复用）；
  2. 仅经 `control_edges` 相连、但上一轮**尚未成功**（被阻塞/未执行）的下游，需要随重试恢复执行。
  已成功的纯顺序后继（例如顺序链上的图片压缩/前端页面）不再被返工；事件 `rework.started` 增加 `scope` 列表便于审计。

### P1-03：归档式撤回、提交式取代、失败回滚

- **新表 `execution_rework_archive`**（`schema.sql`）：按 `(run_id, node_id)` 保存返工前节点的状态、outcome/error_code、证据快照与共享工作区暂存文件名。
- **`evidence.py`**：`retract_outputs` 改为把共享工作区的派生/候选文件移入 `workspace/.rework-stash/<attempt>/`（逐文件校验，不再直接删除）；新增 `restore_stashed` 在回滚时先清理同名未登记残留再写回旧文件，保证证据摘要与文件内容一致。隔离工作区旧尝试目录本就独立，不需要移动。
- **`_prepare_attempt`**：先归档再删除活动证据、重置节点；本轮若为同一 `attempt` 的恢复执行（行状态仍为 `RUNNING`，如审批/暂停后恢复）则幂等跳过再次撤回，沿用已有检查点继续未完成节点。
- **`_finish_node`**：新证据提交时删除对应归档快照，完成「新产物真正取代旧产物」的提交语义。
- **`_rollback_retracted`**：图执行硬失败、取消或未捕获异常时，对尚未被新证据取代的节点恢复证据行、节点状态/outcome 与暂存文件，并发布 `rework.rolled_back` 事件；已成功替换的节点保留新证据不回滚。成功产物不会因返工启动或本轮失败而从有效列表中消失。

## 三、验证记录

- 新增 `tests/test_parallel_rework_fixes.py` **9 项**：候选首写省略参数、冲突草稿保留与 rebase、同批冲突解决后提交、并行隔离工作区；测试文件归因（`failure_nodes` + `imported_nodes`）、最小 fallback、`_rework_scope` 数据/控制依赖区分、组装验收只归因到解析模块与测试模块（无关模块不返工）；返工硬失败回滚恢复证据与文件、替换提交清除归档。
- 更新 `tests/test_verification_rework_targeting.py`、`backend/tests/test_execution_rework.py`（归档/回滚/暂存恢复/data-binding 范围）；`tests/test_layered_acceptance_loop.py` 断言返工范围仅 `api` 节点（已成功且仅控制边相邻的 frontend 不再返工）。
- 实跑结果（系统临时目录独立 `basetemp`）：
  - `tests/test_parallel_rework_fixes.py` + `tests/test_verification_rework_targeting.py` + `backend/tests/test_execution_rework.py` + `tests/test_layered_acceptance_loop.py`：**58 passed**
  - `tests/test_parallel_rework_fixes.py` + `test_verification_rework_targeting.py` + `test_execution_rework.py` + `tests/test_native_delivery.py`：**52 passed**（含审批恢复不重复撤回、真实冲突重试链路）
  - `tests/test_execution_control.py` + `backend/tests/test_execution_fixes.py`：**70 passed**
  - `tests/test_real_execution_runtime.py`：保持既有基线失败集合（与本改动无关的上下文预算用例），未新增失败；新增的协议/冲突用例在 `test_parallel_rework_fixes.py` 中通过。

## 四、客观性评分（本次三项修复）

| 项目 | 评分 | 依据 | 剩余差距 |
| --- | --- | --- | --- |
| P1-01 并行候选提交冲突 | 8.0/10 | 核查并确认节点/子会话工作区与候选版本隔离；消除省略 `expected_sha256` 的误冲突；冲突内容草稿保留可用 `rebase_candidate` 重放；按产物管理提交阻塞；委派冲突提示明确子产物保留；有正反回归与原生交付链路验证 | 不是跨进程沙箱，模型在同一节点内仍为串行工具调用；草稿只保存在当前节点内存（节点失败即丢失，但失败本身会重跑）；未提供显式 merge 工具，复杂重叠修改仍由模型读后合并 |
| P1-02 自动返工范围收敛 | 8.0/10 | 测试 only 失败不再触发全量回退；静态 import 推断被测实现；fallback 按层最小化；控制下游仅未完成者纳入、数据依赖才强制返工；修复任务回退同样收敛；集成测试证明 CSV 解析/测试失败只返工两个相关节点 | 依赖静态 `import` 语句（相对导入/动态导入/非 Python 模块质量覆盖有限，JS 依赖主要依赖 E2E 声明的节点）；范围仍是准备期静态计算，未在运行后按实际 SHA 变化二次裁剪（未变输入依赖 artifact_cache 命中降低成本）；`control_edges` 承担数据传递的非常规 IR 需显式数据绑定 |
| P1-03 返工前产物保护 | 8.0/10 | 证据归档而非删除；共享工作区文件暂存；新证据提交才取代；硬失败/取消自动回滚证据、状态与文件；同轮恢复幂等不重复撤回；有替换提交与回滚测试及真实审批恢复链路验证 | 归档表只保留每个节点最近一次返工前快照；暂存目录未在成功后立刻清理（惰性保留）；仅恢复证据/节点/文件，不恢复已消耗的模型调用与尝试记录；成功替换后又验收失败的轮次按新证据评估，旧证据不再回退 |
| 三项综合 | **8.0/10** | 三个问题均有明确根因、代码修复、正反用例与跨链路回归，返工与冲突路径的可恢复性显著提高 | 距 8.5+ 尚需：真实 LLM 长跑验证并行多任务冲突恢复、基于运行后输出差异的动态返工裁剪、更强的跨语言依赖分析 |

## 五、限制与下一步

1. 在真实 LLM 全流程项目中验证多节点并行、委派子会话并发的冲突回放与 `rebase_candidate` 采用率，统计冲突恢复成功率。
2. 返工范围改为「准备期数据依赖闭包 + 运行后按产物摘要变化增量失效」，避免输入未变的依赖节点也进入准备范围。
3. 依赖分析补充相对导入/包级 `__init__.py`、前端组件/资产引用图（当前前端主要靠 E2E 与页面节点归因）。
4. 归档与暂存增加按轮次/运行结束的清理策略与命中/回滚指标，避免长期运行目录膨胀。
