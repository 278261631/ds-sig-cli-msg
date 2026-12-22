[CmdletBinding()]
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$RemainingArgs
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    Write-Host 'Python environment not found. Run .\setup.ps1 first.' -ForegroundColor Red
    exit 1
}

$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
Push-Location -LiteralPath $root
try {
    & $python -m signal_deepseek @RemainingArgs
    $code = $LASTEXITCODE
}
finally {
    Pop-Location
}
exit $code
