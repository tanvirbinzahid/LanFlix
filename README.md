<div align="center">

# 🎬 LANflix

**Turn LAN media servers into a self-healing Plex library on Windows.**

![Windows](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6?logo=windows&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![Qt](https://img.shields.io/badge/PySide6-6.11-41CD52?logo=qt&logoColor=white)
![rclone](https://img.shields.io/badge/rclone-mount-3F79AD)
![Plex](https://img.shields.io/badge/Plex-Media%20Server-E5A00D?logo=plex&logoColor=black)

<img src="docs/images/overview.png" alt="LANflix overview dashboard" width="860">

</div>

## What it does

LANflix mounts HTTP/h5ai media servers on your local network (ISP "FTP" servers such
as DhakaFlix) as **one local folder** with rclone, keeps **Plex Media Server** pointed at
it, and watches the whole pipeline from a tray app.

| | |
|---|---|
| 🔗 **Mount links** | Combine several servers into one folder; switch or add sources from the UI |
| 🩺 **Health pipeline** | Remote → rclone → mount → Plex → streaming, with a plain-language verdict |
| 🛠️ **Self-healing** | Remounts a dropped mount automatically; refuses to start Plex on a broken mount |
| 🛡️ **Library safety** | Keeps Plex's *empty trash* off so an outage can never wipe library records |
| 📚 **Libraries** | Add, edit, rescan Plex libraries and open them in Plex Web |
| 🧙 **First-run wizard** | Detects rclone, remotes and Plex; picks a safe mount folder |
| 📜 **Logs** | rclone, Plex and event logs with filters, pause and copy |

<p align="center">
  <img src="docs/images/links.png" alt="Mount links page" width="49%">
  <img src="docs/images/setup.png" alt="First-run wizard" width="49%">
</p>
<sub>Screenshots are rendered by the test harness with demo data.</sub>

## Install

1. Download **`LANflix-Setup-<version>.exe`** from **Releases** and run it. No admin rights needed.
   - It installs to `%LOCALAPPDATA%\Programs\LANflix` with Python, Qt and rclone bundled.
   - If [WinFsp](https://winfsp.dev/) (needed for rclone mounts) is missing, it offers to install it.
   - Optional: start with Windows, desktop shortcut.
2. The first-run wizard finds your rclone remotes and Plex and picks a safe mount folder.
3. Point your Plex libraries at that folder.

You need [Plex Media Server](https://www.plex.tv/media-server-downloads/) and at least one
rclone remote, e.g. `rclone config create MyServer http url=http://<server>/ vendor=h5ai`.
Uninstall from *Settings → Apps*; your `settings.json` and mount links are kept.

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
app/            Python backend (rclone, Plex API, health, settings) + Qt bridge
app/qml/        the UI: one file per page, shared components
tests/          pytest unit tests + offscreen GUI selftest (0 QML warnings gate)
deploy.ps1      copy code to the live install (dry run by default, backs up)
build-release.ps1  build the distributable folder + zip
tools/build-installer.ps1  build LANflix-Setup-<ver>.exe (Inno Setup)
```
</details>
