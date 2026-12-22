#Requires -Version 5.1
<#
Downloads the exact, pinned runtime versions used and tested by this project.
Every archive is checked against a hard-coded SHA-256 before extraction.
Safe to re-run; already installed components are skipped.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$runtimeDir = Join-Path $root 'runtime'
$downloads = Join-Path $runtimeDir 'downloads'
New-Item -ItemType Directory -Force -Path $downloads | Out-Null

$jre = @{
    Name = 'Temurin JRE 25.0.5.1+2 (Windows x64)'
    Url = 'https://github.com/adoptium/temurin25-binaries/releases/download/jdk-25.0.5.1%2B2/OpenJDK25U-jre_x64_windows_hotspot_25.0.5.1_2.zip'
    File = 'OpenJDK25U-jre_x64_windows_hotspot_25.0.5.1_2.zip'
    Sha256 = '3260a1b9899f30ac80d737daafc053042c525249f52d066101fbf81d78d73f25'
}
$signal = @{
    Name = 'signal-cli 0.14.11'
    Url = 'https://github.com/AsamK/signal-cli/releases/download/v0.14.11/signal-cli-0.14.11.tar.gz'
    File = 'signal-cli-0.14.11.tar.gz'
    Sha256 = '8653c5eb2b6ca7ba7561a198142b5534b7aa082460e4080afa2968948d969c77'
}

function Get-VerifiedArchive {
    param([hashtable]$Spec)
    $dest = Join-Path $downloads $Spec.File
    if (Test-Path -LiteralPath $dest -PathType Leaf) {
        $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $dest).Hash.ToLowerInvariant()
        if ($actual -eq $Spec.Sha256) {
            Write-Host "[runtime] Using verified cached $($Spec.File)"
            return $dest
        }
        Write-Host "[runtime] Cached $($Spec.File) failed SHA-256; downloading again."
        Remove-Item -LiteralPath $dest -Force
    }
    $curl = Get-Command 'curl.exe' -ErrorAction SilentlyContinue
    if (-not $curl) { throw 'curl.exe is required (included with Windows 10/11).' }
    Write-Host "[runtime] Downloading $($Spec.Name) ..."
    & $curl.Source -L --fail --retry 3 --silent --show-error -o $dest $Spec.Url
    if ($LASTEXITCODE -ne 0) { throw "Download failed: $($Spec.Name)" }
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $dest).Hash.ToLowerInvariant()
    if ($actual -ne $Spec.Sha256) {
        Remove-Item -LiteralPath $dest -Force -ErrorAction SilentlyContinue
        throw "SHA-256 mismatch for $($Spec.File): expected $($Spec.Sha256), got $actual"
    }
    Write-Host "[runtime] Verified SHA-256 for $($Spec.File)"
    return $dest
}

function Expand-PinnedArchive {
    param(
        [string]$Archive,
        [string]$StageName,
        [string]$ExtractedTopName,
        [string]$TargetName
    )
    $runtimeFull = [IO.Path]::GetFullPath($runtimeDir)
    $stage = [IO.Path]::GetFullPath((Join-Path $runtimeDir $StageName))
    $target = [IO.Path]::GetFullPath((Join-Path $runtimeDir $TargetName))
    if (-not $stage.StartsWith($runtimeFull + [IO.Path]::DirectorySeparatorChar) -or -not $target.StartsWith($runtimeFull + [IO.Path]::DirectorySeparatorChar)) {
        throw 'Unsafe runtime extraction path.'
    }
    if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
    if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $stage | Out-Null
    Write-Host "[runtime] Extracting $StageName ..."
    & tar.exe -xf $Archive -C $stage
    if ($LASTEXITCODE -ne 0) { throw "Extraction failed: $Archive" }
    $extracted = Join-Path $stage $ExtractedTopName
    if (-not (Test-Path -LiteralPath $extracted -PathType Container)) { throw "Archive layout unexpected: $extracted missing." }
    Move-Item -LiteralPath $extracted -Destination $target
    Remove-Item -LiteralPath $stage -Recurse -Force
}

$jreZip = Get-VerifiedArchive $jre
$jreTarget = Join-Path $runtimeDir 'jre-25'
if (Test-Path -LiteralPath (Join-Path $jreTarget 'bin\java.exe') -PathType Leaf) {
    Write-Host "[runtime] JRE already present: $jreTarget"
}
else {
    Expand-PinnedArchive -Archive $jreZip -StageName 'extract-jre' -ExtractedTopName 'jdk-25.0.5.1+2-jre' -TargetName 'jre-25'
}

$signalArchive = Get-VerifiedArchive $signal
$signalTarget = Join-Path $runtimeDir 'signal-cli'
if (Test-Path -LiteralPath (Join-Path $signalTarget 'lib\signal-cli-0.14.11.jar') -PathType Leaf) {
    Write-Host "[runtime] signal-cli already present: $signalTarget"
}
else {
    Expand-PinnedArchive -Archive $signalArchive -StageName 'extract-signal' -ExtractedTopName 'signal-cli-0.14.11' -TargetName 'signal-cli'
}

$javaExe = Join-Path $jreTarget 'bin\java.exe'
if (-not (Test-Path -LiteralPath $javaExe -PathType Leaf)) { throw 'Java executable missing after installation.' }
$versionOutput = (& $javaExe -version 2>&1 | Out-String)
if ($LASTEXITCODE -ne 0 -or $versionOutput -notmatch 'version "25\.') { throw "Java 25 verification failed: $versionOutput" }
Write-Host '[runtime] Ready: JRE 25.0.5.1+2 and signal-cli 0.14.11' -ForegroundColor Green
