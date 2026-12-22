[CmdletBinding()]
param(
    [switch]$Show,
    [switch]$NoAutostart
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$pythonw = Join-Path $root '.venv\Scripts\pythonw.exe'
$entry = Join-Path $root 'run_tray.py'
if (-not (Test-Path -LiteralPath $pythonw -PathType Leaf)) {
    Write-Error 'Python environment not found. Run setup.ps1 first.'
    exit 1
}

$arguments = @('"' + $entry + '"')
if ($Show) { $arguments += '--show' }
if ($NoAutostart) { $arguments += '--no-autostart' }
Start-Process -FilePath $pythonw -ArgumentList $arguments -WorkingDirectory $root
