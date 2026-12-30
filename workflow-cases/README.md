# WorkFlow 可携带案例

## 霓虹贪吃蛇全流程案例

`neon-snake-workflow.zip` 是从本地 WorkFlow 数据库导出的单项目记录，包含讨论、签收规格、规划、执行、验证与相关运行产物。案例不会把本机数据库直接提交到仓库。

### 一键启动独立案例库

在仓库根目录执行：

```powershell
.\scripts\start-neon-snake-case.ps1
```

脚本会把案例导入 `.tmp\neon-snake-case\discussions.sqlite3`，不会改动默认工作数据库。启动后打开：

```text
http://127.0.0.1:8000/
```

项目首页会出现「霓虹贪吃蛇 · WorkFlow 全流程案例」。

### 导入现有 WorkFlow 数据库

先停止正在运行的 WorkFlow 服务，再执行：

```powershell
.\.venv\Scripts\python.exe scripts\import_workflow_case.py workflow-cases\neon-snake-workflow.zip
```

可用 `--database <路径>` 指定其他数据库。导入是幂等的：相同项目已存在时不会重复写入。

### 重新导出案例包

```powershell
.\.venv\Scripts\python.exe scripts\export_workflow_case.py `
  --project-id 12b2d2a9-b197-4b1d-b4c0-00c54a68b8a4 `
  --output workflow-cases\neon-snake-workflow.zip --force
```

案例包包含 `manifest.json`、`database.json` 与 `execution/` 运行产物；导入时会校验表结构、行数、文件大小和 SHA-256。
