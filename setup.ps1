#Requires -Version 5.1
<#
One-time / repeatable Windows setup:
  1. Download pinned Temurin JRE 25 + signal-cli 0.14.11, verify SHA-256, extract.
  2. Create .venv and install the Python requirements.
It never asks for or stores API keys or Signal credentials.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$runtimeScript = Join-Path $root 'scripts\install-runtime.ps1'
& $runtimeScript
if ($LASTEXITCODE -ne 0) { throw 'Runtime installation failed.' }

$venvPython = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
    Write-Host '[setup] Creating .venv ...'
    & python -m venv (Join-Path $root '.venv')
    if ($LASTEXITCODE -ne 0) { throw 'Could not create .venv. Ensure Python 3.10+ is installed and on PATH.' }
}

$env:PYTHONUTF8 = '1'
Write-Host '[setup] Installing Python dependencies ...'
& $venvPython -m pip install --disable-pip-version-check --quiet -r (Join-Path $root 'requirements-dev.txt')
if ($LASTEXITCODE -ne 0) { throw 'pip install failed.' }

Write-Host ''
Write-Host '[setup] Done.' -ForegroundColor Green
Write-Host 'Next: copy .env.example to .env and fill DEEPSEEK_API_KEY, then run:'
Write-Host '  .\run.ps1 doctor'
Write-Host '  .\run.ps1 link'
Write-Host ''
Write-Host 'Daily use (tray icon, hidden window):'
Write-Host '  .\run-tray.ps1'
