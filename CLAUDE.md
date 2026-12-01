# CLAUDE.md — LANflix controller (M:\PLEX)

## Project Overview
LANflix (v2.1.0): PySide6/QML desktop GUI that manages:
- **rclone mount** of the ACTIVE mount link (default `DhakaFlixAll:` →
  `M:\PLEX\media-mount`; registry in `mount-links.json`, Links page)
- **Plex Media Server** lifecycle (start/stop/restart/library scans + library
  add/edit/remove via local HTTP API)
- Pipeline health (6-state model), self-healing, log troubleshooting,
  library overview, system gauges, event notifications, 9-param settings

GPU-rendered Qt Quick UI (Aurora dark-glass theme: indigo/violet). The old
single-file monolith is gone: entry shim `plex-controller.pyw` → `app/` package
+ `app/qml/*.qml` loaded as real files by URL. No build step.

## Hard Constraints (violating any = broken app)

1. **PySide6 import order** — `sys.path.insert(0, <ROOT>/pyside6_deps)` MUST
   precede every PySide6 import. Done at the top of `plex-controller.pyw`,
   `app/main.py`, and `tests/selftest.py`. Bundled PySide6 **6.11.1**; never
   site-packages.
2. **All subprocess calls** use `creationflags=subprocess.CREATE_NO_WINDOW`.
   No console popups ever.
3. **Safety invariant**: `PlexManager.start()`/`restart()` REFUSE if
   `RcloneManager.mount_healthy()` is False. Never weaken this.
4. **Signal marshalling**: In this PySide6 build, `Signal(object)`/`Signal(dict)`
   DO NOT deliver dicts across the QML boundary (handler fires but data arrives
   empty). ALL structured signals must be `Signal(str)` emitting
   `json.dumps(...)`; QML side does guarded `JSON.parse(data)`.
5. **Unicode in embedded strings**: if QML ever moves back INSIDE a Python
   `"""..."""` string, emoji must be written `\\uD83C\\uDFAC` (double
   backslash). Standalone `.qml` files (the current layout) use literal
   unicode (✓ ↗ — · 🎬) — do NOT double-escape there.
6. **QQC2 Slider/ComboBox**: no custom MouseAreas inside Slider
   background/handle — they swallow native click/drag.
7. **QML must load with 0 warnings.** Startup logs to `M:\PLEX\gui-debug.log`;
   selftest asserts "no QML errors".
8. **Window visibility**: VBS startup chain passes SW_HIDE; `app/main.py`
   explicitly does `win.show(); win.raise_(); win.requestActivate()`. Keep this.
9. **Single instance**: `app/main.py` holds mutex `Local\LANflixController`;
   a second copy exits (code 2) BEFORE creating QApplication (skipped under
   selftest env). The mutex read is only trusted when it is fresh: the code
   calls `SetLastError(0)` immediately before `CreateMutexW` — a successful
   CreateMutexW does NOT clear a stale last-error, and the old bare
   `GetLastError() == 183` check false-positived after real crashes, making
   the watchdog's restart exit as "second instance" and leaving production
   dead until reboot (see Known Past Bugs #7).
10. Runtime env: `QT_QUICK_BACKEND=opengl` (NOT rhi/d3d11 — the RHI backend
    was the qwindows.dll crash source; `QSG_RHI_BACKEND` is deliberately
    unset), `QT_QUICK_CONTROLS_STYLE=Basic`.

## Architecture

```
Boot: launch-controller.vbs → start-rclone-mount.ps1 (mount gate ≤60s)
      → run.bat → run-watchdog.ps1 → pythonw <install>\plex-controller.pyw
      → app.main.run()   (live install: M:\PLEX\LANflix-Portable)

app/main.py     entry: QApplication, engine.load(app/qml/Main.qml),
                forced show, single-instance mutex, os._exit hard-exit paths.
                Installs app/crashlog.py BEFORE any Qt import (crashes during
                Qt init then captured too); gated off under SELFTEST
app/crashlog.py VEH crash-stack logger → <ROOT>/crash-stack.log: on any fatal
                C*-class exception walks the stack via
                ntdll!RtlCaptureStackBackTrace and logs module+offset per
                frame, then continues the crash (watchdog still relaunches).
                A VEH callback takes ONE arg (PEXCEPTION_POINTERS) — a
                3-arg CFUNCTYPE reads garbage and re-enters forever; a
                re-entrancy guard wraps the body. install() reports why it
                failed in LAST_ERROR (it shipped silently broken once)
app/config.py   ROOT (= __file__ parent.parent), settings load/save,
                cache presets (low_storage / balanced / streaming)
app/rclone.py   RcloneManager: mount lifecycle, mount_healthy() probe
                (reparse check + timed listing under lock+TTL).
                Active pairing resolved at CALL TIME via links.active_*;
                mount_processes() matches ANY registry remote (so stop()
                still finds the previous link's rclone after a switch);
                live_mounts() + parse_mount_cmdline() read the ACTUAL
                mounts off running rclone cmdlines (TTL-cached);
                remote_info() = non-secret remote details for the Links
                SOURCES card (whitelist type/url/host/vendor parsed from
                `rclone config show`; credentials dropped at parse time)
app/links.py    mount-link registry (mount-links.json): {active, links:[{name,
                remote,target}]}, validation regexes, atomic save, in-memory
                seed with the classic pairing when file missing/corrupt;
                SELFTEST suppresses disk writes
app/plexm.py    PlexManager: lifecycle + local API (libraries incl. paths/
                scannedAt from /library/sections XML; add/update/remove
                sections via official endpoints — update PUTs the FULL
                replacement config, agents cached 600 s), token read-only.
                LIBRARY SAFETY: preferences()/trash_risk()/protect_trash()
                read the SAFETY_PREFS allow-list (autoEmptyTrash, the two
                scan triggers) and can turn OFF autoEmptyTrash — the ONLY
                Plex preference this app ever writes. trash_risk() returns
                known=False when unreadable; NEVER report that as safe
app/setup.py    first-run read-only probes: probe_all() → 6 rows (python/
                rclone/remote/mount/plex/config) built on the existing
                detection chains; a failing probe degrades to an honest ERROR
                row (never a fake tick); hermetic fixture under SELFTEST
app/fetch.py    in-app rclone download (release-plan §3, owner decision
                2026-10-19): version.txt → v<ver>/SHA256SUMS, streams while
                hashing, DISCARDS on mismatch, extracts only rclone.exe (never
                extractall), re-verifies via `rclone version`. Explicit button
                only; selftest never calls it. Pure stdlib.
app/health.py   6-state classifier ok/degraded/slow/reconnecting/disconnected/
                unknown + explain() (title/why/actions) + diagnostics()
app/stats.py    HistoryStore deques (cpu/ram/disk/mount)
app/util.py     CREATE_NO_WINDOW, seek-based tail_lines, 3-tier process
                validation (named / cmdline-substring / ExecutablePath exact),
                list_drives() (GetLogicalDrives/GetDriveTypeW for the wizard),
                dir_is_empty() (mount-target guard)
app/tray.py     TrayController icon/menu
app/bridge.py   QmlBackend(QObject): Signal(str)+JSON ×14, poll worker thread,
                edge-triggered notifications, auto-heal engine
                (cooldown 120 s, max 3 attempts, stable-reset 600 s;
                 slow/degraded never trigger restarts; Plex NEVER auto-restarted);
                trash guard (_trash_guard, waits ≤180 s for Plex then turns off
                autoEmptyTrash once; opt-out via settings plex_trash_guard)
app/qml/        Main.qml (window, nav rail OVERVIEW=0 LIBRARY=1 LINKS=2
                LOGS=3 SYSTEM=4, page Loaders, pull-on-completed payloads)
                pages: OverviewPage (banner-first verdict + 5-stage pipeline
                REMOTE→RCLONE→MOUNT→PLEX→STREAMING with flow connectors;
                requestPage(3) = Logs)
                LibrariesPage (real per-library paths/mount-dot/scan-age,
                search, ↗ Plex Web, scan-on-click, + Add Library dialog,
                per-card ✎ edit / ✕ remove with confirm)
                LinksPage (REMOTE SOURCES card — every configured rclone
                remote with type chip + endpoint url + MOUNTED dot, pulled
                via backend.remoteSources() on page-visible, "Use in Link"
                prefills the add-link dialog; LIVE MOUNTS card — actual
                running mounts with remote→target+pid, matched to registry
                names; registry rows with separate ACTIVE + MOUNTED NOW
                chips, ACTIVATE = save registry + rclone restart, add/edit
                dialog mirroring links.py validation, remote chips from
                rcloneRemotes; active link cannot be removed)
                LogsPage (RCLONE/PLEX/EVENT tabs, text filter, severity chips
                ALL/WARN+/ERR, LIVE/PAUSE freeze, COPY visible, autoscroll)
                SettingsPage (9 params + preset cards)
                SetupPage (first-run WIZARD, release-plan §5: 6 steps —
                WELCOME (two doors) → SYSTEM CHECK → RCLONE (detect or
                hash-verified download) → REMOTE SOURCE (chips +
                checkRemote) → MOUNT FOLDER (drive suggestions,
                checkTargetFolder guard) → REVIEW. Owns its own probe fetch
                and step state; rows come ONLY from real probe JSON, a failed
                probe shows failure text, never a fake tick. Save goes through
                saveMountLinks/saveSettings. first_run_done gate in Main.qml
                Component.onCompleted; nav rail + pages hidden while showing)
                components: Card, GlowButton, StatusPill, HealthStrip,
                Sparkline, ToastHost, WizardStepHeader, WizardField

DEV MODE (hidden gesture, ships in the release build): 5 quick clicks on the
                "v<ver>" text in the nav rail toggles a floating dev panel
                (Replay first-run wizard · Jump to page · Force-probe). Also
                `--dev` argv or PLEXCTRL_DEV=1. replaySetup() remembers the
                prior first_run_done so re-entering the wizard never clobbers
                the user's state. Panel objectName: "devPanel".
```

Theme tokens are defined once on the Theme object exposed as context property
`T` (bg/bgElevated/bgHover/bgActive/glass*, border*, fg*/accent/success/
warning/danger/purple (+Dim variants)). Never hardcode sizes/colors in QML.

## Data Flow (polling)
`QTimer(poll_interval)` → skip-if-busy → daemon `_poll_worker`
→ status aggregation (tasklist + CIM + Plex API, TTL-cached)
→ `statusChanged.emit(json.dumps(...))` → queued → QML parses → bindings.
Poll loop also feeds history, logs, and fires EDGE-triggered notifications +
auto-heal (disconnected only, not while user-intent stop or action busy).

## Settings Schema (settings.json — PROTECTED, save only via
backend.save_settings)

`config.DEFAULTS` is the authoritative key list (currently **19 keys**).
The 9 tuning values the Settings page exposes:
```json
{"poll_interval": 2.5, "mount_ttl": 10, "dir_cache_time": "24h",
 "vfs_cache_mode": "minimal", "vfs_cache_max_size": "5G",
 "vfs_cache_max_age": "24h", "bwlimit": "off", "mount_retries": 3,
 "buffer_size": "256M"}
```
Plus the auto-detection overrides (`rclone_exe`, `plex_exe`,
`plex_base_url` — empty string means "keep detecting"), the UI prefs
(`notifications`, `notify_mount`, `notify_plex`, `close_to_tray`),
`auto_heal`, the `links` mirror, and `first_run_done`.

## Files in M:\PLEX
| File | Role |
|---|---|
| `plex-controller.pyw` | thin entry shim (path setup + run) |
| `app/`, `app/qml/` | THE app (backend package + QML files) |
| `tests/selftest.py` | offscreen harness: unit checks + fixture-driven UI scenarios + screenshots → `.selftest/` |
| `build-release.ps1` §5 | smoke-tests the staged tree under PLEXCTRL_SELFTEST (no mutex clash, no lifecycle side effects) and gates on the gui-debug.log lines |
| `launch-controller.vbs` | Startup chain: PS1 mount (wait) → pythonw GUI. Position-independent; FINDS pythonw (runtime\python → miniconda → Python installs) |
| `start-rclone-mount.ps1` | Hidden rclone mount + Plex start (reads the active link from mount-links.json, falls back to the classic pairing; detects rclone/plex exes) |
| `build-release.ps1` | Reproducible dist builder → `M:\PLEX\For Release\LANflix\` (folder with `LANflix.exe`) + `LANflix-<ver>-win64.zip`. Prunes pyside6_deps (1.3 GB → 107 MB; live binding closure = QtCore/QtGui/QtWidgets/QtQml/QtQuick/QtNetwork/QtOpenGL .pyd — Network+OpenGL are bound-deps of the Qml/Quick bindings, not app imports) and smoke-tests the staged tree under PLEXCTRL_SELFTEST. No downloads |
| `tools/LANflixLauncher.cs` | C# GUI-subsystem stub compiled by the in-box `csc.exe` into `LANflix.exe` (6 KB bare, ~25 KB with the icon resource); hands off to run.bat |
| `tools/make_icon.py` | renders `assets/LANflix.ico` from the SAME painted mark as `app/tray.py::app_icon()`; run only when the brand mark changes |
| `assets/LANflix.ico` | the exe's file icon (16→256px multi-size), embedded by `csc /win32icon:`. Committed — a build never regenerates it, so removing it silently produces an icon-less exe |
| `docs/DIST-README.md` | first-run guide shipped inside every dist as README.md |
| `settings.json` | Persisted config (validated keys; see app/config.py DEFAULTS) |
| `mount-links.json` | Mount-link registry — created only on first user save; absent = classic pairing. NOT protected data, but never hand-edit while the GUI runs |
| `gui-debug.log` | Startup/lifecycle log |
| `docs/release-plan.md` | Task B release strategy (packaging rationale + honest test matrix) |
| `pyside6_deps/` | Bundled PySide6 6.11.1 |
| `media-mount/` | rclone mountpoint |
| `archive/` | retired dev files (old scripts/, empty skeletons, superseded ad-hoc tests) — moved 2026-08-26, nothing deleted |
| `.rclone-cache/`, `TEMp/`, `Backups/`, `LANflix/` (built release), `dist/` | support dirs |

## Distributable paths (release-plan blockers — all resolved at call time)
- rclone exe: settings `rclone_exe` → `<ROOT>/rclone/rclone.exe` → PATH →
  known locations; verified via `rclone version` (corrupt = not found).
  `app/rclone.py detect_rclone()`; mirrored in start-rclone-mount.ps1.
- Plex exe: settings `plex_exe` → standard install locations → fallback.
  `app/plexm.py detect_plex_exe()`.
- Plex API base: settings `plex_base_url` → `http://127.0.0.1:32400`.
  `app/plexm.py plex_base_url()` (never a hardcoded LAN IP).
- Interpreter: launch-controller.vbs FindPythonw() — `runtime\python` in the
  dist → miniconda → Program Files Python.
- The three optional settings keys are READ-ONLY overrides (load().get with
  defaults); settings.json still only ever written via backend.save_settings.

Python: Miniconda `C:\ProgramData\miniconda3\pythonw.exe` (GUI) /
`python.exe` (tests). Secrets live outside repo: Plex token
`%LOCALAPPDATA%/Plex Media Server/.LocalAdminToken`, rclone conf
`%APPDATA%/rclone/rclone.conf`. Never commit/print them.
Former release blockers (hardcoded interpreter / rclone exe / Plex exe /
Plex LAN IP) are FIXED via the detection chains above (2026-08-26).
Remaining release gaps: embeddable runtime is a manual build input, wizard
not built, clean-machine matrix NOT TESTED (docs/release-plan.md §7).
NOTE: a SECOND live Plex data dir exists at `M:\PLEX\Plex Media Server\`
(contains the protected DBs) — treat it exactly like the %LOCALAPPDATA%
one; never move, clean, or archive it.

## Known Past Bugs (do not reintroduce)
1. `Signal(object)` dict → empty in QML handler (fixed: JSON-string signals).
2. Single-backslash `\uD83C` surrogates → UTF-8 encode crash when QML lived
   in a Python string (files now; rule #5 kept for regressions).
3. Undefined color ids in handlers → ReferenceError killed whole handler
   (use palette tokens from `T`; never bare names like `ok`).
4. Custom MouseAreas inside Slider broke native drag/click (rely on QQC2).
5. Tooling reflow corrupted QML braces → after ANY QML edit, re-read edited
   region and confirm brace balance; selftest gates 0 warnings anyway.
6. Test-harness visual-tree walk is LIFO: "first delegate found" is arbitrary —
   scan ALL matches (see all_lib_cells() in selftest).
7. Stale `GetLastError()` after a successful `CreateMutexW` → the single-
   instance check false-positived with a leftover 183 from earlier startup
   calls; after a real crash the watchdog's restart exited as "second
   instance" and the dashboard stayed dead until reboot. Fixed by
   `SetLastError(0)` immediately before `CreateMutexW` in BOTH copies'
   main.py. Never compare `GetLastError()` to a sentinel without clearing it
   first — a successful Win32 call does NOT clear the thread's last-error.
8. `crashlog.py` shipped broken three ways (flag typo, wrong DLL for
   `RtlCaptureStackBackTrace`, 3-arg CFUNCTYPE where a VEH takes ONE arg =
   PEXCEPTION_POINTERS) with a bare `except: return False` hiding it. A bare
   swallow around setup code turns silent breakage into permanent no-op —
   report the reason (see `crashlog.LAST_ERROR`).
9. **"The library keeps getting cleaned" (2026-10-22).** Never a file loss:
   all 7 Plex libraries were stuck retrying a scan every 5 minutes (the
   "It's been N seconds" counter went BACKWARDS on each retry), while
   `autoEmptyTrash=1` committed every phantom removal a failed pass saw.
   7,421 Movies records were rebuilt on 10-21 and 7,206 on 10-22.
   Fixed by `bridge._trash_guard` → `plexm.protect_trash()`.
   Two traps this exposed:
   - **Do NOT shorten `--dir-cache-time` to "fix" a flaky upstream.** It is
     backwards. A stale-but-complete cached listing looks unchanged to Plex
     (no removals); re-listing during an outage returns partial results
     (mass removals). Longer is protective. This was recommended once and
     reverted — don't repeat it.
   - Duplicate-looking titles are often different encodes (DTS vs HEVC,
     different byte sizes), not phantom records. Compare `Part.file` + size
     before calling anything a duplicate.
   - **`libraries()` used to filter `child.tag == "Directory"`, but Plex's
     `/library/sections` XML nests folder rows as `<Location path="..."/>`.**
     Every library therefore reported `paths=[]`: the Libraries page said "no
     path reported by Plex", `_mount_guard()` could never refuse an add, and
     the scan guard had nothing to inspect. Fixed to `<Location>`; the selftest
     now parses a real XML snippet so it cannot silently regress again.
10. **In-app mount start/auto-heal always failed with "mountpoint path already
    exists" (fixed 2026-11-08).** `_spawn_and_wait()` cleared the stale
    mountpoint and then `os.makedirs(current_mount())` recreated it; WinFsp
    refuses to mount onto an existing folder. Only the boot-chain PS1 (which
    never recreates it) could mount, so a mid-session drop stayed dead until
    relaunch. Now only the PARENT is created. Never pre-create the mountpoint.

## Verification Workflow (after ANY change)
```bash
# 1. Compile gate
C:/ProgramData/miniconda3/python.exe -m py_compile M:/PLEX/_Project/app/*.py
# 2. Offscreen harness (fixtures, screenshots, 0-warning gate):
C:/ProgramData/miniconda3/python.exe M:/PLEX/_Project/tests/selftest.py
#    → must end SELFTEST PASSED; screenshots land in M:\PLEX\_Project\.selftest
# 3. Build + smoke-test the staged tree (safe while the GUI runs; NEVER run it
#    with your shell cwd inside For Release\LANflix — the stage can't be
#    deleted out from under a cwd, and the build dies at Remove-Item):
#    powershell -NoProfile -ExecutionPolicy Bypass -File build-release.ps1
tasklist //FI "IMAGENAME eq pythonw.exe"   # the live GUI = one pythonw running
# a plex-controller.pyw; kill test instances by COMMAND LINE, never by image.
# 4. gui-debug.log gate on fresh start:
#    Root objects: 1 / Window shown / QML warnings: 0
```

## Conventions
- Terse numeric status tables preferred in reports; verify by re-running, not
  by trusting logs.
- Backend changes preserve public behavior of manager classes.
- Display REAL data only: missing fields → explicit fallback text ("no path
  reported by Plex", "never scanned"), never fabricated values.

## ⚠️ PROTECTED DATA — NEVER TOUCH (critical, non-negotiable)

The following contain the Plex library/sync database (watch history, metadata,
device-sync state). Destroying them loses years of server state. There is NO
undo outside the dated backups listed below.

**NEVER delete, move, rename, truncate, vacuum, checkpoint, or write to:**
1. `%LOCALAPPDATA%\Plex Media Server\Plug-in Support\Databases\*` — ALL files,
   including `com.plexapp.plugins.library.db`, its `-wal`/`-shm` journals, and
   `com.plexapp.plugins.library.blobs.db*`. The `.db-wal` file is LIVE STATE —
   deleting it alone corrupts the DB. Do not open these with sqlite3 or any tool.
2. `M:\PLEX\Backups\` — every file. These are the ONLY recovery copies
   (`com.plexapp.plugins.library.db-2026-08-{15,18,21,24}` ≈ 1.33 GB each).
3. `M:\PLEX\settings.json` except via the app's own save path (backend.save_settings).
4. Do NOT kill/restart the `Plex Media Server.exe` process as a side effect of
   testing, cleanup scripts, or broad taskkill patterns. Only the controller
   GUI process (pythonw.exe running plex-controller.pyw) may be killed during
   dev iterations — target it by command line, never by image name alone
   (other unrelated pythonw.exe apps exist on this machine).
5. Do NOT run disk-cleanup, "remove large files", log rotation, or git-clean style
   commands anywhere under `M:\PLEX` without asking first — `rclone-mount.log`
   (~1.5 GB), `.rclone-cache/`, `media-mount/`, `TEMp/`, `old scripts/` all stay.
6. If a task seems to require modifying any path above, STOP and ask the user.
   "It would be tidier" is not a reason. No exceptions.

Rule of thumb: your sandbox is `app/`, `app/qml/`, `tests/`, `.selftest/`,
`docs/`, test scripts, and `gui-debug.log`. Everything else is production data.
