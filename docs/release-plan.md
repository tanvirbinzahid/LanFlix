# LANflix Release Plan (Task B — draft for review)

Status: v2.2.0 BUILT 2026-08-27. First-run experience implemented at the
detect-and-confirm scope (§5, owner decision): welcome screen + real probe
rows (`app/setup.py`) + `first_run_done` gate (`SetupPage.qml` + bridge
slots), covered by selftest (probe shape, flag roundtrip, full
welcome→probe→confirm UI flow). `build-release.ps1` now bundles a locally
found, version-verified rclone.exe into `<dist>\rclone\` (WinGet shim stubs
rejected); the embeddable Python runtime remains a manual zip step.
The four HIGH portability blockers remain FIXED (detection chains in
app/rclone.py, app/plexm.py, launch-controller.vbs, start-rclone-mount.ps1).
Nothing has been executed against a second machine — see §7 for the honest
test matrix.

## 1. Portability audit — what blocks distribution today

| Blocker | Where | Severity |
|---|---|---|
| ~~Hardcoded interpreter `C:\ProgramData\miniconda3\pythonw.exe`~~ FIXED — VBS `FindPythonw()` probes runtime\python → miniconda → Python installs | `launch-controller.vbs` | ~~High~~ done |
| Bundled PySide6 lives at `<ROOT>/pyside6_deps` (fine — relative to ROOT) | `app/main.py`, `tests/selftest.py` | OK |
| ~~Hardcoded rclone path (WinGet Links)~~ FIXED — `detect_rclone()`: settings → bundled → PATH → known locations, version-verified | `app/rclone.py`, PS1 | ~~High~~ done |
| ~~Hardcoded Plex exe `C:/Program Files/Plex/...`~~ FIXED — `detect_plex_exe()` | `app/plexm.py`, PS1 | ~~High~~ done |
| ~~Hardcoded Plex API base `http://192.168.68.102:32400`~~ FIXED — `plex_base_url()` defaults to `127.0.0.1:32400` (verified reachable), override key exists | `app/plexm.py` | ~~High~~ done |
| `ROOT` derived from `__file__` (not `M:\PLEX` literal) | `app/config.py` | OK |
| Secrets read from standard locations (token file, rclone.conf) | `app/plexm.py`, rclone itself | OK |
| ~~Startup chain assumes fixed `M:\PLEX` paths~~ FIXED — VBS/PS1 derive everything from their own folder | `launch-controller.vbs`, `start-rclone-mount.ps1` | ~~Medium~~ done |

Everything else (settings schema, health model, QML) is position-independent
already. The four HIGH rows are exactly the "dependency management" work.

## 2. Packaging route — evaluation

### Option A (recommended): embeddable-Python portable folder
Ship a folder:

```
LANflix/
├── runtime/python/            ← python.org embeddable zip (pythonw.exe inside)
├── pyside6_deps/              ← copied as-is from dev tree (already standalone)
├── app/                       ← package, unchanged
├── app/qml/                   ← unchanged
├── plex-controller.pyw        ← shim, unchanged
├── rclone/rclone.exe          ← optional bundle (see §3)
├── launch-controller.vbs      ← edited: points at runtime\python\pythonw.exe
├── start-rclone-mount.ps1     ← unchanged logic
└── settings.json              ← created on first run only
```

Rationale:
- The app imports **stdlib + PySide6 only** (verified by reading every module in
  `app/`). No pip packages exist to freeze, so PyInstaller's main job here would
  be re-creating what we already have: a folder with Python + PySide6.
- No hidden-import / QML-plugin hunting. The current boot chain (VBS → PS1 →
  pythonw shim) survives with ONE line changed (interpreter path).
- Reproducible by a plain PowerShell script; no compiler toolchain needed.
- Cost: ~180–250 MB folder; no single-file exe branding.

### Option B: PyInstaller (onedir)
Works in principle (`--windowed`, collect PySide6-Quick/Qml plugins as datas),
but: QML import scanning is the classic failure source; every Qt QuickControls
style/plugin must be manually asserted; onefile is disqualified (temp extraction
breaks the persistent settings/log layout and slows boot). Only worth it if a
single-folder "LANflix.exe" entry point is a hard product requirement.

### Option C: Nuitka
Best startup latency, worst fit: needs MSVC on the build box, PySide6/QML
support requires plugin include flags that have churned between releases, and
build time per iteration is minutes. Rejected for v1.

**Decision requested from owner:** A vs B. Default if unspecified: A.

## 3. rclone dependency management (detect → verify → record)

Detection order (first hit wins), all CREATE_NO_WINDOW:
1. `settings.json` explicit override key (new, optional)
2. `<dist>/rclone/rclone.exe` (bundled copy)
3. `rclone` on PATH
4. Known locations: `%LOCALAPPDATA%\Microsoft\WinGet\Links\rclone.exe`,
   `C:\Program Files\rclone\rclone.exe`

On detection: run `rclone version`, parse `rclone vx.y.z`, **record the
version string** next to the resolved path in diagnostics. If the exe exists
but `version` fails or exits non-zero → treat as NOT FOUND (corrupt), never
half-trust it.

Install paths offered to the user:
- **Bundle** (Option-A dist ships it; MIT license permits redistribution)
- **Guided**: wizard opens the official download page
  (https://rclone.org/downloads/) in the browser and waits for the user to
  place/install it, then re-runs detection.
- **In-app download** — *owner decision 2026-10-19, superseding the original
  "no automatic download" rule.* The wizard offers an explicit **Download
  rclone** button; it fetches the official Windows amd64 build over HTTPS,
  verifies the bytes against the SHA-256 rclone publishes for that release
  (`downloads.rclone.org/v<ver>/SHA256SUMS`), and extracts only `rclone.exe`
  into `<root>/rclone/` — only if the digest matches. On any failure
  (network, checksum mismatch, bad archive, unusable binary) the download is
  **discarded entirely** and the guided browser link is offered instead.

  The original rule's intent — never download or execute silently — is
  preserved: the fetch requires an explicit button press and is never
  triggered by the app on its own. The residual risk is that the checksum is
  same-origin, so it defeats corruption and truncation but not a compromised
  download server; PGP verification would need a trusted key shipped with the
  app. See `app/fetch.py`.

## 4. Plex detection states

Four states, derived from two probes (process table via CIM ExecutablePath;
HTTP `/identity` against localhost:32400 — the hardcoded LAN IP must become
`http://127.0.0.1:32400` default with an override):

| State | exe found | process | API reachable |
|---|---|---|---|
| running | ✓ | ✓ | ✓ |
| installed-stopped | ✓ | ✗ | ✗ |
| not-configured | ✗ | ✗ | data dir exists |
| not-installed | ✗ | ✗ | ✗ |

Guidance text links to https://www.plex.tv/media-server-downloads/ only —
no downloads initiated by LANflix.

## 5. First-run experience (scope to confirm)

Welcome screen: two doors — "Get Started" (wizard) / "I already have a setup"
(detect-and-confirm pass over §2–§4 states, then straight to dashboard).

9-step wizard: Welcome → System Check → rclone → Remote Source → Mount
Location → Cache Profile → Connection Test → Plex → Complete.
Every step's checkmark comes from a real probe result; a failed probe shows
the failure text, never a fake tick. Existing-user migration rule: the wizard
**reads** existing settings.json / rclone.conf / mounts and pre-fills; it
never writes any of them without an explicit confirm button on that step.
Protected-data rules apply absolutely (Plex DB, Backups, WAL/SHM untouched).

**Owner decision (2026-08-26): detect-and-confirm first — implemented in
v2.2.0.** Welcome screen with the two doors; "I already have a setup" runs
real read-only probes (`app/setup.py::probe_all`, six sections) rendered as
honest pass/fail rows with guidance links to the official download pages —
no fake ticks, no downloads, no silent execution. The only persisted
first-run state is `first_run_done` in settings.json, written exclusively by
`QmlBackend.completeSetup()` via `config.save()`. The full 9-step interactive
wizard remains a follow-up.

## 6. Reproducible build (script sketch, Option A)

`build-release.ps1`:
1. Verify inputs: embeddable-zip path OR download URL hash-pinned (manual step),
   pyside6_deps integrity, `py_compile` gate over `app/*.py`.
2. Assemble tree (robocopy /MIR into `LANflix/`), patch VBS interpreter
   path, drop `VERSION.txt`.
3. Smoke-test the built tree ON THIS MACHINE: launch built pythonw with the
   real app, require the gui-debug.log gate (Root objects: 1 / Window shown /
   QML warnings: 0), then kill only that PID.
4. Zip `LANflix/` → `dist/LANflix-<version>-win64.zip`.

Build artifacts go to `LANflix/` + `dist/` — never inside media-mount,
.rclone-cache, Backups, TEMp, old scripts.

## 7. Clean-machine test matrix (honest status)

| Check | Status |
|---|---|
| Fresh Windows VM / second PC: zip → extract → first-run wizard | NOT TESTED (no clean VM available on this box) |
| Machine WITH rclone already installed (detection path 3) | NOT TESTED |
| Machine WITHOUT rclone (guided path) | PARTIALLY SIMULATED (2026-10-19): the real `setup.probe_all()` builders were run in a child process with PATH stripped of rclone, `APPDATA`/`LOCALAPPDATA` redirected (no `rclone.conf`, no WinGet shim) and the bundled exe absent. **REMOTE SOURCE degraded honestly** (`ok=False`, chip `NONE`, "no rclone remotes are configured" + a `rclone config` hint); **RCLONE degraded honestly** (`ok=False`, chip `NOT FOUND`, download link) once the not-found sentinel was fixed. No probe raised. This exercises the detection chains, NOT a clean OS. |
| Existing-user upgrade in place (this production box) | Partially exercised daily (settings preserved through dev swaps) |
| Antivirus/SmartScreen behavior of unsigned dist | NOT TESTED — but now **documented for the user** in `DIST-README.md` ("Windows may warn you the first time": expected for an unsigned build, More info → Run anyway, sign it to avoid). Still untested on a machine with a live SmartScreen/AV policy. |

These will be reported as NOT TESTED in the release report unless actually
run. Per task rules, no clean-machine claim will be made without the test.

**One real bug this simulation found:** `rclone.detect_rclone()`'s "not found"
sentinel was a hardcoded `C:/Users/Antech/...` path, so on any other machine the
failed detection still reported a machine-specific absolute path as the rclone
location. It is now the install-relative `<ROOT>/rclone/rclone.exe`, and
`tests/selftest.py` asserts the sentinel never names a machine-specific path.

## 8. Owner decisions (resolved 2026-08-26)

1. **Packaging route: A** (embeddable-Python portable folder). The dist is a
   folder + zip; PyInstaller rejected (QML plugin hunting).
2. **Wizard depth: detect-and-confirm first** — implemented in v2.2.0
   (see §5); the full 9-step interactive wizard is a follow-up.
3. **Bundle rclone.exe: yes** — `build-release.ps1` copies a locally found,
   `rclone version`-verified exe into `<dist>\rclone\` (never a WinGet shim
   stub). Actual v1.74.4 size is **75 MB** (full-backends Windows build),
   not the ~20 MB estimated here — the dist zip reflects that.
