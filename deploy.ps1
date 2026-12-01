<#
.SYNOPSIS
  Copy the app code from this repo into the live install (LANflix-Portable).

.DESCRIPTION
  This repo is the ONLY place code is edited. The live install is produced
  from it by this script, so the two can never drift apart.

  Copies ONLY code: app\*.py, app\qml\*.qml and the launcher scripts.
  NEVER touches settings.json, mount-links.json, logs, rclone\, pyside6_deps\,
  the bundled Python runtime, or anything Plex owns.

  Default is a DRY RUN that only lists what would change. Every file it
  replaces is backed up first to <Target>\.deploy-backups\<timestamp>\.

.EXAMPLE
  .\deploy.ps1                 # dry run: show what would change
  .\deploy.ps1 -Apply          # copy the changed files
  .\deploy.ps1 -Apply -Restart # copy, then restart the LANflix GUI
#>
param(
    [string]$Target = (Join-Path $PSScriptRoot "..\LANflix-Portable"),
    [switch]$Apply,
    [switch]$Restart
)
$ErrorActionPreference = "Stop"
$Source = $PSScriptRoot
$Target = (Resolve-Path $Target).Path

if (-not (Test-Path (Join-Path $Target "app\main.py"))) {
    throw "Target '$Target' does not look like a LANflix install (no app\main.py)."
}

# The deploy set: code only.
$files = @()
$files += Get-ChildItem (Join-Path $Source "app") -Filter *.py -File
$files += Get-ChildItem (Join-Path $Source "app\qml") -Filter *.qml -File
foreach ($f in "plex-controller.pyw", "launch-controller.vbs", "start-rclone-mount.ps1",
               "run-watchdog.ps1", "run.bat") {
    $files += Get-Item (Join-Path $Source $f)
}

$changes = @()
foreach ($f in $files) {
    $rel = $f.FullName.Substring($Source.Length).TrimStart('\')
    $dst = Join-Path $Target $rel
    if (-not (Test-Path $dst)) { $changes += [pscustomobject]@{ Kind = "NEW"; Rel = $rel; Src = $f.FullName; Dst = $dst }; continue }
    if ((Get-FileHash $f.FullName).Hash -ne (Get-FileHash $dst).Hash) {
        $changes += [pscustomobject]@{ Kind = "CHANGED"; Rel = $rel; Src = $f.FullName; Dst = $dst }
    }
}

if ($changes.Count -eq 0) { Write-Host "Live install is already up to date ($($files.Count) files checked)."; exit 0 }
$changes | ForEach-Object { Write-Host ("{0,-8} {1}" -f $_.Kind, $_.Rel) }

if (-not $Apply) {
    Write-Host "`nDRY RUN - nothing copied. Re-run with -Apply to deploy $($changes.Count) file(s)."
    exit 0
}

$backup = Join-Path $Target (".deploy-backups\" + (Get-Date -Format "yyyyMMdd-HHmmss"))
foreach ($c in $changes) {
    if ($c.Kind -eq "CHANGED") {
        $b = Join-Path $backup $c.Rel
        New-Item -ItemType Directory -Force -Path (Split-Path $b) | Out-Null
        Copy-Item $c.Dst $b
    }
    New-Item -ItemType Directory -Force -Path (Split-Path $c.Dst) | Out-Null
    Copy-Item $c.Src $c.Dst -Force
}
Write-Host "`nDeployed $($changes.Count) file(s). Backups of replaced files: $backup"

if ($Restart) {
    # Kill ONLY the LANflix GUI of this install (matched by command line, never
    # by image name: other pythonw apps exist). The mount and Plex keep running.
    $pyw = Join-Path $Target "plex-controller.pyw"
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' or Name='python.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine.Contains($pyw) } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Write-Host "Stopped GUI pid $($_.ProcessId)" }
    Start-Sleep -Seconds 2
    Start-Process wscript.exe -ArgumentList ('"' + (Join-Path $Target "launch-controller.vbs") + '"')
    Write-Host "Relaunched via launch-controller.vbs - check gui-debug.log for 'QML warnings: 0'."
} else {
    Write-Host "The running GUI still has the old code. Restart it (tray > Quit, then relaunch) or use -Restart."
}
