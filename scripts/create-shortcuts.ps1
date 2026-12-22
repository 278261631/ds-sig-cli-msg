#Requires -Version 5.1
<#
Creates a shortcut that launches the tray UI with pythonw (no console window).
  - No switches: shortcut in project root only.
  - -Desktop:   also create a shortcut on the current user's desktop.
  - -Startup:   also start the tray automatically when this user logs in.
The UI starts hidden in the notification area and starts the assistant service.
#>
[CmdletBinding()]
param(
    [switch]$Desktop,
    [switch]$Startup
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path $root '.venv\Scripts\pythonw.exe'
$entry = Join-Path $root 'run_tray.py'
$icon = Join-Path $root 'assets\app.ico'
if (-not (Test-Path -LiteralPath $pythonw -PathType Leaf)) { throw 'Missing .venv\Scripts\pythonw.exe. Run setup.ps1 first.' }
if (-not (Test-Path -LiteralPath $entry -PathType Leaf)) { throw 'Missing run_tray.py.' }
if (-not (Test-Path -LiteralPath $icon -PathType Leaf)) { throw 'Missing assets\app.ico. Run python -m signal_deepseek.ui_icon first.' }

$shell = New-Object -ComObject WScript.Shell
function New-TrayShortcut([string]$Path) {
    $parent = Split-Path -Parent $Path
    if (-not (Test-Path -LiteralPath $parent)) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
    $shortcut = $shell.CreateShortcut($Path)
    $shortcut.TargetPath = $pythonw
    $shortcut.Arguments = '"' + $entry + '"'
    $shortcut.WorkingDirectory = $root
    $shortcut.IconLocation = $icon + ',0'
    $shortcut.Description = 'Signal x DeepSeek 本地助手（默认仅显示右下角托盘图标）'
    $shortcut.Save()
    Write-Host "[shortcut] $Path"
}

$name = 'Signal DeepSeek 助手.lnk'
New-TrayShortcut (Join-Path $root $name)
if ($Desktop) {
    New-TrayShortcut (Join-Path ([Environment]::GetFolderPath('Desktop')) $name)
}
if ($Startup) {
    New-TrayShortcut (Join-Path ([Environment]::GetFolderPath('Startup')) $name)
    Write-Host '[shortcut] 已启用当前用户登录后自动启动。'
}
