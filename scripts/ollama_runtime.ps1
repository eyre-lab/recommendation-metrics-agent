# Shared local Ollama startup. No dependency on another checkout or model directory.
function Get-RecScopeLocalJson([string]$Url, [int]$TimeoutSec = 3) {
    try { return Invoke-RestMethod -Uri $Url -TimeoutSec $TimeoutSec }
    catch { return $null }
}

function Resolve-RecScopeOllama([string]$OllamaPath = $env:RECSCOPE_OLLAMA_EXE) {
    if (![string]::IsNullOrWhiteSpace($OllamaPath)) {
        if (!(Test-Path -LiteralPath $OllamaPath -PathType Leaf)) {
            throw 'The configured Ollama executable does not exist. Check -OllamaPath or RECSCOPE_OLLAMA_EXE.'
        }
        return (Resolve-Path -LiteralPath $OllamaPath).ProviderPath
    }
    $command = Get-Command -Name ollama -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -eq $command) {
        throw 'Ollama was not found in PATH. Install it, start ollama serve, or provide -OllamaPath. See README.md.'
    }
    return $command.Source
}

function Ensure-RecScopeOllama(
    [string]$BaseUrl,
    [string[]]$Models,
    [string]$RunsPath,
    [string]$OllamaPath = $env:RECSCOPE_OLLAMA_EXE
) {
    $BaseUrl = $BaseUrl.TrimEnd('/')
    $ready = Get-RecScopeLocalJson ($BaseUrl + '/api/version')
    if ($null -eq $ready) {
        $endpoint = [Uri]$BaseUrl
        if ($endpoint.Scheme -ne 'http' -or $endpoint.Host -notin @('127.0.0.1', 'localhost')) {
            throw 'The configured model endpoint is unavailable. Start that endpoint before launching RecScope.'
        }
        $executable = Resolve-RecScopeOllama $OllamaPath
        New-Item -ItemType Directory -Path $RunsPath -Force | Out-Null
        $env:OLLAMA_HOST = $endpoint.Authority
        $env:OLLAMA_NUM_PARALLEL = '1'
        $env:OLLAMA_NO_CLOUD = '1'
        # Preserve the user's OLLAMA_MODELS setting, or Ollama's own default.
        $modelProcess = Start-Process -FilePath $executable -ArgumentList 'serve' -WindowStyle Hidden -RedirectStandardOutput (Join-Path $RunsPath 'ollama-launch.stdout.log') -RedirectStandardError (Join-Path $RunsPath 'ollama-launch.stderr.log') -PassThru
        for ($attempt = 0; $attempt -lt 40; $attempt++) {
            $ready = Get-RecScopeLocalJson ($BaseUrl + '/api/version') 2
            if ($null -ne $ready) { break }
            $modelProcess.Refresh()
            if ($modelProcess.HasExited) { throw 'Ollama exited. See runs/ollama-launch.stderr.log.' }
            Start-Sleep -Milliseconds 500
        }
        if ($null -eq $ready) { throw 'Ollama did not become ready. See runs/ollama-launch.stderr.log.' }
    }
    $tags = Get-RecScopeLocalJson ($BaseUrl + '/api/tags')
    if ($null -eq $tags) { throw 'Could not read the configured Ollama model list.' }
    $names = @($tags.models | ForEach-Object { $_.name })
    foreach ($model in $Models) {
        if ($names -notcontains $model) { throw ('Required model is missing. Run: ollama pull ' + $model) }
    }
}
