$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
$localUrl = 'http://127.0.0.1:8848'
try { $health = Invoke-RestMethod "$localUrl/api/health" -TimeoutSec 2 } catch {
    Write-Host 'Strata is already stopped.'
    exit 0
}
if ($health.app -ne 'strata-web' -or $health.project -ne $projectRoot) {
    throw 'The service on port 8848 does not belong to this project.'
}
$ownedProcess = Get-CimInstance Win32_Process -Filter "ProcessId=$($health.pid)"
if ($ownedProcess.CommandLine -notlike '*uvicorn well_agent_web.server:app*--port 8848*') {
    throw 'Process identity could not be verified.'
}
$workspaceState = Invoke-RestMethod "$localUrl/api/workspace" -TimeoutSec 2
$jobs = @($workspaceState.jobs) + @($workspaceState.fits)
if ($jobs | Where-Object { $_.status -in @('queued', 'running') }) {
    throw 'A simulation is still running. Wait for it to finish before stopping.'
}
Stop-Process -Id $health.pid
Write-Host 'Strata stopped. Imported files and completed results remain in storage.'
