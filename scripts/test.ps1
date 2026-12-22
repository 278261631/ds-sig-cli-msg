#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$env:PYTHONUTF8 = '1'
Push-Location -LiteralPath $root
try {
    & (Join-Path $root '.venv\Scripts\python.exe') -m pytest @args
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
