# WorkFlow 一键纯交付实施记录

> 需求依据：`docs/pure-workflow-one-click-delivery.md`
> 实施日期：2026-12-30

## 1. 实施结论

本阶段保留现有 `target_path + Template Pack + Verification Profile + Release` 主链，没有新增与 `target_path` 重叠的全局 `materialization` 计划。模型继续直接写冻结文件候选，宿主负责零模型目录物化、验证事实和正式发布。

已补齐的一键链路：

```text
冻结 target_path
  → 模板引用 Delivery Policy
  → 模型直接生成文件候选
  → 宿主确定性组装
  → Node / 浏览器 / 冷复验
  → 自动创建不可变 Release
  → 宿主生成 acceptance-report.json
  → 在线下载 / 只读本地预览
```

## 2. 已落地能力

### 2.1 静态 Web Delivery Policy

新增宿主拥有的 `static-web/v1`：

- 冻结入口文件、可运行根目录和只读预览方式；
- 要求浏览器基线与 Node 测试 Profile；
- 仅在所有最终验证通过后自动 Release；
- 模型和模板不能提交任意 shell 命令。

新模板版本 `static-web/single-page@2.1.0` 引用该策略，并组合：

- `verification/browser-baseline@1.1.0`；
- `verification/node-test@1.0.0`。

已有 `static-web/single-page@2.0.0` 和 Profile 旧版本保持不变。

### 2.2 自动正式交付

- 最终组装、主验证和冷复验通过后自动创建单 Run Release；
- 使用 Run ID 作为幂等键，重试不会重复发布；
- Release 在 Run 写入终态前完成，避免终态瞬间误报发布失败；
- Release 冻结 run、plan、入口、可运行根、文件摘要和验证结果；
- Release 生成失败不回滚已经完成的执行事实，可继续手动重试。

业务验收仍与执行发布分离，不把旧 `ACCEPTED` 语义混入 `DELIVERED`。

### 2.3 宿主交付文件

采用静态 Web Delivery Policy 时，Release 自动生成 `acceptance-report.json`：

- `status` 固定由宿主写入 `verified`；
- 测试、浏览器、文件和入口均来自同一 Release Manifest；
- 不写最终 ZIP 自身的 SHA，避免循环哈希；
- 最终 ZIP SHA 保存在包外 Release 记录和 API 中。

### 2.4 结构化浏览器证据

浏览器门禁新增：

- 全局重复 DOM ID 检查；
- 浏览器版本；
- 步骤、动作、选择器、期望值与实际值；
- 控制台错误、外部请求和响应式诊断；
- 失败影响路径。

重复 DOM ID 会返回 `duplicate-id`、重复 ID 与次数，并把入口文件映射回对应生产节点。

### 2.5 精准返工

- 有 `affected_paths` 时，只选择路径所属节点及其下游；
- 证据不完整时，安全回退到入口依赖链上的全部代码节点；
- 文档节点仍不在节点缓存中，代码返工后会重新读取最新验证事实。

### 2.6 本地预览

新增 Run 级预览接口：

- `GET /execution-runs/{run_id}/preview`
- `POST /execution-runs/{run_id}/preview`
- `DELETE /execution-runs/{run_id}/preview`

预览服务：

- 只从通过验证的不可变组装目录或 Release 目录启动；
- 绑定 `127.0.0.1`，使用系统分配的空闲端口；
- 只允许 `GET/HEAD`，不提供目录列表；
- 拒绝隐藏路径、越界路径和符号链接；
- 服务关闭时自动停止全部预览。

### 2.7 UI

- 交付页优先展示自动 Release、最终 ZIP、文件树和验证摘要；
- 运行页显示统一交付状态与可运行文件树；
- 两个页面均提供启动、打开和停止本地预览；
- 原始节点产物继续保留为中间证据，不再被误认为最终交付。

### 2.8 确定性归档

组装 ZIP 与 Release ZIP 固定条目顺序、时间戳、权限和压缩参数；同一组已物化字节重复压缩时摘要一致。Release ID 和发布时间仍是发布清单的审计输入，因此不同 Release 记录保持不同身份。

## 3. 主要入口

| 能力 | 入口 |
| --- | --- |
| 交付策略 | `backend/execution/delivery_policy.py` |
| 静态 Web 模板 | `backend/execution/templates/packs/static-web/single-page-v2-1/` |
| 浏览器基线 1.1 | `backend/execution/profiles/packs/verification/browser-baseline-v1-1/` |
| 自动 Release 与统一状态 | `backend/execution/service.py` |
| 宿主验收报告与 Release | `backend/execution/release_manifest.py` |
| 浏览器结构化证据 | `backend/execution/browser_gate.py`、`browser_gate.mjs` |
| 只读本地预览 | `backend/execution/preview.py` |
| 交付与运行 UI | `frontend/src/execution/DeliveryWorkspace.tsx`、`RunActivity.tsx` |

## 4. 兼容策略

- 旧运行继续读取原 `delivery`、`assembly.zip` 和模型源文档；
- 旧模板与 Profile 版本不被原地修改；
- 手动组合多 Run Release 继续可用；
- 不使用静态 Web Delivery Policy 的绑定保持原有验证和发布流程；
- 全局 `files` JSON 物化协议未加入；单文件仍由 `target_path` 直接表达，多成员包继续使用现有兼容协议。

## 5. 验收覆盖

- 新模板绑定冻结 `static-web/v1` 入口和自动发布策略；
- 一次 Run 验证通过后自动形成唯一 `DELIVERED` Release；
- Run 快照与交付接口显示同一 Release；
- Release ZIP 包含真实源文件、`acceptance-report.json`、清单和校验和；
- 重复 DOM ID 返回结构化 `duplicate-id` 证据与影响路径；
- 结构化路径只重跑所属节点及下游，证据不足时安全扩大范围；
- 本地预览可启动、只读访问并停止释放端口；
- 原有模板、浏览器、Release、Token、缓存和贪吃蛇基准回归继续通过。
