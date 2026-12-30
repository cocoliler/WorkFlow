# WorkFlow 模板核心阶段实施记录

> 设计依据：`workflow-template-system-design.md`  
> 后续完整方案：`workflow-template-complete-solution.md`  
> 实施日期：2026-12-30  
> 范围：模板加载、版本冻结与复用机制；后续六阶段已在同一工作区完成

## 1. 本阶段边界

最初核心阶段没有实现宿主工程文件合并、前端模板选择器、Profile Pack 拆分或案例隔离；这些能力随后已按完整方案完成。模板编辑器与任意可执行模板仍不在范围内。模板不会向模型注入业务规则。

保留旧的 `ir.template` 工程执行继承信息，同时新增 `ir.template.packs`，避免破坏已有计划继承与缓存行为。

## 2. 已落地能力

| 能力 | 实施结果 | 入口 |
| --- | --- | --- |
| 模板合同 | `template-pack/v1` 严格拒绝未知字段，约束 ID、SemVer、类型、兼容性、变量、文件和文档角色 | `backend/execution/templates/contracts.py` |
| 可信加载 | 只扫描内置根与显式配置根；拒绝绝对路径、盘符、`..`、控制字符、符号链接、重解析点、未声明资产和超限 Pack | `backend/execution/templates/registry.py` |
| 摘要冻结 | 清单摘要覆盖 `template.json` 的原始字节和全部资产路径/字节摘要；绑定前重新计算；数据库只锁首次摘要，同一版本跨进程改写也会失败 | `TemplateRegistry.freeze`、`execution_template_versions` |
| 模板发现 | 新增列表与详情 API；详情只暴露相对资产路径、摘要和大小，不暴露宿主绝对路径 | `backend/execution/api.py` |
| 执行绑定 | `template_packs` 只发送 ID/version；服务端解析版本、校验兼容性并提交服务端生成的 `manifest_hash` | `ExecutionService.bind` |
| 任务与缓存 | 模板引用进入 `configuration_hash`、IR、任务契约、节点缓存和 primary 验证缓存；未选择模板时保留原有键与行为 | `backend/planning/contracts.py`、缓存模块 |
| 运行时保护 | 已有绑定启动时重新核对模板摘要；模板或宿主资产被修改后返回 `EXECUTION_BINDING_CHANGED` | `ExecutionService._require_binding_config` |
| Release 溯源 | Release 顶层记录 `template_refs`，来源 Run 与模型产物记录引用；同 ID/version 摘要冲突时拒绝组合发布 | `backend/execution/release_manifest.py` |
| 质量视图 | `execution-quality.templates` 返回使用模板的绑定数与版本/摘要计数 | `ExecutionService.quality` |
| 安全渲染 | 只替换声明变量，支持 text/identifier/number/boolean/enum/path/json，拒绝未知值、未知占位符和表达式 | `backend/execution/templates/renderer.py` |

## 3. 当前内置模板

- `docs/acceptance-report@1.0.0`：稳定验收报告版式，包含 Manifest、测试、冷复验、浏览器和来源槽位；不向平台核心写入业务规则。
- `verification/static-web-baseline@1.0.0`：通用静态 Web 验证声明。核心阶段只登记版本、兼容性和来源；真正改变浏览器门禁属于后续模板/Profile Pack 阶段。

额外模板根通过 `FLOWSTUDIO_TEMPLATE_ROOTS` 配置。多个根出现相同 ID/version、Schema 错误、资产摘要不符或路径异常时，注册表拒绝启动，而不是跳过坏 Pack。

## 4. 复用语义

当 `configuration.template_refs` 非空时，冻结引用进入节点缓存和 primary 验证缓存材料。任选模板的版本或内容摘要变化都会改变缓存键。没有模板引用时不增加这些字段，因此现有项目不因启用模板基础设施而失效。

模板引用同时写入每个冻结任务的 `template_packs` 字段和任务契约 hash。`manifest_hash` 由宿主重新计算，客户端提交的摘要不会被信任。

## 5. API 示例

```http
GET /api/v1/projects/{project_id}/template-packs
GET /api/v1/projects/{project_id}/template-packs/docs/acceptance-report/1.0.0
```

```json
{
  "plan_revision_id": "<frozen-plan-id>",
  "mode": "DEEPSEEK",
  "check": {"kind": "python", "required_names": []},
  "template_packs": [
    {
      "template_id": "docs/acceptance-report",
      "version": "1.0.0"
    }
  ]
}
```

绑定成功后，`configuration.template_refs` 包含：

```json
{
  "template_id": "docs/acceptance-report",
  "version": "1.0.0",
  "manifest_hash": "sha256:..."
}
```

## 6. 验证

新增 `backend/tests/test_execution_templates.py` 覆盖：

- Schema、重复版本、资产摘要和完整性变化；
- 路径穿越、绝对路径、控制字符和符号链接阻断；
- 单次替换、变量类型、路径安全、未知值与未知占位符；
- 受限变量渲染、模板清单变化使节点缓存和验证缓存失效；
- 任务契约 hash 包含模板引用。

全生命周期集成测试还验证：选择内置验收文档模板后，绑定冻结、两次 Run 复用、质量视图和 Release 来源均保持模板哈希。
