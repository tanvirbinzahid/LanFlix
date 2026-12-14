<div align="center">

# 🎬 LANflix

**Turn your local ISP server into your own Plex media library.**<br>
HTTP (h5ai) and FTP servers, mounted as one folder, kept healthy, served by Plex.

![Windows](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6?logo=windows&logoColor=white)
![Ubuntu](https://img.shields.io/badge/Ubuntu-CLI-E95420?logo=ubuntu&logoColor=white)
![Android](https://img.shields.io/badge/Android-root%20%2B%20Termux-3DDC84?logo=android&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![Qt](https://img.shields.io/badge/PySide6-6.11-41CD52?logo=qt&logoColor=white)
![rclone](https://img.shields.io/badge/rclone-mount-3F79AD)
![Plex](https://img.shields.io/badge/Plex-Media%20Server-E5A00D?logo=plex&logoColor=black)

<img src="docs/images/overview.png" alt="LANflix overview dashboard" width="860">

</div>

## What it does

Many ISPs run free local media servers (the "FTP servers", e.g. DhakaFlix).
LANflix mounts them as **one local folder** with rclone, points **Plex Media Server** at
it, and keeps the whole pipeline running from a tray app, so you get Plex apps, posters,
watch history and streaming to your TV and phone, from servers that are just file listings.

| | |
|---|---|
| 🌐 **HTTP & FTP servers** | Add an h5ai/HTTP index or an FTP server (anonymous, login, FTPS) from the UI; tested before saving |
| 🔗 **Mount links** | Mount one server, or an rclone union of several, as a folder; switch from the UI |
| 🩺 **Health pipeline** | Remote → rclone → mount → Plex → streaming, with a plain-language verdict |
| 🛠️ **Self-healing** | Remounts a dropped mount automatically; refuses to start Plex on a broken mount |
| 🛡️ **Library safety** | Keeps Plex's *empty trash* off so an outage can never wipe library records |
| 📚 **Libraries** | Add, edit, rescan Plex libraries and open them in Plex Web |
| 🧙 **First-run wizard** | Detects rclone, remotes and Plex; picks a safe mount folder |
| 📜 **Logs** | rclone, Plex and event logs with filters, pause and copy |

<p align="center">
  <img src="docs/images/links.png" alt="Mount links page" width="49%">
  <img src="docs/images/add-server.png" alt="Add an FTP or HTTP server" width="49%">
</p>
<sub>Screenshots are rendered by the test harness with demo data.</sub>

## Install

1. Download **`LANflix-Setup-<version>.exe`** from **Releases** and run it. No admin rights needed.
   - It installs to `%LOCALAPPDATA%\Programs\LANflix` with Python, Qt and rclone bundled.
   - If [WinFsp](https://winfsp.dev/) (needed for rclone mounts) is missing, it offers to install it.
   - Optional: start with Windows, desktop shortcut.
2. The first-run wizard finds your rclone remotes and Plex and picks a safe mount folder.
3. Point your Plex libraries at that folder.

You need [Plex Media Server](https://www.plex.tv/media-server-downloads/) and a reachable
ISP server: add it on the **Links** page with **+ Add server** (HTTP or FTP).
Uninstall from *Settings → Apps*; your `settings.json` and mount links are kept.

## Linux (CLI + terminal dashboard)

Everything the Windows app does, from a terminal. Ubuntu/Debian 22.04+ (x86-64, ARM64, ARMv7).
One installer pulls **rclone, FUSE and Plex Media Server** for you:

```bash
git clone https://github.com/tanvirbinzahid/LanFlix.git && cd LanFlix
sudo ./install-linux.sh                 # rclone + fuse3 + Plex (verified download) + `lanflix`
lanflix setup                           # wizard: server (HTTP/FTP) → mount folder → Plex
lanflix service install --enable        # mount + auto-heal + Plex watchdog, survives reboots
lanflix dashboard                       # live dashboard (below); heals by itself when no watcher runs
```

### Terminal dashboard

Seven screens - number keys `1`-`7`, `Tab`, or `←`/`→`; on a phone just **tap** a tab or a row
(tap a selected row again to open it). `:` (or `Enter` on Overview) opens the **actions menu**,
`?` shows every key for the screen you are on. Every change asks first.

![Overview](docs/screenshots/dashboard-overview.png)

| Screen | What you can do |
|---|---|
| **1 Overview** | mount, Plex, now playing (buffered ahead), system pressure, disk errors, events |
| **2 Services** | everything LANflix runs - watcher, rclone mount, Plex, read-ahead (+ the phone's guard, Wi-Fi watch and SSH on Android) - with uptime and pid; **restart / start / stop** any part, open its log |
| **3 Sources** | the servers inside the mount: test (one or all, with the reason a server fails), add, edit, delete, take in/out of the mount, remount |
| **4 Browse** | walk the mount (or one server); turn a folder into a Plex library (`n`) or add it to one (`A`) |
| **5 Plex** | libraries: scan, add, rename, add/remove folders, delete |
| **6 Links** | which remote is mounted where: add, edit, activate, delete |
| **7 Logs** | rclone · Plex · LANflix events · watcher |

| Actions menu (`:`) | Services |
|---|---|
| ![Actions menu](docs/screenshots/dashboard-menu.png) | ![Services](docs/screenshots/dashboard-services.png) |
| **Sources** (each server tested) | **Browse** |
| ![Sources](docs/screenshots/dashboard-sources.png) | ![Browse](docs/screenshots/dashboard-browse.png) |

<details><summary>On a phone held upright (54 columns) and the Plex screen</summary>

![Phone width](docs/screenshots/dashboard-overview-phone.png) ![Plex](docs/screenshots/dashboard-plex.png)
</details>

**Auto-heal and auto-restart** - nobody has to be at the keyboard:

- **Mount**: a dead mount is remounted; a jammed one (rclone stopped answering) is released and
  remounted. After 3 quick tries it keeps trying **every 30 min** instead of giving up, so it
  follows a source server that comes back hours later. A mount you stop on purpose stays down.
  A smaller jam - 100+ reads unanswered for 5 min while folders still list (films won't start,
  other streams may still play) - is reset as soon as nobody is watching (at most every 30 min;
  `LANFLIX_STUCK_WAITING` changes the 100).
- **Plex**: restarted when its API goes silent, started again when it crashes (with backoff),
  never restarted for being merely busy.
- **Watcher** (`lanflix watch`): an error in one check is logged and skipped; it is restarted by
  its keep-alive if it **exits or hangs** (no heartbeat for 5 min - `lanflix-svc`, or systemd's
  watchdog). On Android the root guard brings the keep-alive back too.
- **Dashboard**: heals by itself whenever no watcher is running (header: `AUTO-HEAL`) and hands
  over when one starts (`watcher heals`); `--heal` / `--no-heal` force it. A drawing error is
  logged to `dashboard-errors.log` and the screen carries on.

| | |
|---|---|
| `status` · `health` · `doctor` | overview, mount verdict, environment check |
| `server add http\|ftp` · `server edit\|remove\|test` · `server include\|exclude NAME` | sources; include/exclude changes which servers the mounted union merges (remount to apply) |
| `link add\|use\|edit\|remove` | which remote is mounted where |
| `mount` · `unmount` · `remount` | with the same safety rules as Windows |
| `plex start\|stop\|restart\|libraries\|scan\|add\|edit\|remove\|open\|trash` | Plex control and library management |
| `settings set\|preset` · `quicklinks` · `logs -f` | settings, shortcuts, rclone/Plex/event logs |
| `watch` · `service` · `lanflix-svc` | background self-healing (systemd, or the bundled supervisor without it): remounts a dead mount, restarts a crashed or hung Plex (never a merely busy one), says what Plex is busy with, keeps Plex's scan settings network-friendly, resumes an interrupted artwork refresh, and restarts itself if it dies |
| `lanflix-guard status` (Android) | root guard outside Termux: SSH, netwatch and LANflix come back when Android kills Termux for memory |
| `schedule set daily 06:00` · `schedule set weekly sun,wed 04:30` · `schedule off` | restart the mount and Plex on a timetable (`--what all\|plex\|mount`; `--wait 0..240` min for viewers, then that day is skipped). The mount restart also frees reads stuck on it. Dashboard: Services screen `t`, or the actions menu |
| `streams` | what Plex is playing and how far ahead the cache is (play-aware prefetch in `watch`: reads ahead of the viewer, follows seeks, warms the next episode; rclone pulls with parallel chunk streams) |
| `plex tune [--apply]` · `plex refresh --metadata` | network-friendly Plex settings · full artwork refresh that survives restarts and gives way to playback (`--pause`, `--cancel`) |

`lanflix --help` lists everything. Without systemd (containers, chroots) use
`lanflix-svc start|stop|status|logs` instead of `lanflix service`.

## Android (rooted phone → 24/7 Plex server)

An old phone makes a silent, low-power Plex server. Needs **root (Magisk)**, an ARM64 phone and
[Termux](https://f-droid.org/packages/com.termux/) (+ [Termux:Boot](https://f-droid.org/packages/com.termux.boot/)
for autostart). LANflix runs in an Ubuntu chroot next to Android, so Plex and rclone are the normal Linux builds.

```bash
pkg update && pkg install git            # in Termux (first time: refresh package lists)
git clone https://github.com/tanvirbinzahid/LanFlix.git
bash LanFlix/android/setup-android.sh    # Ubuntu chroot + git + rclone + FUSE + Plex + lanflix, all automatic
~/lanflix setup                          # pick server + folder (use /srv/media-mount)
~/lanflix-service start                  # mount + auto-heal + Plex, in the background
~/lanflix dashboard
```

**Full walkthrough: [docs/ANDROID.md](docs/ANDROID.md)**: from installing Termux, to getting
into Ubuntu, to every CLI command, updating and troubleshooting.

| Termux command | |
|---|---|
| `~/lanflix <cmd>` | any `lanflix` command inside Ubuntu (`~/lanflix dashboard`, `~/lanflix status` …) |
| `~/ubuntu-shell` | a root shell inside Ubuntu (shows the commands; type `lanflix …`, `exit` to leave) |
| `~/lanflix-service start\|stop\|restart\|status\|logs` | the background service (holds a wakelock) |
| `~/lanflix-update [--check]` | update LANflix from GitHub (re-runs setup, keeps settings and Plex data) |

Tips: exclude Termux from battery optimisation, open Termux:Boot once so the boot hook runs,
and give the phone a fixed IP on your router.

## Signing in — what logs in where

| What | How you get in |
|---|---|
| **LANflix** | No account. On Linux it runs as your user (`lanflix …`); on Android as root inside the chroot (`~/lanflix …`). |
| **The phone, remotely** | SSH into Termux: `ssh -p 8022 <user>@<phone-ip>` (key login: put your public key in `~/.ssh/authorized_keys` in Termux; `whoami` shows the user). Then `~/ubuntu-shell` or `~/lanflix …`. |
| **Plex server** | Open `http://<server-ip>:32400/web` once and **sign in with your Plex account** — this “claims” the server. After that every Plex app (TV, phone, browser) on your account sees it automatically; no extra login. |
| **ISP media servers** | HTTP servers need nothing. FTP servers with a login: `lanflix server add ftp NAME ADDRESS --user U` asks for the password (stored obscured by rclone, never in plain text). |
| **Plex API for the CLI** | Automatic: read from Plex's own token file. Override with `LANFLIX_PLEX_TOKEN`. |

### Moving an existing Windows Plex to Linux / Android

Keeps libraries, posters, watch history and the server's identity (no new sign-in), so stop the Windows server for good:

```powershell
python tools\plex-migrate-windows.py --out E:\plexmig --src-root "M:\PLEX\media-mount" --dst-root /srv/media-mount
```

Then copy `Metadata/`, `Media/` and the `--out` folder into
`/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/`, **delete any `Preferences.json` there**
(newer Plex prefers it over `Preferences.xml`, so a fresh one would replace your server identity), `chown -R plex:plex` it,
and start Plex (`lanflix plex start`). Library folders on other Windows drives (e.g. `E:\`) are left as they are.

## Develop

```powershell
git clone https://github.com/tanvirbinzahid/LanFlix.git
cd LanFlix
uv venv .venv; uv sync --group dev          # pytest + ruff
uv pip install PySide6==6.11.1                # GUI runtime (the release bundles its own)
.venv\Scripts\python -m pytest -q             # unit tests + offscreen GUI harness
```

Open the folder in **VS Code**: tasks for test / lint / deploy and a *safe dev mode*
launcher (real UI, never touches your mount or Plex) are ready to go.

📖 [Developer guide](docs/DEVELOPMENT.md) · 📏 [Contributing rules](CONTRIBUTING.md) · 🏗️ [Release plan](docs/release-plan.md)

<details>
<summary><b>Project layout</b></summary>

```
app/            Python backend (rclone, Plex API, servers, health, settings) + Qt bridge
app/qml/        the UI: one file per page, shared components
app/cli*.py     `lanflix` command line; tui.py dashboard; engine.py auto-heal (no Qt)
app/posix.py    Linux versions of the process/system helpers
install-linux.sh   Linux installer (rclone, FUSE, Plex, lanflix); scripts/lanflix-svc.sh no-systemd service
android/        rooted-phone setup: Ubuntu chroot + Termux commands + boot hook
tools/plex-migrate-windows.py  move a Windows Plex install to Linux/Android
tests/          pytest unit tests + offscreen GUI selftest (0 QML warnings gate)
tests/linux/    Docker end-to-end test of the CLI (HTTP, FTP, FUSE, fake Plex)
deploy.ps1      copy code to the live install (dry run by default, backs up)
build-release.ps1  build the distributable folder + zip
tools/build-installer.ps1  build LANflix-Setup-<ver>.exe (Inno Setup)
```
</details>
