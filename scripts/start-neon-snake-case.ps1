param(
  [int]$Port = 8000,
  [string]$Directory = ""
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$bundle = Join-Path $root 'workflow-cases\neon-snake-workflow.zip'
$projectId = '12b2d2a9-b197-4b1d-b4c0-00c54a68b8a4'

if (-not (Test-Path -LiteralPath $python)) {
  throw "Python virtual environment not found: $python"
}
if (-not (Test-Path -LiteralPath (Join-Path $root 'frontend\dist\index.html'))) {
  throw "Frontend build not found. Run: npm.cmd --prefix frontend ci; npm.cmd --prefix frontend run build"
}
if (-not $Directory) {
  $Directory = Join-Path $root '.tmp\neon-snake-case'
}

New-Item -ItemType Directory -Force -Path $Directory | Out-Null
$database = Join-Path $Directory 'discussions.sqlite3'

& $python (Join-Path $root 'scripts\import_workflow_case.py') $bundle --database $database
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$env:DISCUSSION_DB = $database
Set-Location -LiteralPath $root
Write-Host "WorkFlow 案例：http://127.0.0.1:$Port/projects/$projectId/discussion"
Write-Host "执行记录：http://127.0.0.1:$Port/projects/$projectId/execution"
Write-Host "交付记录：http://127.0.0.1:$Port/projects/$projectId/delivery"
& $python -m uvicorn backend.main:app --host 127.0.0.1 --port $Port
