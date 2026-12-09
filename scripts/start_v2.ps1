[CmdletBinding()]
param([ValidateRange(1024,65535)][int]$Port=8081,[switch]$NoBrowser,[string]$OllamaPath=$env:RECSCOPE_OLLAMA_EXE)
$ErrorActionPreference='Stop'
$projectRoot=Split-Path -Parent $PSScriptRoot
$pythonPath=Join-Path $projectRoot '.venv\Scripts\python.exe'
$env:PYTHONUTF8='1'
[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false)
if (!(Test-Path -LiteralPath $pythonPath)) {throw 'Missing project .venv. Read README.md setup steps.'}
. (Join-Path $PSScriptRoot 'ollama_runtime.ps1')
$runsPath=Join-Path $projectRoot 'runs'
New-Item -ItemType Directory -Path $runsPath -Force | Out-Null
Push-Location -LiteralPath $projectRoot
try {
    $config=Get-Content -LiteralPath (Join-Path $projectRoot 'config_v2.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    Ensure-RecScopeOllama -BaseUrl ([string]$config.base_url) -Models @([string]$config.chat_model,[string]$config.embedding_model) -RunsPath $runsPath -OllamaPath $OllamaPath
    & $pythonPath -X utf8 scripts/bootstrap_v2.py
    if ($LASTEXITCODE -ne 0) {throw 'Database verification failed. Run setup from README.md.'}
    if (!(Test-Path -LiteralPath 'data\vector_store\snapshot.json')) {
        & $pythonPath -X utf8 scripts/build_vector_index.py
        if ($LASTEXITCODE -ne 0) {throw 'Vector index build failed.'}
    }
    $url='http://127.0.0.1:'+$Port
    try {$health=Invoke-RestMethod ($url+'/api/v2/health') -TimeoutSec 2} catch {$health=$null}
    if ($null -ne $health -and $health.service -ne 'recscope-v2') {throw 'Requested port is occupied by another service.'}
    if ($null -eq $health) {
        $webProcess=Start-Process -FilePath $pythonPath -ArgumentList @('-X','utf8','-m','insight_agent.cli','serve','--port',[string]$Port) -WorkingDirectory $projectRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $projectRoot 'runs\v2-web.stdout.log') -RedirectStandardError (Join-Path $projectRoot 'runs\v2-web.stderr.log') -PassThru
        $webProcess.Id | Set-Content -LiteralPath 'runs\v2-web.pid' -Encoding ASCII
        for ($i=0;$i -lt 40;$i++) {try {$health=Invoke-RestMethod ($url+'/api/v2/health') -TimeoutSec 2;break} catch {Start-Sleep -Milliseconds 500}}
        if ($null -eq $health) {throw 'Web service did not become ready. See runs/v2-web.stderr.log.'}
    }
    Write-Output ('RecScope 2.0 is running: '+$url)
    Write-Output 'For evaluation, stop this web process first: Qdrant local storage permits one process.'
    if (!$NoBrowser) {Start-Process $url}
} finally {Pop-Location}
