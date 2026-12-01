$ErrorActionPreference = 'Stop'
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$wpf = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\WPF'
$references = @('System.dll','System.Core.dll','System.Data.dll','System.Xaml.dll','System.Web.Extensions.dll',
    (Join-Path $wpf 'WindowsBase.dll'), (Join-Path $wpf 'PresentationCore.dll'), (Join-Path $wpf 'PresentationFramework.dll'))
$arguments = @('/nologo', '/codepage:65001', '/target:winexe',
    ('/out:' + (Join-Path $PSScriptRoot 'desktop_integration\HistoryMatchingWorkbench.exe')),
    '/win32manifest:F:\PROJECTS\agent__HISTORY MATCHING\desktop.manifest')
$arguments += $references | ForEach-Object { '/reference:' + $_ }
$arguments += @('desktop-wpf.cs','desktop-plot.cs','desktop-agent.cs') | ForEach-Object { Join-Path $PSScriptRoot ('desktop_integration\' + $_) }
& $compiler @arguments
if ($LASTEXITCODE -ne 0) { throw '桌面集成编译失败。' }
Write-Output '桌面集成编译通过。'
