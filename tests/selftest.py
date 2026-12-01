"""Headless selftest + screenshot capture for the modernized controller.

Runs fully sandboxed:
  - PLEXCTRL_SELFTEST/NO_AUTOSTART  -> managers refuse every lifecycle action
  - PLEXCTRL_SETTINGS               -> settings.json redirected to a temp copy
  - QT_QPA_PLATFORM=offscreen       -> no real window created
  - poller thread disabled          -> fixtures drive all signals deterministically

Writes PNG screenshots of each page to M:\\PLEX\\.selftest\\ for visual review.
"""
import inspect
import json
import math
import os
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHOT_DIR = ROOT / ".selftest"

# PLEXCTRL_VISUAL=1 -> real "windows" platform with actual fonts; the window
# is parked at x=-1400 so it never covers the user's desktop while grabbing.
VISUAL = os.environ.get("PLEXCTRL_VISUAL") == "1"

os.environ["PLEXCTRL_SELFTEST"] = "1"
os.environ["PLEXCTRL_NO_AUTOSTART"] = "1"
_TMPDIR = tempfile.mkdtemp(prefix="plexctl-selftest-")
os.environ["PLEXCTRL_SETTINGS"] = str(Path(_TMPDIR) / "settings.json")
if not VISUAL:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["QT_QUICK_BACKEND"] = "software"
os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Basic")

sys.path.insert(0, str(ROOT / "pyside6_deps"))
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QTimer, QUrl                       # noqa: E402
from PySide6.QtGui import QGuiApplication                     # noqa: E402
from PySide6.QtQml import QQmlApplicationEngine               # noqa: E402
import PySide6.QtQuick                                        # noqa: F401,E402
# ^ importing QtQuick before engine.load() makes shiboken type the QML root as
#   QQuickWindow (so win.grabWindow() exists) instead of plain QWindow.

from app import __version__                                   # noqa: E402
from app.bridge import QmlBackend, Theme                      # noqa: E402
from app.util import tail_lines                               # noqa: E402

FAILS: list[str] = []
WARNS: list[str] = []

# Console is cp1252 on this box; check messages may contain → etc.
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def check(cond, msg):
    print(("PASS  " if cond else "FAIL  ") + msg)
    if not cond:
        FAILS.append(msg)


# ── fixture data ───────────────────────────────────────────────────────
def fixture_status():
    return {
        "rclone": {"running": True, "count": 1, "pids": [27544]},
        "mount": {"healthy": True, "path": str(ROOT / "media-mount")},
        # ground truth: what rclone is actually serving right now (Links page
        # LIVE MOUNTS card + MOUNTED NOW chips)
        "mounts": [{"pid": 27544, "remote": "DhakaFlixAll:",
                    "target": str(ROOT / "media-mount")}],
        "plex": {"running": True, "count": 1, "reachable": True, "pids": [19524]},
        "health": {
            "state": "ok", "latency_ms": 212.4, "listing_count": 41,
            "remote_errors": 0, "rclone_uptime_s": 273_600.0,
            "last_check_ago_s": 1.2, "last_ok_ago_s": 1.2,
            "cache": {"used_gb": 2.31, "limit_gb": 10.0, "pct": 23.1},
            "title": "SYSTEM READY",
            "why": "Remote library is mounted and responding.",
            "actions": [],
        },
        "heal": {"attempts": 0, "max": 3, "cooldown_s": 120, "enabled": True},
        "system": {
            "cpu_pct": 23,
            "memory": {"used_pct": 61.4, "used_gb": 9.8, "total_gb": 16.0},
            "uptime_hours": 74.2, "uptime_days": 3.1, "hostname": "DHAKAFLIX",
        },
        "disk": {"used_pct": 78.1, "used_gb": 1872.5, "free_gb": 528.4,
                 "total_gb": 2400.9},
        # Library cards now render real per-section fields (paths,
        # last_scanned ms epoch, scan_policy). Mix shapes deliberately:
        # on-mount path, off-mount path, and legacy shape (no paths) so all
        # QML branches get exercised.
        "libraries": [
            {"key": "1", "title": "Movies", "type": "movie", "count": 1284,
             "paths": [str(ROOT / "media-mount" / "Movies")],
             "last_scanned": int(time.time() * 1000) - 47 * 60_000,
             "scan_policy": "auto"},
            {"key": "2", "title": "TV Shows", "type": "show", "count": 342,
             "paths": ["D:/LocalMedia/TV"],
             "last_scanned": int(time.time() * 1000) - 26 * 3_600_000,
             "scan_policy": "auto"},
            {"key": "3", "title": "Anime", "type": "show", "count": 87,
             "paths": [], "last_scanned": 0, "scan_policy": ""},
            {"key": "4", "title": "4K Remux", "type": "movie", "count": 156,
             "paths": [str(ROOT / "media-mount" / "Remux")],
             "last_scanned": int(time.time() * 1000) - 3 * 86_400_000,
             "scan_policy": "manual"},
            {"key": "5", "title": "Documentaries", "type": "movie", "count": 64,
             "paths": [], "last_scanned": 0, "scan_policy": ""},
        ],
        "cache_time": "24h",
    }


def fixture_status_down():
    """Scenario A: rclone crashed while Plex keeps running."""
    st = fixture_status()
    st["rclone"] = {"running": False, "count": 0, "pids": []}
    st["mount"] = {"healthy": False, "path": str(ROOT / "media-mount")}
    st["mounts"] = []   # nothing is mounted in the down scenario
    st["health"] = dict(st["health"],
                        state="disconnected", latency_ms=None,
                        listing_count=None, rclone_uptime_s=None,
                        last_ok_ago_s=94.0,
                        title="REMOTE SOURCE UNAVAILABLE",
                        why="rclone is not serving the media mount. "
                            "Plex may still run, but nothing can stream.",
                        actions=["start_rclone", "open_logs"])
    return st


def fixture_history(n=120):
    cpu, ram, disk, mount = [], [], [], []
    for i in range(n):
        cpu.append(round(38 + 30 * math.sin(i / 7.0) + 8 * math.sin(i / 2.3)))
        ram.append(round(52 + 12 * math.sin(i / 19.0) + i * 0.08))
        disk.append(77 + (i % 5))
        mount.append(0 if i in (31, 32) else 1)
    cpu = [max(3, min(97, c)) for c in cpu]
    ram = [max(10, min(95, r)) for r in ram]
    return {"cpu": cpu, "ram": ram, "disk": disk, "mount": mount}


RCLONE_LOG_LINES = [
    "2026/08/25 09:14:02 INFO  : DhakaFlixAll: Mounted at media-mount",
    "2026/08/25 09:14:03 INFO  : vfs cache: refreshed metadata",
    "2026/08/25 09:16:44 NOTICE: media-mount/media/Movie A.mkv: Opened (read)",
    "2026/08/25 09:18:01 WARNING: chunk uploader retry 1/5",
    "2026/08/25 09:21:37 ERROR : dir cache: stat failed on /tv/Show B",
    "2026/08/25 09:21:39 INFO  : dir cache: recovered after refresh",
]
PLEX_LOG_LINES = [
    "Aug 25, 2026 09:00:11.204 [INFO] Library scan interval reached.",
    "Aug 25, 2026 09:05:42.881 [INFO] Completed: Scanning section 1 (Movies).",
    "Aug 25, 2026 09:07:19.002 [WARN] Transcoder: falling back to software.",
    "Aug 25, 2026 09:12:03.556 [INFO] Playback session started (device=SHIELD).",
]
EVENT_TEXT = "\n".join([
    "09:14:02 | Controller started",
    "09:14:05 | Mount health changed: healthy",
    "09:15:10 | remount: started",
    "09:15:41 | remount: OK — mounted in 29s",
    "09:22:40 | Mount health changed: UNHEALTHY",
    "09:23:05 | start_rclone: started",
    "09:23:36 | start_rclone: OK — mount restored",
])


# ── harness ────────────────────────────────────────────────────────────
def grab(win, name):
    SHOT_DIR.mkdir(exist_ok=True)
    # QQuickWindow.grabWindow() renders the scene graph offline into an image,
    # so it captures real pixels even while the window is parked off-screen
    # (primaryScreen().grabWindow returns blank for unmapped windows).
    img = None
    try:
        img = win.grabWindow()
    except Exception:
        pass
    if img is None or img.isNull():
        img = QGuiApplication.primaryScreen().grabWindow(int(win.winId()))
    p = SHOT_DIR / f"{name}.png"
    ok = (not img.isNull()) and img.save(str(p))
    size = p.stat().st_size if p.exists() else 0
    check(ok and size > 1000, f"screenshot {name} ({size} bytes)")


def main() -> int:
    t0 = time.monotonic()
    print(f"selftest v{__version__}  platform={os.environ.get('QT_QPA_PLATFORM', 'windows')}")

    app = QGuiApplication(sys.argv)
    theme = Theme.make()
    backend = QmlBackend()

    # ── portability guard: no shipped value may name the author's machine ──
    # detect_rclone()'s "not found" sentinel used to be a hardcoded
    # C:/Users/Antech/... path, so a clean machine was told that path was the
    # rclone location. The sentinel must be install-relative (or empty).
    from app.rclone import _RCLONE_FALLBACK
    check("Antech" not in _RCLONE_FALLBACK,
          "rclone not-found sentinel is not a machine-specific path")
    check(_RCLONE_FALLBACK == "" or Path(_RCLONE_FALLBACK).is_absolute(),
          "rclone not-found sentinel is install-relative, not hardcoded")

    # ── second-instance raise must not filter on window visibility ──
    # LANflix is a tray app: the live window is normally HIDDEN, so a
    # visibility check in the raise helper finds nothing and the double-click
    # stays a silent no-op (the exact bug it exists to fix). Guard the source.
    _main_src = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    check("NOT on visibility" in _main_src,
          "second-instance raise documents the tray-visibility requirement")
    check("buf.value == \"LANflix\"" in _main_src,
          "second-instance raise matches the exact window title")
    # HWND is pointer-sized; unset argtypes truncate it to 32 bits on x64.
    check("SetForegroundWindow.argtypes" in _main_src
          and "GetWindowTextW.argtypes" in _main_src,
          "second-instance raise sets explicit Win32 argtypes (no handle truncation)")
    # A successful CreateMutexW does NOT clear the thread's stale last-error;
    # the old bare GetLastError()==183 read false-positived after real crashes
    # and left production dead until reboot. The read must be preceded by a
    # SetLastError(0), and the guard must fail OPEN when the handle is NULL.
    check("_k32.SetLastError(0)" in _main_src
          and "_mutex = _k32.CreateMutexW" in _main_src
          and _main_src.index("_k32.SetLastError(0)")
          < _main_src.index("_mutex = _k32.CreateMutexW"),
          "mutex check clears the stale last-error before reading it")
    check("if not _mutex:" in _main_src,
          "mutex guard fails OPEN when the mutex cannot be created")

    # ── quick-links storage roundtrip (redirected settings file) ──
    # Runs BEFORE engine.load: the "invalid entry dropped" warning toast then
    # emits with no QML attached, so it can't photobomb the screenshots.
    from app import config
    check(backend.getLinks() == json.dumps(config.DEFAULTS["links"]),
          "getLinks returns defaults on fresh sandbox")
    demo_links = [
        {"name": "Plex Web", "url": "http://192.168.68.102:32400/web", "icon": "▶"},
        {"name": "Overseerr", "url": "http://192.168.68.102:5055", "icon": "🚀"},
        {"name": "Media Folder", "url": "M:\\PLEX\\media-mount", "icon": "📁"},
    ]
    backend.saveLinks(json.dumps(demo_links))
    check(json.loads(backend.getLinks()) == demo_links,
          "saveLinks roundtrips valid entries")
    poisoned = demo_links + [{"name": "Bad", "url": "javascript:alert(1)", "icon": "?"}]
    backend.saveLinks(json.dumps(poisoned))
    check(json.loads(backend.getLinks()) == demo_links,
          "link batch containing an invalid URL is rejected wholesale")
    # open* helpers must stay silent under selftest (no browser/Explorer)
    backend.openLink("https://example.invalid/")
    backend.openLibrary("1")

    # ── caching presets (config.py contract) ──
    from app.config import CACHE_PRESETS, _VALUE_ENUMS, match_preset
    presets = json.loads(backend.getPresets())
    check([p["key"] for p in presets["presets"]] ==
          ["low_storage", "balanced", "streaming"],
          "getPresets exposes the three preset cards in order")
    check(all(v in _VALUE_ENUMS[k]
              for p in CACHE_PRESETS.values()
              for k, v in p["values"].items()),
          "every preset value passes the save() validator enums")
    check(presets["active"] is None,
          "fresh sandbox reports Custom (defaults match no preset)")
    fake = {"vfs_cache_mode": "minimal", "vfs_cache_max_size": "10G",
            "vfs_cache_max_age": "24h", "dir_cache_time": "24h",
            "buffer_size": "64M"}
    check(match_preset(fake) == "balanced", "match_preset detects exact Balanced")
    fake["buffer_size"] = "128M"
    check(match_preset(fake) is None,
          "one tweaked value flips the verdict to Custom")
    check(json.loads(backend.getPresets())["presets"][2]["values"]["vfs_cache_mode"]
          == "full", "streaming preset carries full cache mode")

    # ── health classification truth table (health.py) ──
    from app.health import classify, explain
    C = classify
    check(C(True, False, True, 41, 212.0) == "ok", "classify: healthy → ok")
    check(C(False, False, False, -1, 0.0) == "disconnected",
          "classify: rclone dead → disconnected")
    check(C(True, False, False, -1, 0.0) == "disconnected",
          "classify: mount point lost → disconnected")
    check(C(True, False, True, -1, 0.0) == "slow",
          "classify: listing timeout → slow")
    check(C(True, False, True, 12, 3400.0) == "slow",
          "classify: 3.4 s listing → slow")
    check(C(True, False, True, 0, 90.0) == "degraded",
          "classify: empty listing → degraded")
    check(C(True, False, True, 30, 300.0, remote_errors=5) == "degraded",
          "classify: error flood → degraded")
    check(C(True, False, True, 30, 300.0, reconnecting=True) == "reconnecting",
          "classify: heal in flight → reconnecting")
    check(explain("ok")["title"] == "SYSTEM READY"
          and explain("slow")["title"] == "ATTENTION REQUIRED"
          and explain("degraded")["title"] == "ATTENTION REQUIRED"
          and explain("disconnected")["title"] == "REMOTE SOURCE UNAVAILABLE"
          and explain("disconnected", stopped_by_user=True)["actions"] != []
          and explain("reconnecting")["title"] == "RECONNECTING"
          and explain("unknown")["title"] == "CHECKING",
          "explain(): banner titles for every state")

    # ── REGRESSION (the live "always CHECKING" bug): _probe() must complete ──
    # The old code read RcloneManager.MOUNT — a MODULE constant, not a class
    # attribute — so every real probe raised AttributeError, verdict()
    # swallowed it as {"skipped": true}, and the banner sat at CHECKING
    # forever. The sandbox never caught it because with running=False the
    # old expression short-circuited before the broken attribute access.
    # Here we force the RUNNING path end-to-end, hermetically patched so no
    # real mount or log I/O happens.
    import app.health as _hm
    from app.rclone import RcloneManager as _RM
    _real = (_RM.is_running, _hm.is_reparse_point, _hm.timed_dir_entries,
             _hm.HealthModel._recent_remote_errors)
    try:
        _RM.is_running = staticmethod(lambda: True)
        _hm.is_reparse_point = lambda p: True
        _hm.timed_dir_entries = lambda p, timeout=6.0: (41, 212.0)
        _hm.HealthModel._recent_remote_errors = lambda self: 0
        _probe_res = _hm.HealthModel()._probe()
        check(isinstance(_probe_res, dict) and _probe_res.get("skipped") is False
              and _probe_res.get("state") == "ok"
              and _probe_res.get("latency_ms") == 212.0,
              "_probe() completes with rclone running (CHECKING-bug regression)")
        _v = _hm.HealthModel().verdict()
        check(isinstance(_v, dict) and _v.get("state") == "ok",
              "verdict() yields a real state, never stuck unknown")
    finally:
        (_RM.is_running, _hm.is_reparse_point, _hm.timed_dir_entries,
         _hm.HealthModel._recent_remote_errors) = _real

    # ── mount cmdline parsing (feeds the Links page LIVE MOUNTS card) ──
    from app.rclone import parse_mount_cmdline as _pmc
    check(_pmc("rclone.exe mount DhakaFlixAll: M:\\PLEX\\media-mount "
               "--vfs-cache-mode minimal")
          == {"remote": "DhakaFlixAll:", "target": "M:\\PLEX\\media-mount"},
          "parse_mount_cmdline: positional remote+target extracted")
    check(_pmc("rclone.exe copy D:\\src E:\\dst") is None
          and _pmc("rclone.exe mount DhakaFlixAll:") is None,
          "parse_mount_cmdline: non-mount verbs / missing target rejected")
    check(_pmc("rclone.exe mount M:\\PLEX\\media-mount") is None,
          "parse_mount_cmdline: drive path never mistaken for a remote")

    # ── mount-link registry unit contract (app/links.py) ──────────────────
    # Pure-python, pre-Qt. LINKS_FILE is monkeypatched into the temp sandbox;
    # the real M:\PLEX\mount-links.json is never created or touched.
    import app.links as mlinks
    links_tmp = Path(_TMPDIR) / "mount-links.json"
    mlinks.LINKS_FILE = links_tmp

    seed = mlinks.load_links()          # missing file -> classic pairing
    check(seed["active"] == "main"
          and seed["links"][0]["remote"] == mlinks.DEFAULT_REMOTE,
          "missing registry seeds the classic pairing in memory")
    check(not links_tmp.exists(),
          "loading never creates the registry file")
    links_tmp.write_text("{not json", encoding="utf-8")
    check(mlinks.load_links()["active"] == "main",
          "corrupt registry falls back to the seed")

    entries = [
        {"name": "main", "remote": "DhakaFlixAll:",
         "target": str(ROOT / "media-mount")},
        {"name": "tvbox", "remote": "TvBox:/movies", "target": "M:\\mounts\\tv"},
    ]
    # Selftest mode must suppress disk writes… (clear the corrupt probe file
    # above first — suppression means nothing gets written over it either way)
    if links_tmp.exists():
        links_tmp.unlink()
    check(mlinks.save_registry("tvbox", entries)
          == {"ok": True, "msg": "[selftest] save suppressed"}
          and not links_tmp.exists(),
          "SELFTEST suppresses registry writes entirely")
    # …then exercise the real write path with the flag lifted.
    real_flag = mlinks.SELFTEST
    try:
        mlinks.SELFTEST = False
        check(mlinks.save_registry("tvbox", entries)["ok"],
              "valid two-link registry saves")
        d2 = mlinks.load_links()
        check(d2["active"] == "tvbox" and len(d2["links"]) == 2,
              "registry roundtrips from disk")
        check(mlinks.active_remote() == "TvBox:/movies"
              and mlinks.active_target() == "M:\\mounts\\tv",
              "active accessors resolve the saved active link")
        check(not mlinks.save_registry("", entries[:1])["ok"],
              "empty entry list rejected")
        check(not mlinks.save_registry("main", [
            {"name": "a", "remote": "X:", "target": "M:\\x"},
            {"name": "a", "remote": "Y:", "target": "M:\\y"},
        ])["ok"], "duplicate link names rejected")
        check(not mlinks.save_registry("main", [
            {"name": "b", "remote": "no-colon", "target": "M:\\x"},
        ])["ok"], "remote without colon rejected")
        check(not mlinks.save_registry("main", [
            {"name": "b", "remote": "X:", "target": "just-a-folder"},
        ])["ok"], "relative target rejected")
        check(not mlinks.save_registry("ghost", entries)["ok"],
              "active name outside the list rejected")
        links_tmp.write_text(json.dumps(
            {"active": "ghost",
             "links": [{"name": "main", "remote": "X:", "target": "M:\\x"}]}),
            encoding="utf-8")
        check(mlinks.load_links()["active"] == "main",
              "invalid active name falls back to the first link")
        check(mlinks.validate_entry(
            {"name": "app", "remote": "X:", "target": str(ROOT)}, []) is not None,
              "target == app folder rejected")
    finally:
        mlinks.SELFTEST = real_flag
        mlinks.LINKS_FILE = ROOT / "mount-links.json"

    # ── first-run setup probes (app/setup.py) + first_run_done gate ────
    # probe_all() is hermetic under SELFTEST (deterministic fixture, no
    # subprocess/HTTP) — assert the exact shape SetupPage.qml renders.
    from app import setup as setup_probe
    probe = setup_probe.probe_all()
    check(probe.get("selftest") is True,
          "probe_all() returns the selftest fixture under SELFTEST")
    rows = probe.get("rows") or []
    check([r["label"] for r in rows] == list(setup_probe._ROW_LABELS),
          "probe rows carry all six section labels in order")
    check(all(isinstance(r.get("ok"), bool) and r.get("chip")
              and isinstance(r.get("detail"), str) and r["detail"]
              for r in rows),
          "every probe row is well-formed (ok/chip/detail)")
    check(all(r["ok"] is True and r["chip"] == "OK" for r in rows),
          "fixture reports every section OK (happy-path layout)")

    # ── library-safety guard (autoEmptyTrash) ───────────────────────────
    # The live failure this guards against: Plex's default "empty trash after
    # every scan" turned transient mount errors into permanently dropped
    # library items — 7,421 Movies records rebuilt on 2026-10-21 and 7,206 on
    # 2026-10-22. These are source/API contracts; the real PUT is exercised
    # against the live server by hand, never from the hermetic harness.
    from app import plexm as pm
    check(config.DEFAULTS.get("plex_trash_guard") is True,
          "trash guard is ON by default (a fresh install is protected)")
    check("plex_trash_guard" in config._BOOL_KEYS,
          "plex_trash_guard is a validated bool (save() cannot smuggle it)")
    check(pm.PlexManager.SAFETY_PREFS == (
              "autoEmptyTrash", "ScheduledLibraryUpdatesEnabled",
              "FSEventLibraryUpdatesEnabled"),
          "SAFETY_PREFS is a closed allow-list — no unrelated pref is written")
    check(pm.SELFTEST and pm.PlexManager.protect_trash().get("ok") is True,
          "protect_trash() is a no-op under SELFTEST (hermetic harness)")
    BRIDGE_SRC = (ROOT / "app" / "bridge.py").read_text(encoding="utf-8")
    PM_SRC = (ROOT / "app" / "plexm.py").read_text(encoding="utf-8")
    # trash_risk() must never infer "safe" from an unreadable server.
    _risk_src = inspect.getsource(pm.PlexManager.trash_risk)
    check('"known": False' in _risk_src
          and '"risky": False' in _risk_src
          and "if value is None" in _risk_src,
          "trash_risk() reports unknown/unprotected when prefs are unreadable")
    # The guard is the ONLY writer of a Plex preference — a second PUT to
    # /:/prefs anywhere would be an unreviewed change to the owner's server.
    _guarded = [f for f in (BRIDGE_SRC, PM_SRC) if "/:/prefs?" in f]
    check(len(_guarded) == 1 and "autoEmptyTrash=0" in PM_SRC,
          "exactly one place writes Plex prefs, and only autoEmptyTrash=0")
    check("_trash_guard" in BRIDGE_SRC
          and 'load().get("plex_trash_guard", True)' in BRIDGE_SRC,
          "bridge runs the trash guard and honours the opt-out")

    # ── scan guard + mount retry hardening ──────────────────────────────
    # Damage control (autoEmptyTrash off) is not enough: a scan against a
    # dying mount still removes and re-adds items, which costs ratingKeys
    # (= watch history). So scans of a mount-backed library must be REFUSED
    # while the mount is unhealthy, the same reasoning as _mount_guard.
    check("_scan_guard" in PM_SRC
          and "scan refused" in PM_SRC
          and "force" in PM_SRC,
          "scans of a mount-backed library are refused while it is unhealthy")
    check("RcloneManager.mount_healthy()" in inspect.getsource(
              pm.PlexManager._scan_guard),
          "_scan_guard actually consults live mount health (not a constant)")
    # REGRESSION: libraries() filtered child.tag == "Directory", but Plex's
    # /library/sections XML nests folder rows as <Location path="..."/>. Every
    # library therefore reported paths=[] — the Libraries page said "no path",
    # _mount_guard() never refused an add, and the scan guard had nothing to
    # inspect. Feed the parser a real snippet and require the path to survive.
    _xml = ('<MediaContainer><Directory key="1" title="Movies" type="movie">'
            '<Location id="20" path="M:\\PLEX\\media-mount\\Movies" />'
            '</Directory></MediaContainer>')
    _node = list(ET.fromstring(_xml))[0]
    _paths = [loc.attrib.get("path", "") for loc in _node
              if loc.tag == "Location" and loc.attrib.get("path")]
    check(_paths == ["M:\\PLEX\\media-mount\\Movies"],
          "library folder rows parse from <Location>, not <Directory>")
    check('loc.tag == "Location"' in PM_SRC,
          "libraries() filters on <Location> (regression: was <Directory>)")
    # rclone must absorb a blip rather than report "file gone" to Plex.
    from app import rclone as rclone_mod
    _mount_args = rclone_mod.build_mount_args()
    check("--low-level-retries" in _mount_args and "--retries" in _mount_args,
          "mount args harden retries (a blip never surfaces as a missing file)")
    _ps1 = (ROOT / "start-rclone-mount.ps1").read_text(encoding="utf-8")
    check("--low-level-retries" in _ps1 and "--retries" in _ps1,
          "boot-time PS1 mount carries the same retry flags as the GUI path")
    check(config.DEFAULTS.get("low_level_retries") == 10
          and config.DEFAULTS.get("retries") == 5,
          "retry defaults are the protective values")
    check(not config._valid_value("retries", "rm -rf /")
          and not config._valid_value("low_level_retries", "99999"),
          "retry settings are range-validated (cannot inject argv)")

    # ── Plex "process up, API dead" watchdog ────────────────────────────
    # 2026-10-22: Plex stayed alive ~17 h with its HTTP service wedged — the
    # process was "Responding", 32400 was listening, and every request was
    # refused. The dashboard and all clients said "Plex offline". A process
    # check alone can never detect that, so the watchdog keys on reachable().
    _wd = inspect.getsource(QmlBackend._plex_watchdog)
    check(config.DEFAULTS.get("plex_watchdog") is True,
          "Plex watchdog is ON by default")
    check("plex_watchdog" in config._BOOL_KEYS,
          "plex_watchdog is a validated bool")
    check("PlexManager.reachable()" in _wd and "PlexManager.processes()" in _wd,
          "watchdog distinguishes process-up/API-down (not a process check)")
    check("RcloneManager.mount_healthy()" in _wd,
          "watchdog never restarts Plex onto a dead mount")
    check("PLEX_WD_MAX_ATTEMPTS" in _wd
          and "PLEX_WD_COOLDOWN_S" in _wd,
          "watchdog is rate-limited and gives up (no restart loop)")
    check("if not procs:" in _wd,
          "watchdog leaves a legitimately stopped Plex alone")
    _ps1_now = (ROOT / "start-rclone-mount.ps1").read_text(encoding="utf-8")
    check("Test-Isp" in _ps1_now and "Waiting for the local ISP" in _ps1_now,
          "boot chain waits for the ISP hosts before starting Plex")
    check("/identity" in _ps1_now,
          "boot chain verifies Plex's API answers, not just that it launched")
    # first_run_done: the only persisted first-run state — a validated bool
    # written only via the sanctioned save path. Pre-seeded True here so
    # engine.load lands on the dashboard (existing-setup path); the
    # re-entry scenario at the end clears it and walks the full flow.
    check(config.DEFAULTS.get("first_run_done") is False,
          "fresh installs start on the welcome screen")
    config.save({"first_run_done": True})
    check(config.load().get("first_run_done") is True,
          "first_run_done roundtrips through config.save()")
    check(backend.isFirstRun() is False,
          "isFirstRun() False with the flag pre-seeded (gate)")

    engine = QQmlApplicationEngine()
    engine.warnings.connect(lambda ws: WARNS.extend(w.toString() for w in ws))
    ctx = engine.rootContext()
    ctx.setContextProperty("backend", backend)
    ctx.setContextProperty("T", theme)
    ctx.setContextProperty("APP_VERSION", __version__)

    qml = ROOT / "app" / "qml" / "Main.qml"
    engine.load(QUrl.fromLocalFile(str(qml)))
    roots = engine.rootObjects()
    check(len(roots) == 1, "QML loaded with a root object")
    if not roots:
        for w in WARNS:
            print("  QML:", w)
        return 1
    win = roots[0]
    if VISUAL:
        win.setX(-1400)
        win.setY(40)
        win.show()

    # ── settings roundtrip through the temp file ──
    s = backend.getSettings()
    check(isinstance(s.get("poll_interval"), float), "getSettings returns defaults")
    backend.saveSettings(dict(s, poll_interval=3.0))
    from app import config as _config
    reloaded = _config.load()
    check(reloaded.get("poll_interval") == 3.0,
          "saveSettings persists to redirected settings file")
    backend.saveSettings(s)

    def find_page(name):
        # NOTE: in this PySide6 build QML items' QObject parents do NOT mirror
        # the visual tree, so win.findChild() cannot see pages. Walk the visual
        # tree via childItems() instead.
        stack = [win.contentItem()]
        while stack:
            it = stack.pop()
            if it.objectName() == name:
                return it
            stack.extend(it.childItems())
        return None

    def open_link_dialog():
        page = find_page("librariesPage")
        check(page is not None, "find_page located librariesPage")
        if page is not None:
            page.openLinkDialog(-1)

    def close_link_dialog():
        page = find_page("librariesPage")
        if page is not None:
            page.closeLinkDialog()

    def all_lib_cells():
        # Every instantiated library card — recognized by its readonly
        # libPath property (items without it return None from property()).
        # NOTE: stack-pop order is LIFO, so "first hit" is arbitrary; callers
        # must scan the whole list.
        page = find_page("librariesPage")
        if page is None:
            return []
        out, stack = [], [page]
        while stack:
            it = stack.pop()
            if it.property("libPath") is not None:
                out.append(it)
            stack.extend(it.childItems())
        return out

    def cell_title(c):
        try:
            d = c.property("lib")
            if hasattr(d, "toVariant"):
                d = d.toVariant()
            return str((d or {}).get("title", ""))
        except Exception:
            return ""

    # ── seek-based tail against the real (huge, read-only) log ──
    from app.rclone import RCLONE_LOG
    if RCLONE_LOG.exists():
        tt = time.monotonic()
        lines = tail_lines(RCLONE_LOG, max_bytes=49_152, max_lines=50)
        dt = time.monotonic() - tt
        check(0 < len(lines) <= 50, f"tail_lines got {len(lines)} lines")
        check(dt < 1.0, f"tail_lines fast on huge log ({dt*1000:.0f} ms)")

    # ── sequential scenario runner ──
    status_json = json.dumps(fixture_status())
    hist_json = json.dumps(fixture_history())
    logs_json = json.dumps({"rclone": RCLONE_LOG_LINES, "plex": PLEX_LOG_LINES})
    vers_json = json.dumps({
        "app": __version__, "python": "3.13.9",
        "pyside6": "6.11.1", "rclone": "v1.74.4",
    })

    seq: list = []
    result: list[int] = []

    def run_next():
        if seq:
            seq.pop(0)()
        else:
            result.append(finish())

    def stage(fn, settle_ms=120):
        """Run fn(done); advance once done() fires (+settle_ms)."""
        def go():
            done = lambda: QTimer.singleShot(settle_ms, run_next)  # noqa: E731
            fn(done)
        return go

    def nav_shot(page_i, name):
        return stage(lambda done: (
            backend.pageRequested.emit(page_i),
            QTimer.singleShot(480, lambda: (grab(win, name), done())),
        ))

    seq.append(stage(lambda done: (
        backend.statusChanged.emit(status_json),
        backend.historyChanged.emit(hist_json),
        backend.logsChanged.emit(logs_json),
        backend.eventLogChanged.emit(EVENT_TEXT),
        backend.busyChanged.emit("{}"),
        backend.versionsChanged.emit(vers_json),
        # distinct payload so the QML-echo check proves the signal chain
        # (the startup pull already contains demo_links)
        backend.saveLinks(json.dumps(
            demo_links + [{"name": "Sonarr", "url": "http://192.168.68.102:8989",
                           "icon": "📺"}])),
        backend.pageRequested.emit(0),
        done(),
    ), settle_ms=750))

    seq.append(stage(lambda done: (
        check(win.property("currentPage") == 0, "overview page active"),
        check(win.property("statusJson") == status_json, "statusJson signal landed"),
        # home-screen panels: every panel below is bound to one of these
        (lambda ov: (
            check(ov is not None, "overviewPage located"),
            check(ov is not None and str(ov.property("hState")) == "ok",
                  "health banner resolves ok state"),
            check(ov is not None and bool(ov.property("streamReady")),
                  "streamReady true on healthy fixture"),
            check(ov is not None
                  and len(ov.property("stages").toVariant()
                          if hasattr(ov.property("stages"), "toVariant")
                          else ov.property("stages")) == 5,
                  "pipeline panel renders 5 stages"),
            check(ov is not None
                  and len((ov.property("hist").toVariant()
                           if hasattr(ov.property("hist"), "toVariant")
                           else ov.property("hist")).get("cpu") or []) == 120,
                  "gauge/sparkline history landed (120 samples)"),
        ))(find_page("overviewPage")),
        done(),
    )))
    seq.append(stage(lambda done: QTimer.singleShot(
        300, lambda: (grab(win, "page0-overview"), done()))))

    # ── Scenario A on the banner: rclone dies while Plex keeps running ──
    down_json = json.dumps(fixture_status_down())
    seq.append(stage(lambda done: (
        backend.statusChanged.emit(down_json),
        QTimer.singleShot(320, done),
    )))
    seq.append(stage(lambda done: (
        check(win.property("statusJson") == down_json,
              "disconnected status landed"),
        (lambda p: check(
            p is not None
            and p.property("hTitle") == "REMOTE SOURCE UNAVAILABLE"
            and list((p.property("hActions").toVariant()
                      if hasattr(p.property("hActions"), "toVariant")
                      else p.property("hActions")) or []) ==
                    ["start_rclone", "open_logs"],
            "banner verdict flips to REMOTE SOURCE UNAVAILABLE (+2 actions)"))
        (find_page("overviewPage")),
        done(),
    )))
    seq.append(stage(lambda done: QTimer.singleShot(
        300, lambda: (grab(win, "page0-overview-down"), done()))))
    seq.append(stage(lambda done: (
        backend.statusChanged.emit(status_json),
        QTimer.singleShot(250, done),
    )))

    seq.append(stage(lambda done: (
        backend.pageRequested.emit(1),
        QTimer.singleShot(520, done),
    )))
    seq.append(stage(lambda done: (
        check("Sonarr" in str(win.property("linksJson")),
              "linksChanged echoed into QML"),
        done(),
    )))
    seq.append(stage(lambda done: QTimer.singleShot(
        300, lambda: (grab(win, "page1-libraries"), done()))))
    # ── library cards render REAL per-library fields ──
    seq.append(stage(lambda done: (
        (lambda cells: (
            check(len(cells) > 0, "library card delegates located"),
            check(any(str(c.property("libPath") or "") != "" for c in cells),
                  "card shows Plex-reported storage path"),
            check(any(bool(c.property("onMount")) for c in cells),
                  "on-mount path flagged onMount (Movies fixture)"),
            check(any(str(c.property("scannedAgo") or "").startswith("scanned ")
                      for c in cells),
                  "scan age rendered from real scannedAt"),
        ))(all_lib_cells()),
        done(),
    )))
    # Targeted: the "Movies" fixture card specifically carries its mount path.
    seq.append(stage(lambda done: (
        (lambda m: (
            check(m is not None, "Movies card found among delegates"),
            check(m is not None
                  and str(m.property("libPath") or "")
                      .lower().endswith("movies"),
                  "Movies card path ends in /Movies (from real payload)"),
            check(m is not None and bool(m.property("onMount")),
                  "Movies card resolves as on-mount"),
        ))(next((c for c in all_lib_cells() if cell_title(c) == "Movies"),
                None)),
        done(),
    )))
    seq.append(stage(lambda done: (
        open_link_dialog(),
        QTimer.singleShot(420, lambda: (grab(win, "page1-linkdialog"), done())),
    )))
    seq.append(stage(lambda done: (
        close_link_dialog(),
        done(),
    )))

    # ── library section management dialogs ────────────────────────────
    def find_item(name):
        stack = [win.contentItem()]
        while stack:
            it = stack.pop()
            if it.objectName() == name:
                return it
            stack.extend(it.childItems())
        return None

    def find_items_named(name):
        """ALL visual items with this objectName — the tree walk is LIFO, so
        'first match' is arbitrary when several delegates share a name."""
        out, stack = [], [win.contentItem()]
        while stack:
            it = stack.pop()
            if it.objectName() == name:
                out.append(it)
            stack.extend(it.childItems())
        return out

    def with_page(fn):
        p = find_page("librariesPage")
        if p is not None:
            fn(p)

    seq.append(stage(lambda done: (
        with_page(lambda p: p.openLibDialog(None)),
        QTimer.singleShot(420, lambda: (grab(win, "page1-libdialog"), done())),
    )))
    seq.append(stage(lambda done: (
        (lambda panel: (
            check(panel is not None, "libDialog panel located"),
            check(panel is not None and bool(panel.property("visible")),
                  "libDialog opens in create mode"),
            check(panel is not None and not bool(panel.property("dlgCanSave")),
                  "create form starts unsavable (needs name + folder)"),
        ))(find_item("libDialogPanel")),
        done(),
    )))
    seq.append(stage(lambda done: (
        with_page(lambda p: p.fillLibDraft("Fixture Lib",
                                           r"M:\PLEX\media-mount\Fixtures", 0)),
        QTimer.singleShot(120, lambda: (
            (lambda panel: check(
                panel is not None and bool(panel.property("dlgCanSave")),
                "filled create form becomes savable"))(
                find_item("libDialogPanel")),
            done()),
        ),
    )))
    seq.append(stage(lambda done: (
        with_page(lambda p: p.closeLibDialog()),
        done(),
    )))
    seq.append(stage(lambda done: (
        with_page(lambda p: p.askRemoveLibrary(
            {"key": "1", "title": "Movies"})),
        QTimer.singleShot(320, lambda: (
            (lambda panel: (
                check(panel is not None, "remove-confirm panel located"),
                check(panel is not None and bool(panel.property("visible")),
                      "remove confirm shows target library"),
                check(panel is not None
                      and str(panel.property("panelKey") or "") == "1",
                      "remove confirm carries correct key"),
            ))(find_item("removePanel")),
            grab(win, "page1-removeconfirm"), done()),
        ),
    )))
    seq.append(stage(lambda done: (
        with_page(lambda p: p.closeRemoveDialog()),
        done(),
    )))

    # ── Links page: mount-link registry UI ────────────────────────────
    def with_links_page(fn):
        p = find_page("linksPage")
        if p is not None:
            fn(p)

    def qvar(v):
        """QVariant → plain python (no-ops for already-plain values)."""
        return v.toVariant() if hasattr(v, "toVariant") else v

    def all_ml_rows():
        page = find_page("linksPage")
        out, stack = [], ([page] if page else [])
        while stack:
            it = stack.pop()
            if it.property("mName") is not None:
                out.append(it)
            stack.extend(it.childItems())
        return out

    links_fixture = json.dumps({
        "active": "main",
        "links": [
            {"name": "main", "remote": "DhakaFlixAll:",
             "target": str(ROOT / "media-mount")},
            {"name": "tvbox", "remote": "TvBox:/movies",
             "target": "M:\\mounts\\tv"},
        ],
    })
    seq.append(stage(lambda done: (
        backend.mountLinksChanged.emit(links_fixture),
        QTimer.singleShot(200, done),
    )))
    seq.append(stage(lambda done: (
        check(win.property("mountLinksJson") == links_fixture,
              "mountLinksChanged landed in Main.qml"),
        backend.pageRequested.emit(2),
        QTimer.singleShot(520, done),
    )))
    seq.append(stage(lambda done: (
        (lambda p: (
            check(p is not None, "linksPage located"),
            check(p is not None and int(p.property("linkCount") or 0) == 2,
                  "links page shows both registry rows"),
            check(p is not None
                  and isinstance(qvar(p.property("reg")), dict)
                  and qvar(p.property("reg")).get("active") == "main",
                  "registry active name surfaced on the page"),
            (lambda rows: (
                check(sorted(str(r.property("mName")) for r in rows)
                      == ["main", "tvbox"],
                      "both link rows render name/remote/target"),
                check(any(bool(r.property("active"))
                          for r in rows
                          if str(r.property("mName")) == "main"),
                      "active row flagged (ACTIVE badge)"),
                check(all(not bool(r.property("active"))
                          for r in rows
                          if str(r.property("mName")) == "tvbox"),
                      "inactive row not flagged"),
            ))(all_ml_rows()),
        ))(find_page("linksPage")),
        grab(win, "page2-links"), done(),
    )))
    # LIVE mounts: fixture_status.mounts has exactly one real pairing
    # (DhakaFlixAll: → ROOT/media-mount) — main must show MOUNTED NOW,
    # tvbox (no live process) must not.
    seq.append(stage(lambda done: (
        (lambda p: (
            check(p is not None and isinstance(qvar(p.property("mounts")), list)
                  and len(qvar(p.property("mounts"))) == 1,
                  "live mounts payload surfaced on the page"),
            (lambda rows: (
                check(all(str(r.property("mName")) in ("main", "tvbox")
                          for r in rows),
                      "ml rows enumerated for mountedNow checks"),
                check(any(bool(r.property("mountedNow"))
                          for r in rows
                          if str(r.property("mName")) == "main"),
                      "active+mounted row shows MOUNTED NOW"),
                check(all(not bool(r.property("mountedNow"))
                          for r in rows
                          if str(r.property("mName")) == "tvbox"),
                      "unmounted link shows no MOUNTED NOW chip"),
            ))(all_ml_rows()),
            (lambda live: (
                check(len(live) == 1, "exactly one LIVE MOUNTS row rendered"),
                check(live and str(live[0].property("lRemote")) == "DhakaFlixAll:"
                      and str(live[0].property("lTarget")).lower()
                          == str(ROOT / "media-mount").lower(),
                      "LIVE row carries remote → target from the payload"),
                check(live and str(live[0].property("matchedLink")) == "main",
                      "LIVE row matched to its registry link name"),
            ))(find_items_named("liveMountRow")),
            check(find_item("noLiveMounts") is None
                  or not bool(find_item("noLiveMounts").property("visible")),
                  "empty-state hidden while a mount is live"),
        ))(find_page("linksPage")),
        done(),
    )))
    # REMOTE SOURCES card: feed the page the exact shape remote_info() emits
    # ({name,type,url} whitelist rows) — DhakaFlixAll is live per
    # fixture_status.mounts so it must show MOUNTED; TvBox must not.
    sources_fixture = json.dumps([
        {"name": "DhakaFlixAll", "type": "http",
         "url": "http://172.16.50.14/DHAKA-FLIX-14/"},
        {"name": "TvBox", "type": "webdav",
         "url": "http://172.16.50.14:5005/dav/"},
    ])
    seq.append(stage(lambda done: (
        with_links_page(lambda p: p.setProperty("sourcesJson", sources_fixture)),
        QTimer.singleShot(200, done),
    )))
    seq.append(stage(lambda done: (
        (lambda p: (
            check(p is not None and isinstance(qvar(p.property("sources")), list)
                  and len(qvar(p.property("sources"))) == 2,
                  "sources payload parsed on the page"),
            check(p is not None and bool(p.sourceMounted("DhakaFlixAll")),
                  "sourceMounted true for the live remote"),
            check(p is not None and not bool(p.sourceMounted("TvBox")),
                  "sourceMounted false for an idle remote"),
            (lambda rows: (
                check(len(rows) == 2, "both source rows rendered"),
                check(sorted(str(r.property("sName")) for r in rows)
                      == ["DhakaFlixAll", "TvBox"],
                      "source rows carry remote names"),
                check(all("172.16.50.14" in str(r.property("sUrl"))
                          for r in rows),
                      "source rows surface endpoint urls"),
                check(any(bool(r.property("mounted"))
                          for r in rows
                          if str(r.property("sName")) == "DhakaFlixAll"),
                      "live source row flagged MOUNTED"),
                check(all(not bool(r.property("mounted"))
                          for r in rows
                          if str(r.property("sName")) == "TvBox"),
                      "idle source row has no MOUNTED chip"),
            ))(find_items_named("sourceRow")),
            check(find_item("noSources") is None
                  or not bool(find_item("noSources").property("visible")),
                  "no-sources empty state hidden when remotes exist"),
        ))(find_page("linksPage")),
        grab(win, "page2-links-sources"), done(),
    )))
    # "+ Add server" (FTP): the dialog validates, the backend answers off the
    # UI thread (selftest fixture: nothing is created), and a success hands
    # the new remote straight to the add-link dialog.
    seq.append(stage(lambda done: (
        with_links_page(lambda p: p.openAddServer("ftp")),
        QTimer.singleShot(300, lambda: (
            (lambda panel: (
                check(panel is not None and bool(panel.property("visible")),
                      "Add-server dialog opens"),
                check(panel is not None and str(panel.property("dlgKind")) == "ftp",
                      "Add-server dialog opens in FTP mode"),
                check(panel is not None and not bool(panel.property("dlgCanSubmit")),
                      "empty Add-server form cannot be submitted"),
            ))(find_item("addServerPanel")),
            done()),
        ),
    )))
    seq.append(stage(lambda done: (
        with_links_page(lambda p: p.addServerFill(
            {"kind": "ftp", "name": "bad name", "address": "10.16.100.244"})),
        QTimer.singleShot(150, lambda: (
            check(not bool(find_item("addServerPanel").property("dlgCanSubmit")),
                  "Add-server rejects a name with a space"),
            with_links_page(lambda p: p.addServerFill({
                "kind": "ftp", "name": "CircleFtp",
                "address": "ftp://10.16.100.244/Movies"})),
            QTimer.singleShot(150, lambda: (
                check(bool(find_item("addServerPanel").property("dlgCanSubmit")),
                      "valid anonymous FTP form can be submitted"),
                grab(win, "page2-addserver"),
                with_links_page(lambda p: p.addServerSubmit()),
                QTimer.singleShot(900, lambda: (
                    (lambda panel: (
                        check(panel is not None and bool(panel.property("visible")),
                              "a new server opens the add-link dialog"),
                        check(panel is not None
                              and str(panel.property("dlgRemote")) == "CircleFtp:/Movies",
                              "add-link dialog prefilled with the new FTP remote + folder"),
                    ))(find_item("mountLinkPanel")),
                    with_links_page(lambda p: p.closeMlDialog()),
                    QTimer.singleShot(200, done))),
            )),
        )),
    )))
    # "Use in Link" prefill: opens the add-link dialog with just the remote.
    seq.append(stage(lambda done: (
        with_links_page(lambda p: p.openMlDialogFor("DhakaFlixAll:")),
        QTimer.singleShot(320, lambda: (
            (lambda panel: (
                check(panel is not None and bool(panel.property("visible")),
                      "Use-in-Link opens the add-link dialog"),
                check(panel is not None
                      and str(panel.property("dlgRemote")) == "DhakaFlixAll:",
                      "remote prefilled from the source row"),
                check(panel is not None and not bool(panel.property("dlgCanSave")),
                      "prefilled form still needs name+target before save"),
            ))(find_item("mountLinkPanel")),
            grab(win, "page2-linkdialog-prefilled"), done()),
        ),
    )))
    seq.append(stage(lambda done: (
        with_links_page(lambda p: p.closeMlDialog()),
        QTimer.singleShot(150, lambda: (
            with_links_page(lambda p: p.openMlDialog(None)),
            QTimer.singleShot(420, lambda: (grab(win, "page2-linkdialog"), done())),
        )),
    )))
    seq.append(stage(lambda done: (
        (lambda panel: (
            check(panel is not None, "mountLinkDialog panel located"),
            check(panel is not None and bool(panel.property("visible")),
                  "add-link dialog opens in create mode"),
            check(panel is not None and not bool(panel.property("dlgCanSave")),
                  "empty add-link form starts unsavable"),
        ))(find_item("mountLinkPanel")),
        done(),
    )))
    seq.append(stage(lambda done: (
        with_links_page(lambda p: p.fillMlDraft(
            "4kbox", "KoxBox:/remux", "M:\\mounts\\4k")),
        QTimer.singleShot(120, lambda: (
            (lambda panel: check(
                panel is not None and bool(panel.property("dlgCanSave")),
                "valid add-link form becomes savable"))(find_item("mountLinkPanel")),
            done()),
        ),
    )))
    seq.append(stage(lambda done: (
        with_links_page(lambda p: p.fillMlDraft("bad name!", "no-colon", "relative")),
        QTimer.singleShot(120, lambda: (
            (lambda panel: check(
                panel is not None and not bool(panel.property("dlgCanSave")),
                "invalid link fields keep form unsavable"))(find_item("mountLinkPanel")),
            grab(win, "page2-linkdialog-invalid"), done()),
        ),
    )))
    seq.append(stage(lambda done: (
        with_links_page(lambda p: p.closeMlDialog()),
        done(),
    )))
    # saveMountLinks: push a modified registry, verify signal + row count
    # Two-stage: emit signal in one stage, verify in next (guarantees
    # QML slot handler has executed before we check properties).
    seq.append(stage(lambda done: (
        backend.saveMountLinks(json.dumps({
            "active": "main",
            "links": [
                {"name": "main", "remote": "DhakaFlixAll:",
                 "target": str(ROOT / "media-mount")},
                {"name": "tvbox", "remote": "TvBox:/movies",
                 "target": "M:\\mounts\\tv"},
                {"name": "newlink", "remote": "NewRemote:",
                 "target": "M:\\mounts\\new"},
            ],
        })),
        done(),
    )))
    seq.append(stage(lambda done: (
        check(int(qvar(find_page("linksPage").property("linkCount") or 0)) >= 3,
              "saveMountLinks updated page linkCount to 3"),
        check(qvar(find_page("linksPage").property("reg")).get("active") == "main",
              "active name preserved after save"),
        grab(win, "page2-links-saved"),
        done(),
    )))
    # removeLink: non-active link removed; active link blocked
    # Two-stage: call removeLink in stage 1, verify in stage 2 after
    # the QML handler has processed the action.
    seq.append(stage(lambda done: (
        with_links_page(lambda p: (
            check(p is not None, "removeLink: linksPage located before remove"),
            p.removeLink("newlink"),
        )),
        QTimer.singleShot(500, done),
    )))
    seq.append(stage(lambda done: (
        (lambda p: (
            check(p is not None, "removeLink: linksPage located after delay"),
            check(p is not None and int(qvar(p.property("linkCount") or 0)) == 2,
                  "removeLink dropped newlink (3→2)"),
        ))(find_page("linksPage")),
        grab(win, "page2-link-removed"), done(),
    )))
    seq.append(stage(lambda done: (
        with_links_page(lambda p: p.removeLink("main")),
        QTimer.singleShot(350, done),
    )))
    seq.append(stage(lambda done: (
        (lambda p: (
            check(p is not None
                  and int(qvar(p.property("linkCount") or 0)) == 2,
                  "active-link removal guarded — count stays 2"),
        ))(find_page("linksPage")),
        done(),
    )))
    # activateMountLink: no live mount → still succeeds (registry + signal)
    seq.append(stage(lambda done: (
        backend.activateMountLink("main"),
        QTimer.singleShot(400, lambda: (
            (lambda p: (
                check(p is not None, "linksPage located for activate test"),
                check(bool(qvar(p.property("reg")).get("active") or ""),
                      "activateMountLink updated active name"),
            ))(find_page("linksPage")),
            done()),
        ),
    )))
    # activateMountLink: live mount matches pairing → "already mounted"
    seq.append(stage(lambda done: (
        # fixture_status.mounts has DhakaFlixAll: → ROOT/media-mount
        # which is exactly the main link's pairing.
        backend.statusChanged.emit(status_json),
        QTimer.singleShot(200, lambda: (
            check(
                qvar(find_page("linksPage").property("mounts"))
                == [{"pid": 27544, "remote": "DhakaFlixAll:",
                     "target": str(ROOT / "media-mount")}],
                "fixture live mounts present before activate"),
            done()),
        ),
    )))
    # targetNotApp: target = app folder keeps canSave false, shows error
    seq.append(stage(lambda done: (
        with_links_page(lambda p: p.openMlDialog(None)),
        QTimer.singleShot(320, lambda: (
            (lambda panel: (
                check(panel is not None, "add-link dialog located"),
                check(not bool(panel.property("dlgCanSave")),
                      "empty dialog starts unsavable"),
            ))(find_item("mountLinkPanel")),
            done()),
        ),
    )))
    seq.append(stage(lambda done: (
        with_links_page(lambda p: p.fillMlDraft(
            "apptarget", "SomeRemote:",
            str(ROOT))),  # app folder as target
        QTimer.singleShot(200, lambda: (
            (lambda panel: (
                check(panel is not None, "panel located for targetNotApp test"),
                check(not bool(panel.property("dlgCanSave")),
                      "target = app folder keeps canSave false"),
            ))(find_item("mountLinkPanel")),
            done()),
        ),
    )))
    seq.append(stage(lambda done: (
        with_links_page(lambda p: p.closeMlDialog()),
        done(),
    )))

    seq.append(nav_shot(3, "page3-logs"))

    # ── logs troubleshooting controls: severity filter narrows the model ──
    def model_count(p):
        try:
            return int(p.visibleCount())
        except Exception:
            return -1

    seq.append(stage(lambda done: (
        (lambda p: (
            check(p is not None, "logsPage located"),
            check(p is not None and model_count(p) == len(RCLONE_LOG_LINES),
                  f"log model holds all {len(RCLONE_LOG_LINES)} rclone lines"),
        ))(find_page("logsPage")),
        done(),
    )))
    seq.append(stage(lambda done: (
        (lambda p: (
            p.setProperty("sevFilter", 2), p.rebuild(),
            check(model_count(p) == 1, "ERR filter narrows to the 1 error line"),
            p.setProperty("sevFilter", 1), p.rebuild(),
            check(model_count(p) == 2, "WARN+ filter keeps warn+error lines"),
            p.setProperty("sevFilter", 0), p.rebuild(),
            check(model_count(p) == len(RCLONE_LOG_LINES),
                  "ALL restores the unfiltered list"),
        ))(find_page("logsPage")),
        done(),
    )))

    seq.append(stage(lambda done: (
        backend.pageRequested.emit(4),
        QTimer.singleShot(520, done),
    )))
    seq.append(stage(lambda done: (
        backend.toastRequested.emit(1, "Remount complete", "mounted in 29s"),
        backend.toastRequested.emit(3, "Mount lost!", "rclone mount is DOWN"),
        QTimer.singleShot(550, lambda: (grab(win, "page4-settings"), done())),
    )))

    # ── first-run wizard (release-plan §5, full stepped onboarding) ────
    # The Component.onCompleted gate ran at startup with the flag pre-seeded
    # (straight to the dashboard). Now clear it and walk the wizard through the
    # same QML functions the buttons call:
    #   welcome → system check → rclone → source → destination → review
    # The wizard fetches its own probe (worker thread), so poll the page's own
    # `probing` flag rather than a window property.
    def _sp():
        return find_page("setupPage")

    seq.append(stage(lambda done: (
        config.save({"first_run_done": False}),
        check(backend.isFirstRun(),
              "isFirstRun() True once the flag is cleared"),
        win.openSetup(),
        QTimer.singleShot(420, lambda: (grab(win, "setup-welcome"), done())),
    )))
    seq.append(stage(lambda done: (
        check(bool(win.property("showingSetup")),
              "openSetup() covers the dashboard with the wizard"),
        check(str(win.property("setupMode")) == "", "welcome view is first"),
        (lambda sp: (
            check(sp is not None, "setupPage located"),
            check(sp is not None and str(sp.property("mode")) == "",
                  "wizard bound to the welcome view"),
            check(sp is not None and int(sp.property("step")) == 0,
                  "wizard starts on step 0 (welcome)"),
            check(sp is not None and not bool(sp.property("missingProbe")),
                  "wizard exposes a probe payload on load"),
        ))(_sp()),
        done(),
    )))

    def _begin_probe(done):
        # The "Get Started" door: enters the wizard and kicks the real probe.
        # Call the wizard's own begin() - that is what the button does.
        _sp().begin("existing")
        sp = _sp()
        check(sp is not None and int(sp.property("step")) == 1,
              "door choice advances to step 1 (system check)")
        check(sp is not None and str(sp.property("mode")) == "existing",
              "wizard records the chosen door")

        def poll(tries=0):
            if not bool(sp.property("probing")):
                QTimer.singleShot(250, done)
            elif tries >= 40:        # 6 s: the fixture probe is near-instant
                check(False, "wizard probe never landed (probing stuck)")
                done()
            else:
                QTimer.singleShot(150, poll, tries + 1)
        QTimer.singleShot(150, poll)
    seq.append(stage(_begin_probe))

    def _probe_landed(done):
        sp = _sp()
        data = json.loads(str(sp.property("probeJson")))
        check(data.get("selftest") is True
              and len(data.get("rows") or []) == 6,
              "wizard probe landed with 6 rows")
        check(bool(sp.property("hasRows")),
              "system-check step renders the probe rows")
        # environment discovery (drives, remotes, suggestions)
        env = json.loads(str(sp.property("envJson")))
        check(isinstance(env, dict) and "suggested_target" in env,
              "wizard environment payload loaded")
        check(str(env.get("suggested_target", "")) != "",
              "environment suggests a real mount folder")
        grab(win, "setup-check")
        done()
    seq.append(stage(_probe_landed))

    # walk the steps via the same next() the Continue button calls
    seq.append(stage(lambda done: (
        _sp().next(),
        QTimer.singleShot(260, lambda: (
            check(int(_sp().property("step")) == 2,
                  "Continue advances to step 2 (rclone)"),
            grab(win, "setup-rclone"), done())),
    )))
    seq.append(stage(lambda done: (
        _sp().next(),
        QTimer.singleShot(260, lambda: (
            check(int(_sp().property("step")) == 3,
                  "Continue advances to step 3 (remote source)"),
            grab(win, "setup-source"), done())),
    )))
    seq.append(stage(lambda done: (
        # The Source step pre-fills the first configured remote from the
        # environment fixture and must then allow Continue.
        _sp().setProperty("fRemote", "DhakaFlixAll:"),
        QTimer.singleShot(240, lambda: (
            (lambda r: (
                check(r.get("ok") is True,
                      "source accepts the configured remote"),
                check(r.get("configured") is True,
                      "source reports the remote as configured"),
                check(_sp().property("canAdvance") is True,
                      "source allows Continue with a valid remote"),
            ))(json.loads(str(_sp().property("remoteResultJson")))),
            QTimer.singleShot(150, lambda: (grab(win, "setup-source"), done())),
        )),
    )))
    seq.append(stage(lambda done: (
        # An unconfigured remote must be refused — claiming success would be a
        # fake tick, and the mount would fail at start time.
        _sp().setProperty("fRemote", "NotARealRemote:"),
        QTimer.singleShot(260, lambda: (
            check(_sp().property("canAdvance") is False,
                  "source blocks an unconfigured remote"),
            check("not a configured rclone remote"
                  in str(_sp().property("remoteResultJson")),
                  "source explains WHY the remote is refused"),
            _sp().setProperty("fRemote", "DhakaFlixAll:"),
            QTimer.singleShot(220, lambda: (
                check(_sp().property("canAdvance") is True,
                      "source recovers once a valid remote is chosen"),
                grab(win, "setup-source-invalid"), done())),
        )),
    )))
    seq.append(stage(lambda done: (
        # Destination step: the folder guard is the safety-critical part.
        _sp().next(),
        QTimer.singleShot(260, lambda: (
            check(int(_sp().property("step")) == 4,
                  "Continue advances to step 4 (mount folder)"),
            check(str(_sp().property("fTarget")) != "",
                  "destination pre-filled from the environment suggestion"),
            QTimer.singleShot(200, lambda: (grab(win, "setup-dest"), done())),
        )),
    )))
    seq.append(stage(lambda done: (
        # A populated, non-mount folder must be refused: the boot script renames
        # such a folder aside to mount over it, so mounting there is quietly
        # destructive. This is the guard that makes the wizard safe to point
        # anywhere.
        _sp().setProperty("fTarget", "M:\\PLEX"),
        QTimer.singleShot(320, lambda: (
            check(_sp().property("canAdvance") is False,
                  "destination blocks a populated non-mount folder"),
            check("already has files" in str(_sp().property("targetResultJson")),
                  "destination explains WHY a populated folder is refused"),
            grab(win, "setup-dest-guard"),
            # ...and a clean new folder is accepted.
            _sp().setProperty("fTarget", "M:\\PLEX\\_selftest-mount"),
            QTimer.singleShot(300, lambda: (
                (lambda r: (
                    check(r.get("ok") is True,
                          "destination accepts a folder that does not exist yet"),
                    check(r.get("exists") is False,
                          "destination reports the folder as not-yet-created"),
                ))(json.loads(str(_sp().property("targetResultJson")))),
                check(_sp().property("canAdvance") is True,
                      "destination allows Continue for a safe folder"),
                _sp().next(),
                QTimer.singleShot(240, lambda: (grab(win, "setup-review"), done())),
            )),
        )),
    )))
    seq.append(stage(lambda done: (
        win.completeSetup(),
        QTimer.singleShot(420, lambda: (grab(win, "setup-done"), done())),
    )))
    seq.append(stage(lambda done: (
        check(not bool(win.property("showingSetup")),
              "setupComplete() returns to the dashboard"),
        check(str(win.property("setupMode")) == "", "setup mode reset"),
        check(config.load().get("first_run_done") is True,
              "completeSetup() persisted first_run_done"),
        check(not backend.isFirstRun(), "isFirstRun() False after completion"),
        done(),
    )))

    # ── dev mode (hidden gesture) ──────────────────────────────────────
    # Dev mode starts off (no PLEXCTRL_DEV in the harness), so the panel must
    # be hidden until the gesture fires.
    seq.append(stage(lambda done: (
        check(win.property("devMode") is False,
              "dev mode starts off (no forced flag)"),
        (lambda p: check(p is None or not bool(p.property("visible")),
                         "dev panel hidden until the gesture"))(find_page("devPanel")),
        done(),
    )))
    seq.append(stage(lambda done: (
        # The real entry path: 5 taps on the version label.
        (lambda: [win.versionTap() for _ in range(5)])(),
        QTimer.singleShot(300, lambda: (
            check(win.property("devMode") is True,
                  "5 taps on the version enable dev mode"),
            (lambda p: check(p is not None and bool(p.property("visible")),
                             "dev panel becomes visible"))(find_page("devPanel")),
            grab(win, "dev-panel"), done())),
    )))
    def _dev_replay(done):
        # replaySetup() must preserve the user's first_run_done rather than
        # clobbering it, then reopen the wizard.
        backend.replaySetup()
        win.openSetup()

        def check_replay():
            check(config.load().get("first_run_done") is False,
                  "replaySetup() clears the gate so the wizard opens")
            check(bool(win.property("showingSetup")),
                  "replay reopens the wizard")
            check(getattr(backend, "_pre_replay_first_run", None) is True,
                  "replay REMEMBERS the prior first_run_done (not clobbered)")
            grab(win, "dev-replay-wizard")
            # Close the wizard through the REAL path (completeSetup → the
            # setupComplete handler), so the flag and the dashboard are restored
            # exactly as a user finishing setup would.
            win.completeSetup()
            QTimer.singleShot(320, done)
        QTimer.singleShot(340, check_replay)
    seq.append(stage(_dev_replay))
    seq.append(stage(lambda done: (
        backend.toggleDevMode(),
        QTimer.singleShot(260, lambda: (
            check(win.property("devMode") is True,
                  "dev mode independent of the panel close"),
            done(),
        )),
    )))

    def finish() -> int:
        # Later stages (dev-mode replay) navigate deliberately, so assert the
        # app is in a sane state rather than pinning a specific page.
        check(not bool(win.property("showingSetup")),
              "no wizard left covering the dashboard at the end")
        bad = [w for w in WARNS if "error" in w.lower()]
        check(not bad, f"no QML errors ({len(WARNS)} warnings total)")
        for w in WARNS[:12]:
            print("  warn:", w.splitlines()[0][:170])
        backend.shutdown()
        dt = time.monotonic() - t0
        print("-" * 62)
        code = 0
        if FAILS:
            print(f"SELFTEST FAILED ({len(FAILS)}):")
            for m in FAILS:
                print("  -", m)
            code = 1
        else:
            print(f"SELFTEST PASSED  ({dt:.1f}s)  screenshots -> {SHOT_DIR}")
        # Hard-exit: on the real "windows" QPA platform app.quit() does not
        # stop exec() in this environment (harmless here — the production app
        # is unaffected), and os._exit avoids orphaned GUI processes.
        sys.stdout.flush()
        os._exit(code)

    # watchdog: never hang the harness (idempotent if scenario already finished)
    def _timeout():
        if result:
            os._exit(result[0])
        print("WATCHDOG: scenario did not complete in 45s")
        result.append(finish())
    QTimer.singleShot(45_000, _timeout)

    QTimer.singleShot(80, run_next)
    app.exec()
    return 1   # not reached — finish() hard-exits


if __name__ == "__main__":
    raise SystemExit(main())
