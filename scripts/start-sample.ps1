param(
  [int]$Port = 8000
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'

if (-not (Test-Path -LiteralPath $python)) {
  throw "Python virtual environment not found: $python"
}

$env:FLOWSTUDIO_PLANNING_OFFLINE_FIXTURE = 'e2e-handoff'
$env:FLOWSTUDIO_ENABLE_EXECUTION_FIXTURE = '1'

Set-Location -LiteralPath $root
& $python -m uvicorn backend.main:app --env-file .env --host 127.0.0.1 --port $Port
