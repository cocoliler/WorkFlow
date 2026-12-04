# 启动作业三 E/F 观测工作台（observatory/）
#
# 默认监听 127.0.0.1:8010，数据目录为仓库内 observatory\.data。
# 与 FlowStudio（:8000）同时运行；在 .env 里设置
#   WORKFLOW_OBSERVATORY_URL=http://127.0.0.1:8010/
# 后，讨论活动的执行关联会给出「查看全局运行」链接。
#
# 示例：
#   .\scripts\run-observatory.ps1
#   .\scripts\run-observatory.ps1 -Port 8011 -ExecutionConfig .\execution.ef.json

[CmdletBinding()]
param(
    [string]$HostAddress = "127.0.0.1",
    [int]$Port = 8010,
    [string]$DataDir = "",
    [string]$ExecutionConfig = "",
    [string]$Python = ""
)

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$observatory = Join-Path $repoRoot "observatory"
if (-not (Test-Path $observatory)) {
    throw "未找到 observatory 目录：$observatory"
}

if (-not $DataDir) { $DataDir = Join-Path $observatory ".data" }
$DataDir = [System.IO.Path]::GetFullPath($DataDir)
[System.IO.Directory]::CreateDirectory($DataDir) | Out-Null

if ($ExecutionConfig) {
    $ExecutionConfig = [System.IO.Path]::GetFullPath($ExecutionConfig)
    if (-not (Test-Path -LiteralPath $ExecutionConfig -PathType Leaf)) {
        throw "未找到执行配置文件：$ExecutionConfig"
    }
}

if ($Python -and ($Python.Contains("\") -or $Python.Contains("/") -or (Test-Path -LiteralPath $Python))) {
    $Python = [System.IO.Path]::GetFullPath($Python)
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        throw "未找到 Python 可执行文件：$Python"
    }
}

# 解析顺序：-Python 参数 → 环境变量 FLOWSTUDIO_OBSERVATORY_PYTHON → PATH 里的 python → py 启动器。
# pyproject.toml 声明最低 3.11；E/F 验收基线在 3.12 上取得。
if (-not $Python) {
    $envPython = $env:FLOWSTUDIO_OBSERVATORY_PYTHON
    if ($envPython) {
        if (-not (Test-Path -LiteralPath $envPython -PathType Leaf)) {
            throw "FLOWSTUDIO_OBSERVATORY_PYTHON 指向的文件不存在：$envPython"
        }
        $Python = $envPython
    }
}
if (-not $Python) {
    $found = Get-Command python -ErrorAction SilentlyContinue
    if ($found) {
        $Python = $found.Source
    } elseif (Get-Command py -ErrorAction SilentlyContinue) {
        $Python = "py"
    } else {
        throw "未找到 Python。请安装 3.11+，或用 -Python 指定解释器路径。"
    }
}

$version = & $Python -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
if ($LASTEXITCODE -ne 0 -or -not $version) {
    throw "无法执行 Python：$Python"
}
if ($version -ne "3.12") {
    Write-Warning "当前 Python 为 $version；E/F 验收基线在 3.12 上取得，行为可能有差异。"
}

$arguments = @(
    "-B", "-m", "prototype.wf_observe.server",
    "--host", $HostAddress,
    "--port", $Port,
    "--data-dir", $DataDir
)
if ($ExecutionConfig) { $arguments += @("--execution-config", $ExecutionConfig) }

Write-Host "启动 E/F 观测工作台：http://${HostAddress}:$Port/" -ForegroundColor Cyan
Write-Host "数据目录：$DataDir"
Write-Host "工作目录：$observatory"

Push-Location $observatory
try {
    & $Python @arguments
} finally {
    Pop-Location
}
