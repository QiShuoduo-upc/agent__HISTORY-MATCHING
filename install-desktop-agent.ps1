# 把已经编译的集成代码安装到用户指定的现有助手；修改前保留备份。
[CmdletBinding()]
param([string]$AppRoot = 'F:\PROJECTS\agent__HISTORY MATCHING')
$ErrorActionPreference = 'Stop'
$sourceRoot = $PSScriptRoot
$targetRoot = [IO.Path]::GetFullPath($AppRoot)
if (-not (Test-Path -LiteralPath (Join-Path $targetRoot 'HistoryMatchingWorkbench.exe'))) {
    throw '目标目录不是现有历史拟合评价助手。'
}
$sourceExe = Join-Path $sourceRoot 'desktop_integration\HistoryMatchingWorkbench.exe'
if (-not (Test-Path -LiteralPath $sourceExe)) { throw '请先编译 desktop_integration 中的界面代码。' }
$files = @('desktop-wpf.cs','desktop-plot.cs','desktop-ui.xaml','build-desktop.ps1','desktop-agent.cs','text-agent.config.json','HistoryMatchingWorkbench.exe')
$backup = Join-Path $targetRoot ('backups\text-agent-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
New-Item -ItemType Directory -Path $backup -Force | Out-Null
foreach ($name in $files) {
    $current = Join-Path $targetRoot $name
    if (Test-Path -LiteralPath $current) { Copy-Item -LiteralPath $current -Destination (Join-Path $backup $name) }
}
foreach ($name in @('desktop-wpf.cs','desktop-plot.cs','desktop-ui.xaml','build-desktop.ps1','desktop-agent.cs','HistoryMatchingWorkbench.exe')) {
    Copy-Item -LiteralPath (Join-Path $sourceRoot ('desktop_integration\' + $name)) -Destination (Join-Path $targetRoot $name) -Force
}
$configuration = @{
    source_root = $sourceRoot
    python = Join-Path $sourceRoot '.venv\Scripts\python.exe'
}
[IO.File]::WriteAllText((Join-Path $targetRoot 'text-agent.config.json'), ($configuration | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
Write-Output ('已安装文字模拟入口。备份目录：' + $backup)
Write-Output ('Agent Python 源码：' + $sourceRoot)
