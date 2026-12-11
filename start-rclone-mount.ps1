# start-rclone-mount.ps1 — boot-time mount launcher (recovery-safe).
#
# rclone options are read from <this folder>\settings.json so this script
# mounts with exactly the same flags the GUI uses (app/rclone.py
# build_mount_args). Changing cache/bandwidth settings in the GUI therefore
# also changes the next boot-time mount.

$ErrorActionPreference = "SilentlyContinue"

# Position-independent: the dist may live in any folder.
$root       = Split-Path -Parent $MyInvocation.MyCommand.Path
# Default mountpoint = sibling of the app dir, where Plex's library config
# points. Mirrors app/links.py DEFAULT_TARGET so the GUI and the boot-time
# mount agree on a fresh install.
$parentRoot = Split-Path -Parent $root
$mountPoint = "$parentRoot\media-mount"
$remote     = "DhakaFlixAll:"
$logFile    = "$root\rclone-startup.log"

# ── find rclone.exe / Plex exe (first existing candidate wins; mirrors
#    app/rclone.py detect_rclone + app/plexm.py detect_plex_exe) ────────────
$rclonePath = $null
foreach ($cand in @(
    "$root\rclone\rclone.exe",
    (Get-Command rclone.exe -ErrorAction SilentlyContinue).Source,
    "$env:LOCALAPPDATA\Microsoft\WinGet\Links\rclone.exe",
    "C:\Program Files\rclone\rclone.exe",
    "C:\ProgramData\chocolatey\bin\rclone.exe")) {
    if ($cand -and (Test-Path $cand)) { $rclonePath = $cand; break }
}
$plexExe = $null
foreach ($cand in @(
    "C:\Program Files\Plex\Plex Media Server\Plex Media Server.exe",
    "C:\Program Files (x86)\Plex\Plex Media Server\Plex Media Server.exe",
    "$env:LOCALAPPDATA\Programs\Plex\Plex Media Server\Plex Media Server.exe")) {
    if (Test-Path $cand) { $plexExe = $cand; break }
}

function Log { param([string]$msg) "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $msg" | Out-File -FilePath $logFile -Encoding UTF8 -Append }

# ── mount-links.json → active pairing (mirror of app/links.py) ──────────────
# The Links page in the GUI manages this registry. If the file is missing,
# unreadable, or malformed, fall back to the classic hardcoded pairing above —
# exactly like app/links.py load_links() seeds its defaults.
$linksPath = Join-Path $root "mount-links.json"
if (Test-Path $linksPath) {
    try {
        $reg   = Get-Content $linksPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $names = @($reg.links | ForEach-Object { "$($_.name)" })
        $want  = "$($reg.active)"
        if ($names -notcontains $want) { $want = $names[0] }
        foreach ($l in @($reg.links)) {
            if ("$($l.name)" -eq $want -and "$($l.remote)" -ne "" -and "$($l.target)" -ne "") {
                $remote     = "$($l.remote)"
                $mountPoint = "$($l.target)"
                Log "Active mount link: $want ($remote -> $mountPoint)"
                break
            }
        }
    } catch { Log "WARNING: mount-links.json unreadable ($($_.Exception.Message)) - using default pairing" }
}

# ── settings.json → rclone args (mirror of app/rclone.py build_mount_args) ──
$settings = @{
    vfs_cache_mode     = "minimal"
    dir_cache_time     = "72h"
    vfs_cache_max_size = "10G"
    vfs_cache_max_age  = "24h"
    buffer_size        = "16M"
    bwlimit            = "off"
    read_streams       = "4"
    read_ahead         = "256M"
}
# Values must match the option sets offered by the GUI (mirrors app/config.py).
# Anything else is ignored, so a hand-edited/corrupt settings.json cannot
# inject extra rclone arguments through a saved value.
$allowed = @{
    vfs_cache_mode     = @("minimal", "writes", "full", "off")
    dir_cache_time     = @("1h", "6h", "12h", "24h", "48h", "72h", "168h")
    vfs_cache_max_size = @("1G", "5G", "10G", "25G", "50G", "100G")
    vfs_cache_max_age  = @("1h", "6h", "12h", "24h", "48h", "72h")
    buffer_size        = @("8M", "16M", "32M", "64M", "128M", "256M")
    bwlimit            = @("off", "1M", "5M", "10M", "25M", "50M", "100M")
    read_streams       = @("0", "2", "4", "8")
    read_ahead         = @("0", "64M", "128M", "256M", "512M", "1G")
}
$settingsPath = Join-Path $root "settings.json"
if (Test-Path $settingsPath) {
    try {
        $disk = Get-Content $settingsPath -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($k in @("vfs_cache_mode", "dir_cache_time", "vfs_cache_max_size",
                         "vfs_cache_max_age", "buffer_size", "bwlimit", "read_streams", "read_ahead")) {
            $v = "$($disk.$k)"
            if ($null -eq $disk.$k -or $v -eq "") { continue }
            if ($allowed[$k] -notcontains $v) {
                Log "WARNING: ignoring invalid settings value ${k}=$v"
                continue
            }
            $settings[$k] = $v
        }
    } catch { Log "WARNING: settings.json unreadable ($($_.Exception.Message)) - using defaults" }
} else {
    Log "WARNING: settings.json missing - using defaults"
}

$rcloneArgs = @(
    "mount", $remote, $mountPoint,
    "--vfs-cache-mode",     $settings.vfs_cache_mode,
    "--dir-cache-time",     $settings.dir_cache_time,
    "--vfs-cache-max-size", $settings.vfs_cache_max_size,
    "--vfs-cache-max-age",  $settings.vfs_cache_max_age,
    "--no-check-certificate",
    # A network blip must never look like a deleted file (mirrors
    # app/rclone.py build_mount_args).
    "--low-level-retries",  "10",
    "--retries",            "5",
    # A stalled source must not hang a read for ~50 min (mirrors app/rclone.py).
    "--timeout",            $(if ($settings.io_timeout) { $settings.io_timeout } else { "60s" }),
    "--contimeout",         $(if ($settings.conn_timeout) { $settings.conn_timeout } else { "15s" }),
    "--log-level", "INFO",
    "--log-file",  "$root\rclone-mount.log",
    "--cache-dir", "$root\.rclone-cache",
    "--buffer-size", $settings.buffer_size
)
if ($settings.bwlimit -ne "off") { $rcloneArgs += @("--bwlimit", $settings.bwlimit) }
# Parallel chunk downloads (rclone 1.64+; an older rclone would refuse the
# whole mount over the unknown flag) + disk read-ahead (full cache only).
# Mirrors app/rclone.py read_tuning_args.
if ($settings.read_streams -ne "0") {
    $rv = "$(& $rclonePath version 2>$null | Select-Object -First 1)"
    if ($rv -match 'v(\d+)\.(\d+)' -and ([int]$matches[1] -gt 1 -or [int]$matches[2] -ge 64)) {
        $rcloneArgs += @("--vfs-read-chunk-streams", $settings.read_streams, "--vfs-read-chunk-size", "8M")
    }
}
if ($settings.read_ahead -ne "0" -and $settings.vfs_cache_mode -eq "full") {
    $rcloneArgs += @("--vfs-read-ahead", $settings.read_ahead)
}

# Defense-in-depth: quote any argument containing whitespace so even a
# hand-edited settings.json cannot add extra argv tokens to rclone. All
# legitimate values are space-free, so valid configs are unchanged.
$rcloneArgs = @($rcloneArgs | ForEach-Object {
    if ($_ -match '\s') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ }
})

Log "=== Autostart begin ==="

# Clean stale directory or stale reparse point.
# Data-safety rule: never delete recursively. An empty directory or a dead
# junction is removed directly; anything still holding files is renamed aside
# so every byte survives for manual recovery.
$mounted = $false
if (Test-Path $mountPoint) {
    $item = Get-Item $mountPoint -Force -ErrorAction SilentlyContinue
    if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
        $rcl = Get-Process rclone -ErrorAction SilentlyContinue
        if ($rcl) {
            Log "Mount already exists (rclone PID: $($rcl.Id))"
            $mounted = $true
        } else {
            Log "Stale reparse point, cleaning..."
            Remove-Item $mountPoint -Force
            if (Test-Path $mountPoint) {
                Log "FAILED: could not remove stale reparse point - aborting (nothing deleted)"
                exit 1
            }
        }
    } else {
        $children = @(Get-ChildItem $mountPoint -Force -ErrorAction SilentlyContinue)
        if ($children.Count -eq 0) {
            Log "Removing stale directory..."
            Remove-Item $mountPoint -Force
        } else {
            $staleName = "media-mount.stale-" + (Get-Date -Format 'yyyyMMdd-HHmmss')
            Log "Directory not empty ($($children.Count) items) - renaming aside to $staleName (no data deleted)"
            Rename-Item $mountPoint $staleName -Force
        }
        if (Test-Path $mountPoint) {
            Log "FAILED: could not clear stale mount-point directory - aborting"
            exit 1
        }
    }
}

# Start rclone if needed
if (-not $mounted) {
    Log "Starting rclone mount..."
    $proc = Start-Process -FilePath $rclonePath -ArgumentList ($rcloneArgs -join ' ') -WindowStyle Hidden -PassThru
    Log "rclone PID: $($proc.Id)"

    $waited = 0
    while ($waited -lt 60) {
        Start-Sleep 3
        $waited += 3
        $rcl = Get-Process rclone -ErrorAction SilentlyContinue
        if (-not $rcl) { Log "FAILED: rclone died at ${waited}s"; exit 1 }
        if (Test-Path $mountPoint) {
            $item = Get-Item $mountPoint -Force -ErrorAction SilentlyContinue
            if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
                $dirs = Get-ChildItem $mountPoint -ErrorAction SilentlyContinue
                if ($dirs.Count -gt 0) {
                    Log "Mount ready after ${waited}s ($($dirs.Count) items)"
                    $mounted = $true
                    break
                }
            }
        }
        Log "Waiting for mount (${waited}s)..."
    }
    if (-not $mounted) { Log "FAILED: mount not ready after 60s"; exit 1 }
}

# ── Plex, gated on the ISP actually being reachable ────────────────────────
# Booting straight into a scan while the upstream is still down is what let
# Plex read folders as empty (2026-10-22: 12,015 I/O errors in one day, and
# thousands of library records rebuilt). Wait for the SAME hosts rclone is
# about to mount from; if they never answer, still start Plex — it serves
# local content — but say so loudly, because streams to remote items will fail.
# Resolve every host the mount will actually talk to. The active remote is
# usually a UNION or COMBINE (DhakaFlixAll = DhakaFlix: DhakaFlix12:
# BDFlixNested: ...), which has NO `url` of its own — so a naive
# `config show <remote>` probe finds nothing, silently declares "up", and the
# whole gate never runs. Walk the tree instead.
function Get-RemoteHosts {
    param([string[]]$names)
    $hosts = @()
    $cfgJson = $null
    try { $cfgJson = (& $rclonePath config dump 2>$null) -join "`n" | ConvertFrom-Json } catch { return @() }
    if (-not $cfgJson) { return @() }

    $queue = New-Object System.Collections.Queue
    foreach ($n in $names) { if ($n) { $queue.Enqueue($n.Trim().TrimEnd(':')) } }
    $seen = @{}
    $guard = 0
    while ($queue.Count -gt 0 -and $guard -lt 64) {
        $guard++
        $name = $queue.Dequeue()
        if (-not $name -or $seen.ContainsKey($name)) { continue }
        $seen[$name] = $true
        $node = $cfgJson.$name
        if (-not $node) { continue }
        $u = "$($node.url)"
        if ($u -match '^https?://([^/:\s]+)') { $hosts += $Matches[1] }
        if ("$($node.type)" -eq 'ftp' -and "$($node.host)") { $hosts += "$($node.host)" }
        $up = "$($node.upstreams)"
        if ($up) {
            # "name: name: name:" or "key=name: key=name:"
            foreach ($tok in ($up -split '[:\s]+')) {
                $tok = $tok.Trim()
                if (-not $tok) { continue }
                if ($tok -match '=(.+)$') { $tok = $Matches[1] }
                if ($tok) { $queue.Enqueue($tok) }
            }
        }
    }
    return @($hosts | Sort-Object -Unique)
}

function Test-Isp([string]$remote) {
    $targets = @(Get-RemoteHosts -names @($remote))
    if ($targets.Count -eq 0) {
        Log "ISP gate: no http/ftp host found for ${remote} - not gating (local remote)"
        return $true
    }
    Log "ISP gate: probing $($targets.Count) host(s): $($targets -join ', ')"
    foreach ($t in $targets) {
        if (Test-Connection -ComputerName $t -Count 1 -Quiet -ErrorAction SilentlyContinue) {
            Log "ISP reachable: $t"
            return $true
        }
    }
    return $false
}

$ispUp = $false
for ($waited = 0; $waited -lt 180; $waited += 10) {
    if (Test-Isp $remote) { $ispUp = $true; break }
    Log "Waiting for the local ISP / remote hosts (${waited}s)..."
    Start-Sleep 10
}
if (-not $ispUp) { Log "WARNING: remote hosts still unreachable after 180s - starting Plex anyway, but remote playback will fail until the ISP is back" }

# Start Plex
$plex = Get-Process "Plex Media Server" -ErrorAction SilentlyContinue
if ($plex) {
    Log "Plex already running (PID: $($plex.Id))"
    # A running process does NOT mean a working server: on 2026-10-22 the
    # process stayed alive for ~17 h while its HTTP service had wedged, so the
    # dashboard and every client saw "Plex offline" with nothing actually down.
    $alive = $false
    for ($i = 0; $i -lt 3; $i++) {
        try {
            $r = Invoke-WebRequest -Uri "http://127.0.0.1:32400/identity" -TimeoutSec 5 -UseBasicParsing -ErrorAction Stop
            if ($r.StatusCode -eq 200) { $alive = $true; break }
        } catch { }
        Start-Sleep 3
    }
    if ($alive) {
        Log "Plex API healthy"
    } else {
        Log "WARNING: Plex process is up but its API is not answering - restarting it"
        Stop-Process -Id $plex.Id -Force -ErrorAction SilentlyContinue
        Start-Sleep 5
        Start-Process -FilePath $plexExe -WindowStyle Hidden | Out-Null
        $plex = $null                    # fall through to the wait loop below
    }
}
if (-not $plex) {
    Log "Starting Plex..."
    $p = Start-Process -FilePath $plexExe -WindowStyle Hidden -PassThru
    $ok = $false
    for ($i = 0; $i -lt 24; $i++) {          # up to ~120 s
        Start-Sleep 5
        if (-not (Get-Process "Plex Media Server" -ErrorAction SilentlyContinue)) {
            Log "FAILED: Plex exited during startup"
            break
        }
        try {
            $r = Invoke-WebRequest -Uri "http://127.0.0.1:32400/identity" -TimeoutSec 5 -UseBasicParsing -ErrorAction Stop
            if ($r.StatusCode -eq 200) { $ok = $true; break }
        } catch { }
    }
    if ($ok) { Log "Plex started and API is answering" }
    else { Log "WARNING: Plex process is up but the API has not answered yet (dashboard will keep retrying)" }
}
Log "=== Autostart complete ==="
exit 0
