# Template Pack Core

本目录实现宿主控制的版本化模板核心。模板包是只读文件系统资产，不写入项目产物，也不接受模型或普通 API 修改。

## 当前范围

- `template-pack/v1` 严格 Schema；
- 可信根目录扫描、路径/重解析点/大小/摘要校验；
- 内容摘要冻结与绑定完整性复核；
- 列表、详情 API；
- 模板引用写入 IR、任务契约、节点缓存键、验证缓存键和 Release Manifest；
- 受控占位符渲染器，无表达式和脚本执行。

本阶段不包含宿主 CSS/JS 文件组装、模板编辑器、前端选择器、Profile Pack 迁移或贪吃蛇专用模板。

## 已登记模板

| Template | Version | 用途 |
| --- | --- | --- |
| `docs/acceptance-report` | `1.0.0` | 无业务规则的验收报告版式 |
| `verification/static-web-baseline` | `1.0.0` | 通用静态 Web 验证模板声明；本阶段只冻结来源，不新增领域断言 |

宿主可通过 `FLOWSTUDIO_TEMPLATE_ROOTS` 登记额外根目录，多个目录使用当前系统的 `os.pathsep` 分隔。重复 ID/version、摘要变化、符号链接或重解析点均 fail closed。数据库只保存首次登记的 ID/version 与摘要锁，不复制模板正文；同一版本在后续进程中被改写会拒绝启动。

## API

```text
GET /api/v1/projects/{project_id}/template-packs
GET /api/v1/projects/{project_id}/template-packs/{template_id}/{version}
```

绑定请求只提交 ID 和版本，服务端重新解析并冻结摘要：

```json
{
  "template_packs": [
    {
      "template_id": "docs/acceptance-report",
      "version": "1.0.0"
    }
  ]
}
```

绑定响应中的 `configuration.template_refs` 包含服务端生成的 `manifest_hash`，并进入：

- `configuration_hash`；
- `ir.template.packs`；
- 每个模型节点的任务契约；
- 节点缓存材料；
- primary 验证缓存材料；
- Run 快照；
- Release `template_refs` 与模型产物来源。

## 验证

```powershell
.\.venv\Scripts\python.exe -m pytest -q --basetemp .tmp\template-tests backend/tests/test_execution_templates.py
```
