param([switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
$pythonExe = Join-Path $projectRoot '.venv\Scripts\python.exe'
$storageRoot = Join-Path $PSScriptRoot 'storage'
$localUrl = 'http://127.0.0.1:8848'
if (-not (Test-Path -LiteralPath $pythonExe)) {
    throw 'Python environment missing. Install well_agent_web/requirements.txt first.'
}

function Get-StrataHealth {
    try { return Invoke-RestMethod "$localUrl/api/health" -TimeoutSec 2 } catch { return $null }
}

$health = Get-StrataHealth
if ($health -and ($health.app -ne 'strata-web' -or $health.project -ne $projectRoot)) {
    throw 'Port 8848 belongs to another application or project.'
}
if (-not $health) {
    New-Item -ItemType Directory -Path $storageRoot -Force | Out-Null
    $serverProcess = Start-Process -FilePath $pythonExe -ArgumentList @(
        '-X', 'utf8', '-m', 'uvicorn', 'well_agent_web.server:app',
        '--host', '127.0.0.1', '--port', '8848'
    ) -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru `
      -RedirectStandardOutput (Join-Path $storageRoot 'server.out.log') `
      -RedirectStandardError (Join-Path $storageRoot 'server.err.log')
    Set-Content -LiteralPath (Join-Path $storageRoot 'launcher.pid') -Value $serverProcess.Id
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        $health = Get-StrataHealth
        if ($health) { break }
        if ($serverProcess.HasExited) {
            throw "Server exited. See $storageRoot\server.err.log"
        }
        Start-Sleep -Milliseconds 200
    }
    if (-not $health -or $health.app -ne 'strata-web' -or $health.project -ne $projectRoot) {
        throw "Server not ready. See $storageRoot\server.err.log"
    }
}
Write-Host "Strata is running at $localUrl"
if (-not $NoBrowser) { Start-Process $localUrl }
