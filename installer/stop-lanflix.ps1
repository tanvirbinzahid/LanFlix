# Stop THIS install's LANflix processes (used by the installer on upgrade and
# uninstall). Matches by path inside this folder only: other pythonw.exe apps,
# other rclone mounts and Plex Media Server are never touched.
$root = $PSScriptRoot.TrimEnd('\') + '\'
$procs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue
# 1. the watchdog first, or it would relaunch the GUI
$procs | Where-Object { $_.Name -eq 'powershell.exe' -and $_.CommandLine -and
                        $_.CommandLine.Contains($root + 'run-watchdog.ps1') } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
# 2. GUI (bundled pythonw) and the bundled rclone mount
$procs | Where-Object { $_.ExecutablePath -and
                        $_.ExecutablePath.StartsWith($root, [StringComparison]::OrdinalIgnoreCase) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 2
