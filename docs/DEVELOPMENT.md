# LANflix: developer guide

A Windows desktop controller for a home media setup:

- mounts remote media servers (rclone, `http`/h5ai remotes) as a local folder,
  `M:\PLEX\media-mount`;
- runs and watches **Plex Media Server**, which scans that folder;
- shows health, logs, libraries and mount links in a Qt Quick (QML) window
  with a tray icon, and repairs a dropped mount automatically.

Python 3.13 + PySide6 6.11.1 (bundled, not installed from PyPI).

## Folders on this machine

| Folder | What it is | Edit it? |
|---|---|---|
| `M:\PLEX\LANflix-dev` | **this repo**: the only place code is edited | yes |
| `M:\PLEX\LANflix-Portable` | the live install that actually runs (with its own Python, rclone, settings, logs) | no: updated by `deploy.ps1` |
| `M:\PLEX\_Project` | the old dev tree, kept for reference | no |
| `M:\PLEX\Plex Media Server`, `M:\PLEX\Backups` | Plex's database and its backups | **never touch** |

## First-time setup

1. Install **VS Code**, open this folder (`File > Open Folder`), accept the
   recommended extensions (Python, Pylance, Ruff, Qt QML, PowerShell).
2. Create the dev environment (pytest + ruff only, ~20 MB):

   ```powershell
   uv venv .venv --python C:\ProgramData\miniconda3\python.exe
   uv sync --group dev
   ```

3. `pyside6_deps\` must exist. It is a junction to the live install's copy:

   ```powershell
   cmd /c mklink /J pyside6_deps ..\LANflix-Portable\pyside6_deps
   ```

## Everyday workflow

| I want to... | In VS Code | From a terminal |
|---|---|---|
| run the fast unit tests | `Terminal > Run Task > Test: unit (fast)` | `.venv\Scripts\python -m pytest -q --ignore=tests\test_selftest.py` |
| run everything incl. the GUI harness (~30 s) | `Ctrl+Shift+P > Run Test Task` | `.venv\Scripts\python -m pytest -q` |
| see the UI without touching the real mount/Plex | Run and Debug > **Run LANflix UI from repo (safe dev mode)** | |
| step through the GUI harness with breakpoints | Run and Debug > **Selftest (offscreen, debuggable)** | |
| lint | `Run Task > Lint (ruff)` | `.venv\Scripts\ruff check .` |
| see what a deploy would change | `Run Task > Deploy: dry run` | `.\deploy.ps1` |
| build the installer (needs [Inno Setup](https://jrsoftware.org/isdl.php)) | | `powershell -File tools\build-installer.ps1` → `build\installer\` |
| ship to the live install | `Run Task > Deploy: apply + restart GUI` (runs all tests first) | `.\deploy.ps1 -Apply -Restart` |

`deploy.ps1` copies only code (`app\`, `app\qml\`, launcher scripts), backs up
every file it replaces into `LANflix-Portable\.deploy-backups\`, and never
touches `settings.json`, `mount-links.json`, logs, rclone or Plex.

Safe dev mode (`PLEXCTRL_SELFTEST=1`) means: no mount/Plex start/stop, no
writes to the registry, settings go to `.selftest\dev-settings.json`. Status
shown is still read live, read-only.

## How the code is organised

```
plex-controller.pyw      entry shim -> app.main.run()
app/main.py              QApplication, loads app/qml/Main.qml, single-instance mutex
app/bridge.py            QmlBackend: everything QML can call (slots) or hear (signals),
                         the poll loop, auto-heal, Plex watchdog
app/rclone.py            mount lifecycle + health probe
app/plexm.py             Plex lifecycle + its local HTTP API (libraries, scans)
app/links.py             mount-link registry (mount-links.json) + target safety rules
app/config.py            settings.json load/save + validation
app/health.py            6-state pipeline health model
app/util.py              processes, PowerShell, log tailing, system stats
app/setup.py, fetch.py   first-run wizard probes, verified rclone download
app/qml/*.qml            pages (Overview, Libraries, Links, Logs, Settings, Setup) + components
tests/                   pytest unit tests + selftest.py (offscreen GUI harness)
launch-controller.vbs    boot chain: start-rclone-mount.ps1 -> run.bat -> run-watchdog.ps1 -> GUI
build-release.ps1        builds the distributable zip into M:\PLEX\For Release
```

Data flow: a background thread polls status every `poll_interval` seconds and
emits it to QML as a JSON string; QML only renders and calls slots. Slow work
(rclone, disk, HTTP) belongs off the UI thread, answering through a signal
(`requestAsync` / `asyncResult`); a few older slots still run inline.

## Where to look when...

- **the app won't start**: `LANflix-Portable\gui-debug.log` (must end with
  `QML warnings: 0` / `Window shown`), then `crash-stack.log`, `run-watchdog.log`.
- **the mount is empty**: `rclone-startup.log`, `rclone-mount.log` (tail only, it is >1 GB),
  and the Links page (which link is active).
- **Plex shows items as unavailable**: the mount was missing folders during a scan;
  fix the mount, then rescan the library. Never empty trash while that is true.

Rules and known traps: see [`CONTRIBUTING.md`](../CONTRIBUTING.md). Long-form history: `CLAUDE.md`.
