# run-watchdog.ps1 — LANflix watchdog.
#
# Starts the GUI with the bundled portable pythonw (fallback: miniconda) and
# auto-restarts it when it dies with a crash code.
#
#   exit 0  = clean quit                    -> stop
#   exit 2  = another instance owns mutex   -> stop
#   anything else = crash (e.g. qwindows.dll stack overflow) -> wait & restart
#
# Crash-loop guard: up to 3 CONSECUTIVE quick crashes. But if the app ran for
# MORE than 5 MINUTES before crashing, that is a rare crash in a long, healthy
# session — NOT a crash loop — so the counter resets and the GUI keeps coming
# back. This means a "runs 10 min, crashes, restarts" pattern no longer leaves
# the app permanently dead after ~30 minutes. Every exit is logged to
# run-watchdog.log next to this file.

$ErrorActionPreference = 'SilentlyContinue'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

# Interpreter probe order must match launch-controller.vbs FindPythonw() and
# FindPythonw() in tools/LANflixLauncher.cs: root layout first (what the
# portable dist ships), then runtime\python (build-release.ps1's layout), then
# installed Python. Divergence here means the exe and the VBS could pick
# different interpreters.
$pyw = Join-Path $root 'pythonw.exe'
if (-not (Test-Path $pyw)) { $pyw = Join-Path $root 'runtime\python\pythonw.exe' }
if (-not (Test-Path $pyw)) { $pyw = 'C:\ProgramData\miniconda3\pythonw.exe' }
$gui = Join-Path $root 'plex-controller.pyw'
$log = Join-Path $root 'run-watchdog.log'

function Log([string]$m) {
    $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $m"
    Add-Content -Path $log -Value $line -Encoding UTF8
}

if (-not (Test-Path $pyw)) { Log "ERROR: no pythonw found ($pyw)"; exit 1 }
if (-not (Test-Path $gui)) { Log "ERROR: no plex-controller.pyw"; exit 1 }

$restarts = 0
$STABLE = 300   # seconds a session must run before a crash counts as "rare" not "loop"

while ($true) {
    $t0 = [DateTimeOffset]::Now.ToUnixTimeSeconds()
    $p = Start-Process -FilePath $pyw -ArgumentList "`"$gui`"" -WindowStyle Hidden -PassThru
    $p.WaitForExit()
    $code    = $p.ExitCode
    $t1      = [DateTimeOffset]::Now.ToUnixTimeSeconds()
    $elapsed = [int]($t1 - $t0)
    Log "exit=$code elapsed=${elapsed}s restarts=$restarts"

    if ($code -eq 0 -or $code -eq 2) { break }   # clean quit / second instance

    if ($elapsed -gt $STABLE) { $restarts = 0 }   # long session -> rare crash, reset counter
    $restarts++
    if ($restarts -ge 3) { Log "GIVING UP after 3 consecutive quick crashes"; break }
    Start-Sleep -Seconds 5
}
exit 0
