<div align="center">

# 🎬 LANflix

**Turn your local ISP server into your own Plex media library.**<br>
HTTP (h5ai) and FTP servers, mounted as one folder, kept healthy, served by Plex.

![Windows](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6?logo=windows&logoColor=white)
![Ubuntu](https://img.shields.io/badge/Ubuntu-CLI-E95420?logo=ubuntu&logoColor=white)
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

## Linux (CLI)

No GUI yet; the `lanflix` command does the same job on Ubuntu (tested on 22.04, Python 3.10+, no pip packages).

```bash
sudo apt install fuse3 && curl https://rclone.org/install.sh | sudo bash   # current rclone; apt's is too old
git clone https://github.com/tanvirbinzahid/LanFlix.git && cd LanFlix
./lanflix doctor                                        # checks rclone, FUSE, Plex
./lanflix server add http Flix14 http://172.16.50.14/DHAKA-FLIX-14/
./lanflix server add ftp Circle ftp://10.16.100.244/ --user me   # password is prompted
./lanflix link add flix Flix14: ~/media-mount            # first link becomes active
./lanflix mount --allow-other && ./lanflix status
./lanflix service install --enable --allow-other         # keep it mounted (systemd --user)
```

Plex runs as user `plex`, so enable `user_allow_other` in `/etc/fuse.conf` and use
`--allow-other`. Settings live in `~/.config/lanflix`. `./lanflix --help` lists everything.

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
app/cli.py      `lanflix` command line (Linux; stdlib only)
tests/          pytest unit tests + offscreen GUI selftest (0 QML warnings gate)
tests/linux/    Docker end-to-end test of the CLI (HTTP, FTP, FUSE, fake Plex)
deploy.ps1      copy code to the live install (dry run by default, backs up)
build-release.ps1  build the distributable folder + zip
tools/build-installer.ps1  build LANflix-Setup-<ver>.exe (Inno Setup)
```
</details>
