@echo off
rem ── LANflix watchdog launcher (thin wrapper) ────────────────────────
rem The real logic lives in run-watchdog.ps1: it starts the GUI with the
rem bundled portable pythonw (fallback: miniconda) and auto-restarts it after
rem a crash. Exit codes: 0 = clean quit, 2 = second instance, else = crash.
rem A crash after a stable >5-min run resets the crash counter, so a rare
rem crash in a long session never leaves the GUI permanently down.
rem
rem `start /b` keeps the child PowerShell in THIS console (hidden when the
rem VBS launches us), so no window flashes at boot.
setlocal EnableExtensions
cd /d "%~dp0"
start "" /b powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0run-watchdog.ps1"
exit /b 0
