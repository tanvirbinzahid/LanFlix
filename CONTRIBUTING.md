# Working on LANflix

## The loop

1. Branch: `git switch -c fix/short-name`
2. Edit in this repo only.
3. `pytest -q` must pass (unit tests + GUI selftest, 0 QML warnings).
4. `.\deploy.ps1` (dry run), read the list, then `.\deploy.ps1 -Apply -Restart`.
5. Check `..\LANflix-Portable\gui-debug.log` ends with `QML warnings: 0` / `Window shown`.
6. Commit with a message saying *why*, merge to `main`.

Add a test with every bug fix: a small one in `tests/test_*.py` if the logic is
plain Python, a step in `tests/selftest.py` if it is UI behaviour.

## Hard rules (breaking one breaks the app or the library)

1. **Never touch Plex's data**: `M:\PLEX\Plex Media Server\`, `M:\PLEX\Backups\`,
   `%LOCALAPPDATA%\Plex Media Server\Plug-in Support\Databases\`. No sqlite, no cleanup.
2. **Plex start/restart must refuse when the mount is unhealthy** (`PlexManager.start`).
   Scanning against a half-empty mount marks thousands of items unavailable.
3. **Keep `autoEmptyTrash` off.** It is what turns a bad scan into lost records.
4. **Never shorten `--dir-cache-time`** to "fix" a flaky server: a long cache is protective.
5. **Never pre-create or rename a populated mount folder.** rclone mounts *over* it.
6. Every `subprocess` call passes `creationflags=CREATE_NO_WINDOW` and a `timeout`.
7. Signals to QML are `Signal(str)` carrying JSON; QML does a guarded `JSON.parse`.
   (`Signal(object)`/`dict` arrive empty in this PySide6 build.)
8. Nothing slow on the UI thread: a slot that runs rclone, disk or HTTP work goes
   through `requestAsync` / a worker thread and answers by signal.
9. QML: no `layer.effect` / `MultiEffect` (crash source); no custom `MouseArea`
   inside a Slider/ComboBox; colours with alpha use `Qt.alpha(T.x, a)`, not `Qt.rgba(T.x.r, ...)`
   (theme tokens are strings, `.r` is undefined and renders black).
10. Anything that writes the mount-link registry reads it first and changes only
    its own entry (a wizard that saved one link once wiped all the others).
11. Kill the GUI by **command line** (`*LANflix-Portable*plex-controller.pyw*`),
    never by image name: other `pythonw.exe` apps run on this machine.

## Not in git (on purpose)

`settings.json`, `mount-links.json`, logs, `pyside6_deps\`, rclone, the
bundled Python, `.selftest\` screenshots. See `.gitignore`.
