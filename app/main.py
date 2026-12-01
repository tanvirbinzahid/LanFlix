"""Entry point for LANflix — Local ISP Plex Server.

Run via M:\\PLEX\\plex-controller.pyw (thin shim) so the existing VBS boot
chain keeps working unchanged.
"""
from __future__ import annotations

import os
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # M:\PLEX\LANflix-Portable
_DEPS = str(ROOT / "pyside6_deps")
if _DEPS not in sys.path:
    sys.path.insert(0, _DEPS)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEBUG_LOG = ROOT / "gui-debug.log"


def _dbg(msg: str):
    try:
        with open(DEBUG_LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S')} | {msg}\n")
    except OSError:
        pass


def _raise_existing_window() -> bool:
    """Bring the already-running LANflix window to the foreground.

    Called on the second-instance path — BEFORE Qt is imported, so this is
    pure Win32. Finds a top-level window whose title is exactly "LANflix"
    (the ApplicationWindow title) and restores/raises it. Windows blocks
    SetForegroundWindow from a process that does not own the foreground, so
    the standard AttachThreadInput dance is used to borrow the right to
    focus. Best effort: returns False and lets the caller stay quiet if
    anything is missing.
    """
    try:
        import ctypes
        from ctypes import wintypes
        u32 = ctypes.windll.user32

        # HWND is pointer-sized. Without explicit argtypes ctypes would pass
        # these as 32-bit ints and TRUNCATE the handle on 64-bit Windows,
        # silently operating on the wrong window.
        u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u32.GetWindowTextLengthW.restype = ctypes.c_int
        u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR,
                                       ctypes.c_int]
        u32.GetWindowTextW.restype = ctypes.c_int
        u32.IsWindowVisible.argtypes = [wintypes.HWND]
        u32.IsWindowVisible.restype = wintypes.BOOL
        u32.IsIconic.argtypes = [wintypes.HWND]
        u32.IsIconic.restype = wintypes.BOOL
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.ShowWindow.restype = wintypes.BOOL
        u32.SetForegroundWindow.argtypes = [wintypes.HWND]
        u32.SetForegroundWindow.restype = wintypes.BOOL
        u32.BringWindowToTop.argtypes = [wintypes.HWND]
        u32.BringWindowToTop.restype = wintypes.BOOL
        u32.EnumWindows.restype = wintypes.BOOL

        found = []

        WNDENUMPROC = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        # Match on the exact title, NOT on visibility: LANflix is a tray app
        # and the live window is normally HIDDEN between sessions (it lives in
        # the notification area), so requiring IsWindowVisible would find
        # nothing and the click would stay a silent no-op — the very bug this
        # function exists to fix.
        def _cb(hwnd, _lparam):
            n = u32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                u32.GetWindowTextW(hwnd, buf, n + 1)
                if buf.value == "LANflix":
                    found.append(hwnd)
                    return False        # stop at the first match
            return True

        u32.EnumWindows(WNDENUMPROC(_cb), 0)
        if not found:
            _dbg("  no existing LANflix window found to raise")
            return False

        hwnd = found[0]
        SW_RESTORE = 9
        SW_SHOW = 5
        if u32.IsIconic(hwnd):
            u32.ShowWindow(hwnd, SW_RESTORE)
        elif not u32.IsWindowVisible(hwnd):
            # Hidden in the tray: bring the window back before raising it.
            u32.ShowWindow(hwnd, SW_SHOW)
        u32.SetForegroundWindow(hwnd)
        u32.BringWindowToTop(hwnd)
        _dbg(f"  raised existing LANflix window (hwnd={hwnd})")
        return True
    except Exception as e:
        _dbg(f"  raise-existing-window failed: {e}")
        return False


def run(argv=None) -> int:
    argv = list(sys.argv if argv is None else argv)
    selftest = "--selftest" in argv
    if selftest:
        argv.remove("--selftest")
    # --dev: start with dev mode on (same panel the 5-click gesture reveals, so
    # a desktop shortcut can launch straight into it). The env var works too,
    # for launching from a script.
    if "--dev" in argv:
        argv.remove("--dev")
        os.environ["PLEXCTRL_DEV"] = "1"

    os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Basic")    # Use the classic OpenGL backend, NOT the RHI/Direct3D11 one. The RHI
    # backend was the source of qwindows.dll stack-overflow crashes
    # (0xC00000FD, deterministic at qwindows.dll+0x29ceb, ~10 min into every
    # session) on this machine. The OpenGL route is the older, more robust
    # Qt Quick rendering path on Windows. (QSG_RHI_BACKEND is intentionally
    # not set — it only applies to the RHI backend we are no longer using.)
    os.environ.setdefault("QT_QUICK_BACKEND", "opengl")
    # Pin the QML import path to the bundled PySide6 QML dir. Without this
    # the Qt6Quick plugin discovery sometimes fails to find qtquick2plugin.dll
    # on the first launch after a process restart (DLL search-order race —
    # intermittent "Cannot load library qtquick2plugin.dll" on cold start).
    _qml_imports = str(ROOT / "pyside6_deps" / "PySide6" / "qml")
    os.environ["QML_IMPORT_PATH"] = _qml_imports
    os.environ["QML2_IMPORT_PATH"] = _qml_imports

    # ── Deterministic QtQuick plugin load ────────────────────────────
    # The QML engine loads qml/QtQuick/qtquick2plugin.dll through the
    # classic (PATH-dependent) DLL search when it resolves the first
    # `import QtQuick`. After a GUI crash that load failed once with
    # WinError 126 ("Cannot load library ... qtquick2plugin.dll") even
    # though every DLL file exists — the classic search is fragile in
    # the post-crash environment (locked/AV-touched DLLs right after a
    # stack-overflow teardown). LoadLibraryExW with
    # LOAD_WITH_ALTERED_SEARCH_PATH (0x8) succeeded in every test we ran
    # (all 3 installed interpreters, clean and polluted environments),
    # so preload the plugin here: Qt's later QLibrary::load() then only
    # bumps the refcount of the already-mapped module and cannot fail
    # on DLL search.
    _pyside_dir = str(ROOT / "pyside6_deps" / "PySide6")
    if _pyside_dir not in os.environ.get("PATH", ""):
        os.environ["PATH"] = _pyside_dir + os.pathsep + os.environ.get("PATH", "")
    try:
        import ctypes as _ct
        _k32 = _ct.windll.kernel32
        _k32.LoadLibraryExW.restype = _ct.c_void_p
        _k32.LoadLibraryExW.argtypes = [_ct.c_wchar_p, _ct.c_void_p, _ct.c_uint32]
        _k32.GetLastError.restype = _ct.c_uint32
        _plugin_path = str(ROOT / "pyside6_deps" / "PySide6" / "qml" / "QtQuick"
                           / "qtquick2plugin.dll")
        # Retry the deterministic preload: on a cold start right after a GUI
        # crash/stack-overflow teardown the DLL can be transiently locked
        # (WinError 126). One attempt could fail and then engine.load() would
        # hard-fail the whole launch. A few short retries ride out the lock.
        _plugin = None
        for _attempt in range(1, 11):
            _plugin = _k32.LoadLibraryExW(_plugin_path, None, 0x8)
            if _plugin:
                break
            _dbg(f"qtquick2plugin preload attempt {_attempt} failed "
                 f"(WinError {_k32.GetLastError()}) — retrying")
            time.sleep(0.3)
        if _plugin:
            globals()["_preloaded_quick_plugin"] = _plugin  # keep refcount
            _dbg("Preloaded qtquick2plugin.dll (deterministic load)")
        else:
            _dbg(f"WARNING: qtquick2plugin preload failed after retries "
                 f"(WinError {_k32.GetLastError()})")
    except Exception as _e:
        _dbg(f"WARNING: qtquick2plugin preload skipped: {_e}")

    _dbg("=" * 46)
    _dbg(f"Starting app v2 (selftest={selftest})")

    # Crash stack capture. The GUI has died with 0xC00000FD (stack overflow)
    # inside qwindows.dll after long sessions, and WER writes no dump here, so
    # install the vectored handler BEFORE any Qt import: crashes during Qt
    # init are then captured too. Pure Win32, changes no behavior, never
    # suppresses the exception (the watchdog still relaunches). Gated off
    # under selftest so the harness writes no extra state.
    if not selftest and not os.environ.get("PLEXCTRL_SELFTEST"):
        try:
            from . import crashlog
            if crashlog.install(ROOT / "crash-stack.log"):
                _dbg("Crash stack logger: installed")
            else:
                _dbg(f"WARNING: crash stack logger unavailable: {crashlog.LAST_ERROR}")
        except Exception as _e:
            _dbg(f"WARNING: crash stack logger skipped: {_e}")

    if not selftest and not os.environ.get("PLEXCTRL_SELFTEST"):
        # Single-instance guard: the boot chain launches exactly one GUI. If a
        # second copy starts (double-clicking the .pyw, a second VBS run), it
        # exits quietly BEFORE creating the QApplication — no window, no
        # poller, no rclone/Plex side effects. The OS releases the mutex when
        # the owning process dies, so a crashed instance never blocks a relaunch.
        #
        # NOTE (2026-10-20): GetLastError() is NOT cleared by a successful
        # CreateMutexW — it returns whatever the LAST failed call on this
        # thread left there. Startup makes several Win32 calls before this
        # point (the qtquick2plugin preload loop retries a failing
        # LoadLibraryExW, and the loader itself caches "already loaded"
        # states), so the old bare `GetLastError() == 183` check false-
        # positives: after a real crash the watchdog's restart read a stale
        # 183, exited with code 2 ("second instance"), and the watchdog
        # stopped restarting — the dashboard stayed dead until the next
        # reboot. Their own run-watchdog.log shows this exact pattern on
        # every crash since September. SetLastError(0) immediately before
        # CreateMutexW makes the read trustworthy.
        import ctypes
        _k32 = ctypes.windll.kernel32
        _k32.SetLastError(0)                        # never trust a stale last-error
        _mutex = _k32.CreateMutexW(None, False, "Local\\LANflixController")
        if not _mutex:
            # Could not create the guard at all: fail OPEN (run without the
            # guard) rather than block the app — a missing guard is a
            # degradation, a false positive was a full outage.
            _dbg("WARNING: mutex unavailable — running without the guard")
        elif _k32.GetLastError() == 183:            # ERROR_ALREADY_EXISTS
            # A second launch used to exit completely silently, so a user who
            # double-clicked LANflix.exe while the app was already running saw
            # literally nothing happen and reasonably concluded it was broken.
            # Bring the existing window forward instead — that is what the user
            # meant by the double-click. Only if no window can be found do we
            # fall back to saying so, so the click is never a no-op.
            _dbg("Another LANflix instance is already running - raising it")
            _raise_existing_window()
            # Exit 2 (not 0): the run.bat watchdog treats 0 (clean quit)
            # and 2 (another instance owns the mutex) as "stop restarting";
            # any other code is a crash to be auto-restarted.
            os._exit(2)
        # keep the handle alive for the process lifetime (GC would close it
        # and release the mutex while the app is still running)
        globals()["_instance_mutex"] = _mutex

    from PySide6.QtCore import QUrl
    from PySide6.QtWidgets import QApplication   # full app: tray menu needs QWidget support
    from PySide6.QtQml import QQmlApplicationEngine

    from . import __version__
    from .bridge import QmlBackend, Theme
    from .tray import TrayController, app_icon

    app = QApplication(argv)
    app.setApplicationName("LANflix")
    app.setApplicationDisplayName("LANflix")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("LANflix")
    app.setWindowIcon(app_icon())

    _dbg("Creating backend + theme")
    theme = Theme.make()
    backend = QmlBackend()

    engine = QQmlApplicationEngine()
    ctx = engine.rootContext()
    ctx.setContextProperty("backend", backend)
    ctx.setContextProperty("T", theme)
    ctx.setContextProperty("APP_VERSION", __version__)

    warnings: list[str] = []
    engine.warnings.connect(lambda ws: warnings.extend(
        [w.toString() for w in ws]))

    qml_path = ROOT / "app" / "qml" / "Main.qml"
    _dbg(f"Loading QML: {qml_path}")
    engine.load(QUrl.fromLocalFile(str(qml_path)))

    roots = engine.rootObjects()
    _dbg(f"Root objects: {len(roots)}  QML warnings: {len(warnings)}")
    for w in warnings[:20]:
        _dbg(f"QML: {w}")
    if not roots:
        _dbg("ERROR: no root objects - QML load failed")
        for w in warnings:
            _dbg(f"QML: {w}")
        backend.shutdown()
        sys.stdout.flush()
        sys.stderr.flush()
        # Hard exit: daemon threads (versions/poller) die instantly instead of
        # emitting Qt signals into a torn-down engine during interpreter
        # shutdown, and nothing can spawn a real `rclone mount` post-exit.
        os._exit(1)

    win = roots[0]

    tray = None
    if not selftest:
        try:
            # Keep this reference alive for the whole run: without it Python
            # garbage-collects the tray icon. Do not "fix" as unused.
            tray = TrayController(win, backend)  # noqa: F841
            _dbg("Tray icon created")
        except Exception as e:
            _dbg(f"Tray init failed (continuing without): {e}")

    if not selftest:
        # The VBS launcher passes SW_HIDE via startup info which Qt honors;
        # explicit show/raise overrides it.
        try:
            win.show()
            win.raise_()
            win.requestActivate()
            _dbg("Window shown")
        except Exception as e:
            _dbg(f"Window show failed: {e}")

    exit_code = app.exec()
    _dbg(f"App exited: {exit_code}")
    backend.shutdown()
    sys.stdout.flush()
    sys.stderr.flush()
    # Hard exit past Qt/interpreter teardown: daemon action threads are killed
    # at once, so they can never emit into destroyed objects or spawn a real
    # rclone/Plex process after the GUI is gone.
    os._exit(exit_code)


def main():
    try:
        raise SystemExit(run())
    except SystemExit:
        raise
    except Exception:
        _dbg("FATAL: " + traceback.format_exc())
        raise


if __name__ == "__main__":
    main()
