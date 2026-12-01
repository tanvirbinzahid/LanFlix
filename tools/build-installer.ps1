<#
.SYNOPSIS
  Build LANflix-Setup-<version>.exe (one-file installer).
.DESCRIPTION
  1. build-release.ps1 stages the app folder (Python runtime, pruned PySide6,
     rclone, LANflix.exe) and smoke-tests it.
  2. The WinFsp installer is downloaded once (pinned version, SHA-256 checked).
  3. Inno Setup compiles installer\LANflix.iss.
  Output: build\installer\LANflix-Setup-<version>.exe
.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File tools\build-installer.ps1
#>
param(
    [string]$Iscc = "",
    [string]$WorkDir = ""
)
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
if (-not $WorkDir) { $WorkDir = Join-Path $repo "build" }

# Pinned WinFsp (https://github.com/winfsp/winfsp/releases). Update both together.
$WinFspUrl    = "https://github.com/winfsp/winfsp/releases/download/v2.2/winfsp-2.2.26323.msi"
$WinFspSha256 = "36CE01F9EEDBBE6842B7FB4BEDC79D7D4F71983E8ACEB6877B46A07B331C7E19"

if (-not $Iscc) {
    $Iscc = @(
        (Get-Command iscc.exe -ErrorAction SilentlyContinue).Source,
        "$env:LOCALAPPDATA\Programs\Inno Setup 7\ISCC.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 7\ISCC.exe"
    ) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
}
if (-not $Iscc) { throw "Inno Setup (ISCC.exe) not found. Install it from https://jrsoftware.org/isdl.php or pass -Iscc." }

$version = (Select-String -Path (Join-Path $repo "app\__init__.py") -Pattern '__version__\s*=\s*"([^"]+)"').Matches[0].Groups[1].Value
Write-Host "[installer] LANflix $version"

# 1. stage the app
$stageRoot = Join-Path $WorkDir "stage"
& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $repo "build-release.ps1") -OutRoot $stageRoot -SkipZip
if ($LASTEXITCODE -ne 0) { throw "build-release.ps1 failed" }
$source = Join-Path $stageRoot "LANflix"
if (-not (Test-Path (Join-Path $source "LANflix.exe"))) { throw "staged folder has no LANflix.exe" }

# 2. WinFsp
$cache = Join-Path $WorkDir "downloads"
New-Item -ItemType Directory -Force -Path $cache | Out-Null
$msi = Join-Path $cache (Split-Path $WinFspUrl -Leaf)
if (-not (Test-Path $msi)) {
    Write-Host "[installer] downloading $WinFspUrl"
    Invoke-WebRequest -Uri $WinFspUrl -OutFile $msi -UseBasicParsing
}
if ((Get-FileHash $msi -Algorithm SHA256).Hash -ne $WinFspSha256) {
    Remove-Item $msi -Force
    throw "WinFsp download failed its SHA-256 check - deleted"
}

# 3. compile
$out = Join-Path $WorkDir "installer"
& $Iscc /Q "/DAppVersion=$version" "/DSourceDir=$source" "/DWinFspMsi=$msi" "/O$out" (Join-Path $repo "installer\LANflix.iss")
if ($LASTEXITCODE -ne 0) { throw "ISCC failed ($LASTEXITCODE)" }
$exe = Join-Path $out "LANflix-Setup-$version.exe"
Write-Host ("[installer] done: {0} ({1:N0} MB)" -f $exe, ((Get-Item $exe).Length / 1MB))
