# Template Pack Core

本目录实现宿主控制的版本化模板核心。模板包是只读文件系统资产，不写入项目产物，也不接受模型或普通 API 修改。

## 当前范围

- `template-pack/v1` 严格 Schema；
- 可信根目录扫描、路径/重解析点/大小/摘要校验；
- 内容摘要冻结与绑定完整性复核；
- 列表、详情 API；
- 模板引用写入 IR、任务契约、节点缓存键、验证缓存键和 Release Manifest；
- 受控占位符渲染器，无表达式和脚本执行。

完整实现还包含宿主 CSS/JS 文件组装、只读基线、验证 Profile 引用、最终 Release 文档、前端选择器和质量来源。模板编辑器与任意可执行模板仍不在范围内。

## 已登记模板

| Template | Version | 用途 |
| --- | --- | --- |
| `docs/acceptance-report` | `1.0.0` | 无业务规则的验收报告版式 |
| `docs/acceptance-report` | `2.0.0` | 区分 binding/release 变量的最终验收报告 |
| `node-test/base` | `2.0.0` | 引用固定 Node 测试命令与超时的通用验证模板 |
| `static-web/single-page` | `2.0.0` | 宿主基础 CSS、只读 JS 基线、模型页面目标与浏览器 Profile 引用 |
| `verification/static-web-baseline` | `1.0.0` | 通用静态 Web 验证模板声明；本阶段只冻结来源，不新增领域断言 |
| `verification/static-web-baseline` | `2.0.0` | 真正引用浏览器基线 Profile 的可执行验证模板 |

宿主可通过 `FLOWSTUDIO_TEMPLATE_ROOTS` 登记额外根目录，多个目录使用当前系统的 `os.pathsep` 分隔。重复 ID/version、摘要变化、符号链接或重解析点均 fail closed。数据库只保存首次登记的 ID/version 与摘要锁，不复制模板正文；同一版本在后续进程中被改写会拒绝启动。

## API

```text
GET /api/v1/projects/{project_id}/template-packs
GET /api/v1/projects/{project_id}/template-packs/{template_id}/{version}
```

绑定请求提交 ID、版本和 binding 变量，服务端重新解析、验证并冻结摘要：

```json
{
  "template_packs": [
    {
      "template_id": "docs/acceptance-report",
      "version": "2.0.0",
      "variables": {"product_name": "示例项目"}
    }
  ]
}
```

绑定响应中的 `configuration.template_refs` 与 `configuration.template_bindings` 包含服务端生成的 `manifest_hash`、变量摘要、投影摘要及 CAS 引用，并进入：

- `configuration_hash`；
- `ir.template.packs`；
- 每个模型节点的任务契约；
- 节点缓存材料；
- primary 验证缓存材料；
- Run 快照；
- Release `template_refs` 与模型产物来源。

`source=release` 变量只能由 Release 宿主填写；客户端提交会返回 `TEMPLATE_VALUE_INVALID`。模板资产在绑定时复制到 `template-objects/` CAS，删除源 Pack 后已有绑定仍可恢复。

## 验证

```powershell
.\.venv\Scripts\python.exe -m pytest -q --basetemp .tmp\template-tests backend/tests/test_execution_templates.py
```
