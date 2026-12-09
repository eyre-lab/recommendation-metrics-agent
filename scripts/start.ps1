[CmdletBinding()]
param(
    [ValidateRange(1024, 65535)][int]$Port = 8080,
    [switch]$NoBrowser,
    [string]$OllamaPath = $env:RECSCOPE_OLLAMA_EXE
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$bootstrapPath = Join-Path $projectRoot 'scripts\bootstrap_db.py'
$runsPath = Join-Path $projectRoot 'runs'
$webUrl = 'http://127.0.0.1:' + $Port
$env:PYTHONUTF8 = '1'
$OutputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

function Get-LocalJson([string]$Url, [int]$TimeoutSec = 3) {
    try { return Invoke-RestMethod -Uri $Url -TimeoutSec $TimeoutSec }
    catch { return $null }
}

if (!(Test-Path -LiteralPath $pythonPath)) {
    throw 'Missing .venv\Scripts\python.exe. See README.md to prepare the project environment.'
}
if (!(Test-Path -LiteralPath $bootstrapPath)) {
    throw 'Missing scripts\bootstrap_db.py. Restore the complete project first.'
}
New-Item -ItemType Directory -Path $runsPath -Force | Out-Null
. (Join-Path $PSScriptRoot 'ollama_runtime.ps1')
Push-Location -LiteralPath $projectRoot
try {
    Write-Output '正在检查本地 PostgreSQL 与只读视图...'
    & $pythonPath $bootstrapPath
    if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL preparation failed. See the error above.' }

    $config = Get-Content -LiteralPath (Join-Path $projectRoot 'config.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $ollamaUrl = ([string]$config.base_url).TrimEnd('/')
    Ensure-RecScopeOllama -BaseUrl $ollamaUrl -Models @([string]$config.chat_model) -RunsPath $runsPath -OllamaPath $OllamaPath

    $health = Get-LocalJson ($webUrl + '/api/health')
    if ($null -ne $health) {
        if ($health.service -ne 'recommendation-metrics-agent') {
            throw ('Port ' + $Port + ' is occupied by another service. Choose a different -Port.')
        }
        Write-Output '指标分析页面已在运行。'
    } else {
        Write-Output '正在启动指标分析页面...'
        $webProcess = Start-Process -FilePath $pythonPath -ArgumentList @('-X', 'utf8', '-m', 'app.cli', 'serve', '--port', [string]$Port) -WindowStyle Hidden -WorkingDirectory $projectRoot -RedirectStandardOutput (Join-Path $runsPath 'web.stdout.log') -RedirectStandardError (Join-Path $runsPath 'web.stderr.log') -PassThru
        $webProcess.Id | Set-Content -LiteralPath (Join-Path $runsPath 'web.pid') -Encoding ASCII
        $deadline = [DateTime]::UtcNow.AddSeconds(30)
        while ([DateTime]::UtcNow -lt $deadline) {
            $health = Get-LocalJson ($webUrl + '/api/health') 2
            if (($null -ne $health) -and ($health.service -eq 'recommendation-metrics-agent')) { break }
            if ($webProcess.HasExited) { throw 'The web service exited. See runs\web.stderr.log.' }
            Start-Sleep -Milliseconds 500
        }
        if (($null -eq $health) -or ($health.service -ne 'recommendation-metrics-agent')) {
            throw 'The web service was not ready within 30 seconds. See runs\web.stderr.log.'
        }
    }
    Write-Output ('页面地址：' + $webUrl)
    Write-Output '公开样本日期：2021-06-25 至 2021-07-06；推荐位置：前排、中排、后排。'
    Write-Output '运行日志保存在项目 runs 文件夹。已有数据库和模型服务会继续复用。'
    if (!$NoBrowser) { Start-Process $webUrl }
} finally {
    Pop-Location
}
