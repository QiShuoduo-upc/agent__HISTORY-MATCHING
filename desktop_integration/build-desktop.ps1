$ErrorActionPreference='Stop'
$compiler=Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if(-not(Test-Path -LiteralPath $compiler)){throw 'Windows .NET Framework compiler is missing.'}
$wpf=Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\WPF'
$refs=@('System.dll','System.Core.dll','System.Data.dll','System.Xaml.dll','System.Web.Extensions.dll',(Join-Path $wpf 'WindowsBase.dll'),(Join-Path $wpf 'PresentationCore.dll'),(Join-Path $wpf 'PresentationFramework.dll'))
$arguments=@('/nologo','/codepage:65001','/target:winexe',('/win32manifest:'+(Join-Path $PSScriptRoot 'desktop.manifest')),('/out:'+(Join-Path $PSScriptRoot 'HistoryMatchingWorkbench.exe')))
$arguments+=$refs|ForEach-Object{'/reference:'+$_}
$arguments+=@((Join-Path $PSScriptRoot 'desktop-wpf.cs'),(Join-Path $PSScriptRoot 'desktop-plot.cs'),(Join-Path $PSScriptRoot 'desktop-agent.cs'))
& $compiler @arguments
if($LASTEXITCODE -ne 0){throw 'Desktop launcher compilation failed.'}
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'desktop-app.config') -Destination (Join-Path $PSScriptRoot 'HistoryMatchingWorkbench.exe.config') -Force
try{
 Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'HistoryMatchingWorkbench.exe') -Destination (Join-Path $PSScriptRoot 'HistoryMatchingDesktop.exe') -Force -ErrorAction Stop
 Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'desktop-app.config') -Destination (Join-Path $PSScriptRoot 'HistoryMatchingDesktop.exe.config') -Force
}catch{Write-Output 'Existing desktop executable is in use; the new shortcut will use HistoryMatchingWorkbench.exe.'}
Write-Output 'Built HistoryMatchingWorkbench.exe (WPF / PerMonitorV2)'
