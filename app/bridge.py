"""Qt/QML bridge.

QmlBackend runs one persistent poller thread (no subprocess churn) that
gathers status via fast ctypes calls + tasklist, tails logs by seeking to
the file end, and pushes JSON over signals.  Every long-running action
(start/stop/restart/scan) is dispatched to its own worker thread so the UI
thread never blocks.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import threading
import time
from collections import deque
from pathlib import Path

from PySide6.QtCore import QObject, Property, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication

from . import __version__
from . import config
from .config import ROOT, load
from .health import HealthModel
from .stats import HistoryStore
from .util import (TTLCache, cpu_percent_between, cpu_ticks,
                   disk_stats, hostname, memory_stats, tail_lines,
                   uptime_hours)

# Derived from the environment rather than a hardcoded profile path, so the
# toggle keeps working under any account / relocated profile.
STARTUP_FOLDER = (
    Path(os.environ.get("APPDATA", str(Path.home() / "AppData/Roaming")))
    / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup")
LAUNCHER_VBS = "launch-controller.vbs"
LAUNCHER_SOURCE = ROOT / LAUNCHER_VBS

MOUNT_KEYS = {"vfs_cache_mode", "dir_cache_time", "vfs_cache_max_size",
              "vfs_cache_max_age", "buffer_size", "bwlimit"}

TOAST_INFO, TOAST_SUCCESS, TOAST_WARN, TOAST_ERROR = 0, 1, 2, 3

# Hard wall-clock budget for building a status snapshot (seconds).
# If a call hangs at the OS level (e.g. SMB reparse point, dead share),
# the daemon thread is abandoned after this budget and the UI keeps
# showing the last known good state instead of freezing on "checking".
STATUS_BUILD_BUDGET_S = 10.0

# ── auto-heal tuning ─────────────────────────────────────────────────────
HEAL_COOLDOWN_S = 120.0       # minimum gap between automatic remount attempts
HEAL_MAX_ATTEMPTS = 3         # consecutive failures before demanding a human
HEAL_STABLE_RESET_S = 600.0   # healthy for this long → attempt budget restored
PLEX_GUARD_WAIT_S = 180.0     # how long the trash guard waits for Plex to come up
PLEX_WD_COOLDOWN_S = 300.0    # min gap between Plex watchdog restarts
PLEX_WD_MAX_ATTEMPTS = 3      # give up after this many (reset once healthy)
# ── edge-triggered alert thresholds (real measurements only) ────────────
CACHE_WARN_PCT = 90.0         # rclone VFS cache % of configured cap
DISK_LOW_FREE_GB = 5.0        # M: free space alert
DISK_REARM_FREE_GB = 8.0      # re-arm the disk alert above this level


class Theme(QObject):
    """Theme tokens exposed to QML as context property `T`.

    Every token is an explicit constant Q_PROPERTY declared in the class body
    so PySide6 registers them in the Qt metaobject at class-creation time.

    "Glass" look: the window paints a vertical gradient; panels and controls
    are translucent white overlays (#AARRGGBB strings) so the gradient glows
    through. Solid tokens (bgElevated/bgDialog/bg) remain for elements that
    must stay opaque for readability (handles, dialogs, insets).
    """

    # window base + gradient — "Aurora": lighter indigo-slate, blue/violet light
    bg = Property(str, lambda self: "#1a2238", constant=True)
    bgGradientTop = Property(str, lambda self: "#2c3859", constant=True)
    bgGradientBottom = Property(str, lambda self: "#151c31", constant=True)
    # glass surfaces (translucent white overlays)
    glass = Property(str, lambda self: "#16FFFFFF", constant=True)          # card fill
    glassHover = Property(str, lambda self: "#24FFFFFF", constant=True)
    glassActive = Property(str, lambda self: "#34FFFFFF", constant=True)
    glassBorder = Property(str, lambda self: "#2EFFFFFF", constant=True)
    glassBorderStrong = Property(str, lambda self: "#48FFFFFF", constant=True)
    # solid surfaces
    bgElevated = Property(str, lambda self: "#273252", constant=True)
    bgHover = Property(str, lambda self: "#24FFFFFF", constant=True)
    bgActive = Property(str, lambda self: "#34FFFFFF", constant=True)
    bgDialog = Property(str, lambda self: "#f01d2745", constant=True)
    border = Property(str, lambda self: "#2EFFFFFF", constant=True)
    borderStrong = Property(str, lambda self: "#48FFFFFF", constant=True)
    # text
    fg = Property(str, lambda self: "#f5f8ff", constant=True)
    fgMuted = Property(str, lambda self: "#b3bfdb", constant=True)
    fgDim = Property(str, lambda self: "#7e8cb4", constant=True)
    ink = Property(str, lambda self: "#071022", constant=True)   # text on filled accents
    # accents
    accent = Property(str, lambda self: "#5b8cff", constant=True)
    accentDim = Property(str, lambda self: "#3b5fd9", constant=True)
    success = Property(str, lambda self: "#3ddc97", constant=True)
    successDim = Property(str, lambda self: "#0f9d6a", constant=True)
    warning = Property(str, lambda self: "#ffc857", constant=True)
    warningDim = Property(str, lambda self: "#b07f14", constant=True)
    danger = Property(str, lambda self: "#ff5c7a", constant=True)
    dangerDim = Property(str, lambda self: "#c22e4e", constant=True)
    purple = Property(str, lambda self: "#a78bfa", constant=True)
    purpleDim = Property(str, lambda self: "#6d4fd4", constant=True)

    # ── soft accent washes ────────────────────────────────────────────
    # QML kept re-deriving these inline with Qt.rgba(T.accent.r, T.accent.g,
    # T.accent.b, 0.14) — easy to get subtly wrong, impossible to restyle
    # centrally. Named here so a chip/panel/warning all use the same value.
    accentSoft = Property(str, lambda self: "#265b8cff", constant=True)        # fills
    accentWash = Property(str, lambda self: "#145b8cff", constant=True)        # quieter fills
    successSoft = Property(str, lambda self: "#263ddc97", constant=True)
    warningSoft = Property(str, lambda self: "#26ffc857", constant=True)
    dangerSoft = Property(str, lambda self: "#26ff5c7a", constant=True)
    purpleSoft = Property(str, lambda self: "#26a78bfa", constant=True)

    # ── depth without shaders ─────────────────────────────────────────
    # The MultiEffect blur/shadow path is banned (crash suspect, see Card.qml),
    # so depth has to come from gradients and hairlines. These are the two
    # stops of a top-edge sheen that makes a glass panel read as raised.
    sheenTop = Property(str, lambda self: "#12FFFFFF", constant=True)
    sheenBottom = Property(str, lambda self: "#00FFFFFF", constant=True)
    # Dark inner edge along the bottom of a panel — grounds it without a shadow.
    edgeShade = Property(str, lambda self: "#14000000", constant=True)
    # Hairline used for the ambient grid overlay.
    gridLine = Property(str, lambda self: "#0DFFFFFF", constant=True)

    # metrics / fonts
    radiusCard = Property(int, lambda self: 16, constant=True)
    radiusCtl = Property(int, lambda self: 10, constant=True)
    radiusPill = Property(int, lambda self: 999, constant=True)
    fontUI = Property(str, lambda self: "Segoe UI", constant=True)
    fontMono = Property(str, lambda self: "Consolas", constant=True)
    # ── type scale: the ONLY font sizes/tracking QML may use ──────────────
    # Keeps every text element visually consistent (same size = same role).
    fsHero = Property(int, lambda self: 22, constant=True)     # big numeric readouts
    fsDisplay = Property(int, lambda self: 16, constant=True)  # window title
    fsH = Property(int, lambda self: 14, constant=True)        # section headers
    fsBody = Property(int, lambda self: 13, constant=True)     # primary text
    fsBody2 = Property(int, lambda self: 12, constant=True)    # buttons, secondary text
    fsCap = Property(int, lambda self: 10, constant=True)      # captions, chips, card titles
    fsMicro = Property(int, lambda self: 9, constant=True)     # micro labels
    fsTiny = Property(int, lambda self: 8, constant=True)      # tiny caps subtitles
    # cap tracking (letterSpacing) — pairs with the caps sizes above
    lsMicro = Property(float, lambda self: 1.2, constant=True)   # tiny/micro caps
    lsLabel = Property(float, lambda self: 1.5, constant=True)   # small caps labels
    lsTitle = Property(float, lambda self: 2.2, constant=True)   # card titles
    lsDisplay = Property(float, lambda self: 3.5, constant=True) # display caps
    # True under the software render backend (selftests): layer.effect
    # MultiEffect surfaces render blank there, so QML gates its drop
    # shadows/blur glows off and falls back to flat surfaces.
    softwareRendering = Property(
        bool, lambda self: os.environ.get("QT_QUICK_BACKEND") == "software",
        constant=True)

    @staticmethod
    def make() -> "Theme":
        return Theme()


class QmlBackend(QObject):
    statusChanged = Signal(str, arguments=["data"])
    historyChanged = Signal(str, arguments=["data"])
    logsChanged = Signal(str, arguments=["data"])
    eventLogChanged = Signal(str, arguments=["log"])
    busyChanged = Signal(str, arguments=["data"])
    toastRequested = Signal(int, str, str, arguments=["kind", "title", "msg"])
    actionStarted = Signal(str, arguments=["name"])
    actionFinished = Signal(str, bool, str, arguments=["name", "ok", "msg"])
    settingsChanged = Signal(str, arguments=["settings"])
    versionsChanged = Signal(str, arguments=["data"])
    linksChanged = Signal(str, arguments=["data"])
    mountLinksChanged = Signal(str, arguments=["data"])
    pageRequested = Signal(int, arguments=["page"])
    # first-run setup screen (release-plan §5): probe result as JSON string
    # (structured-signal rule), plus the one-shot "user confirmed" switch
    setupProbeChanged = Signal(str, arguments=["data"])
    setupComplete = Signal()
    # Replies for requestAsync(): slow lookups run OFF the GUI thread.
    asyncResult = Signal(str, str, str, arguments=["kind", "token", "data"])

    def __init__(self, parent=None):
        super().__init__(parent)
        self._settings = load()
        self._stop = threading.Event()
        self._busy: dict[str, bool] = {}
        self._busy_lock = threading.Lock()
        self._force_quit = False
        self._tray_hint_shown = False
        self._poll_thread: threading.Thread | None = None
        self._threads: list[threading.Thread] = []
        self._versions_json = "{}"
        self._setup_json = "{}"
        # Last status/history payloads, cached so the GUI can pull them on
        # load (the one-shot statusChanged emit can race engine load, just
        # like getVersions/getLinks — without this pull the Overview shows a
        # false "REMOTE SOURCE UNAVAILABLE" until the next poll arrives).
        self._status_json = "{}"
        self._history_json = "{}"

        self.history = HistoryStore(capacity=240)
        self._events: deque[str] = deque(maxlen=300)
        self._events_lock = threading.Lock()   # runner/heal threads append while poller reads
        self._events_dirty = threading.Event()
        self._last_logs_key: tuple | None = None
        self._lib_cache = TTLCache()
        self._prev_ticks: tuple[int, int] | None = None

        # health model + auto-heal engine (poller-driven, edge-triggered)
        self.health = HealthModel()
        self._heal_attempts = 0
        self._heal_last_attempt = 0.0
        self._heal_stable_since: float | None = None
        self._heal_running = False
        self._heal_exhausted_notified = False
        self._prev_plex_up: bool | None = None
        self._plex_dead_mount_warned = False
        self._cache_warned = False
        self._disk_low_warned = False

        self.log_event("Controller started")

        if not self._selftest_mode():
            self._spawn("poller", self._poll_loop)
            self._spawn("startup-heal", self._startup_heal)
            self._spawn("trash-guard", self._trash_guard)
            self._spawn("plex-watchdog", self._plex_watchdog)
        self._spawn("versions", self._emit_versions_later)

    def _spawn(self, name: str, target) -> None:
        t = threading.Thread(target=target, name=name, daemon=True)
        self._threads.append(t)
        t.start()

    # ── mode guards ──
    @staticmethod
    def _selftest_mode() -> bool:
        import os
        return bool(os.environ.get("PLEXCTRL_SELFTEST")
                    or os.environ.get("PLEXCTRL_NO_AUTOSTART"))

    # ──────────────────────────── polling ────────────────────────────
    def _build_status(self) -> dict:
        from .rclone import current_mount, RcloneManager
        from .plexm import PlexManager

        rproc = RcloneManager.processes()
        pproc = PlexManager.processes()
        healthy = RcloneManager.mount_healthy()
        mem = memory_stats()
        # Skip M: disk stats when mount is dead — the probe already told us
        # the mount is unhealthy; a dead reparse point blocks disk_usage()
        # at the OS level for no useful information.
        disk = disk_stats("M:\\") if healthy else {}
        libs = PlexManager.libraries() if pproc else []

        return {
            "rclone": {"running": len(rproc) > 0, "count": len(rproc),
                       "pids": [p["pid"] for p in rproc]},
            "mount": {"healthy": healthy, "path": str(current_mount())},
            # ground truth: every rclone mount actually running, with the
            # remote/target parsed from its live command line
            "mounts": RcloneManager.live_mounts(),
            "plex": {"running": len(pproc) > 0, "count": len(pproc),
                     "reachable": PlexManager.reachable() if pproc else False,
                     "pids": [p["pid"] for p in pproc]},
            # pipeline health verdict + real diagnostics (health.py)
            "health": self.health.diagnostics(),
            "heal": {"attempts": self._heal_attempts,
                     "max": HEAL_MAX_ATTEMPTS,
                     "cooldown_s": int(HEAL_COOLDOWN_S),
                     "enabled": bool(load().get("auto_heal", True))},
            "system": {
                "cpu_pct": round(self._cpu_pct()),
                "memory": mem,
                "uptime_hours": round(uptime_hours(), 1),
                "uptime_days": round(uptime_hours() / 24.0, 1),
                "hostname": hostname(),
            },
            "disk": disk,
            "libraries": libs,
            "cache_time": RcloneManager.cache_time(),
        }

    def _cpu_pct(self) -> float:
        cur = cpu_ticks()
        if self._prev_ticks is None:
            self._prev_ticks = cur
            return 0.0
        pct = cpu_percent_between(self._prev_ticks, cur)
        self._prev_ticks = cur
        return pct

    def _poll_loop(self):
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                status = self._build_status()
                # Budget guard — if _build_status hung at the OS level
                # (SMB reparse point, dead share, etc.) the result is
                # discarded and the UI keeps the last known good state.
                if time.monotonic() - started > STATUS_BUILD_BUDGET_S:
                    self.log_event(
                        "Status build exceeded budget — "
                        "using cached value")
                    self._stop.wait(2.5)    # never re-spin without a pause
                    continue
                sjson = json.dumps(status, default=str)
                self._status_json = sjson
                self.statusChanged.emit(sjson)

                sysinfo = status.get("system", {})
                mem = sysinfo.get("memory") or {}
                self.history.record(
                    cpu=int(sysinfo.get("cpu_pct") or 0),
                    ram=int(mem.get("used_pct") or 0),
                    disk=int((status.get("disk") or {}).get("used_pct") or 0),
                    mount_ok=bool(status.get("mount", {}).get("healthy")))
                hjson = json.dumps(self.history.snapshot())
                self._history_json = hjson
                self.historyChanged.emit(hjson)

                self._maybe_emit_logs()
                self._maybe_emit_events()
                self._check_mount_flap(status)
                self._check_plex_flap(status)
                self._check_plex_on_dead_mount(status)
                self._check_cache_level(status)
                self._check_disk_low(status)
                self._auto_heal(status)
            except Exception as e:
                self.log_event(f"Poll error: {e}")

            try:
                interval = float(config.load().get("poll_interval", 2.5))
            except (TypeError, ValueError):
                interval = 2.5
            elapsed = time.monotonic() - started
            self._stop.wait(max(0.5, interval - elapsed))

    def _maybe_emit_logs(self):
        from .plexm import PLEX_LOG
        from .rclone import RCLONE_LOG
        rlines = tail_lines(RCLONE_LOG, max_bytes=49_152, max_lines=200)
        plines = tail_lines(PLEX_LOG, max_bytes=24_576, max_lines=200)
        key = (tuple(rlines[-1:]), len(rlines), tuple(plines[-1:]), len(plines))
        if key != self._last_logs_key:
            self._last_logs_key = key
            self.logsChanged.emit(json.dumps({"rclone": rlines, "plex": plines}))

    def _maybe_emit_events(self):
        if self._events_dirty.is_set():
            self._events_dirty.clear()
            with self._events_lock:
                snapshot = list(self._events)[-120:]
            self.eventLogChanged.emit("\n".join(snapshot))

    def _check_mount_flap(self, status: dict):
        healthy = bool(status.get("mount", {}).get("healthy"))
        prev = getattr(self, "_prev_mount_healthy", None)
        if prev is not None and prev != healthy:
            h = status.get("health") or {}
            if healthy:
                self.toast(TOAST_SUCCESS, "Mount restored",
                           "rclone mount is healthy again", category="mount")
            else:
                why = str(h.get("why") or "media streaming is affected")
                self.toast(TOAST_ERROR, "Mount lost!", why, category="mount")
            self.log_event(f"Mount health changed: {'healthy' if healthy else 'UNHEALTHY'}")
        self._prev_mount_healthy = healthy

    def _check_plex_flap(self, status: dict):
        """Edge-triggered Plex availability alerts (running AND serving HTTP)."""
        p = status.get("plex") or {}
        up = bool(p.get("running")) and bool(p.get("reachable"))
        prev = getattr(self, "_prev_plex_up", None)
        if prev is not None and prev != up:
            if up:
                self.toast(TOAST_SUCCESS, "Plex online",
                           "Server is running and responding", category="plex")
            else:
                why = ("Plex process is running but its HTTP API is not "
                       "responding" if p.get("running")
                       else "The Plex Media Server process is not running")
                self.toast(TOAST_ERROR, "Plex unavailable", why,
                           category="plex")
            self.log_event(f"Plex {'online' if up else 'unavailable'}")
        self._prev_plex_up = up

    def _check_plex_on_dead_mount(self, status: dict):
        """Scenario D: Plex up while the media source is gone. We never touch
        Plex or its databases automatically — we warn so the user knows WHY
        streams fail, and auto-heal works the mount side instead."""
        h = status.get("health") or {}
        p = status.get("plex") or {}
        bad = str(h.get("state")) == "disconnected" and bool(p.get("running"))
        if bad and not self._plex_dead_mount_warned:
            self._plex_dead_mount_warned = True
            self.toast(TOAST_WARN, "Streaming unavailable",
                       "The media mount is down while Plex is running — "
                       "streams will fail until it recovers. Your library "
                       "database is untouched.", category="plex")
        elif not bad:
            self._plex_dead_mount_warned = False

    def _check_cache_level(self, status: dict):
        c = ((status.get("health") or {}).get("cache")) or {}
        pct = c.get("pct")
        if pct is None:
            return
        if pct >= CACHE_WARN_PCT and not self._cache_warned:
            self._cache_warned = True
            limit = c.get("limit_gb")
            lim = f"{limit:g} GB" if isinstance(limit, (int, float)) else "its cap"
            self.toast(TOAST_WARN, "Cache nearly full",
                       f"rclone cache at {pct:.0f}% of {lim} — entries older "
                       f"than the age limit purge automatically", category="mount")
        elif pct < CACHE_WARN_PCT - 5:
            self._cache_warned = False

    def _check_disk_low(self, status: dict):
        free = (status.get("disk") or {}).get("free_gb")
        if free is None:
            return
        if free <= DISK_LOW_FREE_GB and not self._disk_low_warned:
            self._disk_low_warned = True
            self.toast(TOAST_WARN, "Disk space low",
                       f"M: has {free:.1f} GB free — the VFS cache and library "
                       f"backups need headroom; consider a smaller cache cap",
                       category="mount")
        elif free >= DISK_REARM_FREE_GB:
            self._disk_low_warned = False

    # ───────────────────────── auto-heal engine ──────────────────────
    def _auto_heal(self, status: dict):
        """Automatic recovery for a hard mount loss.

        Fires ONLY on health state 'disconnected' with no user stop-intent.
        slow/degraded states are surfaced in the UI but never trigger a blind
        restart, Plex is never restarted automatically (Scenario C/D), every
        attempt is rate-limited + verified, and exhausting the budget raises
        one persistent 'manual action needed' alert instead of retry noise.
        """
        if not bool(load().get("auto_heal", True)):
            return
        from .rclone import RcloneManager

        h = status.get("health") or {}
        state = str(h.get("state") or "")
        now = time.monotonic()

        if state in ("ok", "reconnecting"):
            if self._heal_stable_since is None:
                self._heal_stable_since = now
            elif self._heal_attempts and \
                    now - self._heal_stable_since >= HEAL_STABLE_RESET_S:
                self._heal_attempts = 0
                self._heal_exhausted_notified = False
                self.log_event("Auto-heal budget restored (stable 10 min)")
            if state == "ok" and self.health.reconnecting:
                self.health.reconnecting = False
            return
        self._heal_stable_since = None

        if state != "disconnected":
            return                      # slow/degraded: report only, don't restart
        if RcloneManager._stop_intent.is_set():
            return                      # user stopped the mount on purpose
        if self._is_busy("rclone") or self._heal_running:
            return                      # an action/heal attempt already owns rclone
        if self._heal_attempts >= HEAL_MAX_ATTEMPTS:
            if not self._heal_exhausted_notified:
                self._heal_exhausted_notified = True
                self.toast(TOAST_ERROR, "Recovery failed",
                           "Automatic remount failed 3 times — manual action "
                           "needed. Check the remote connection, then use "
                           "Restart Mount on the Overview page.",
                           category="mount")
            return
        if now - self._heal_last_attempt < HEAL_COOLDOWN_S:
            return

        self._heal_attempts += 1
        self._heal_last_attempt = now
        self._heal_running = True
        self.health.reconnecting = True
        self.health.invalidate()
        self.log_event(f"Auto-heal: restarting rclone mount "
                       f"(attempt {self._heal_attempts}/{HEAL_MAX_ATTEMPTS})")

        def heal_runner():
            ok, msg = False, ""
            try:
                r = RcloneManager.start(timeout=120)
                ok = bool(r.get("ok"))
                msg = str(r.get("msg", ""))
                if ok:
                    # start() verified the reparse point; confirm with our own
                    # listing probe before declaring victory.  Clear the
                    # RECONNECTING flag FIRST: classify() returns it before any
                    # probe, so leaving it set failed every successful heal.
                    self.health.reconnecting = False
                    self.health.invalidate()
                    st = str(self.health.verdict().get("state") or "")
                    if st not in ("ok", "slow"):
                        ok = False
                        msg = f"remount ran but verification reports '{st}'"
            except Exception as e:
                msg = str(e)
            finally:
                self._heal_running = False
            if self._stop.is_set():
                return
            self.health.reconnecting = False
            self.health.invalidate()
            if ok:
                self.log_event("Auto-heal: mount recovered and verified")
                self.toast(TOAST_SUCCESS, "Mount recovered",
                           "rclone restarted and the media mount verified",
                           category="mount")
            else:
                self.log_event(f"Auto-heal attempt {self._heal_attempts} failed: {msg}")
                self.toast(TOAST_ERROR, "Remount failed",
                           msg or "unknown error", category="mount")

        t = threading.Thread(target=heal_runner, name="auto-heal", daemon=True)
        self._threads.append(t)
        t.start()

    def _startup_heal(self):
        from .rclone import RcloneManager
        from .plexm import PlexManager
        time.sleep(2.0)
        if self._stop.is_set():
            return
        try:
            # The user may have explicitly stopped the mount already — never
            # resurrect it behind their back.
            if RcloneManager._stop_intent.is_set():
                return
            if not RcloneManager.mount_healthy():
                self.log_event("Ensuring rclone mount...")
                r = RcloneManager.start()
                self.log_event(f"Rclone: {r['msg']}")
                self.toast(TOAST_SUCCESS if r["ok"] else TOAST_ERROR,
                           "Mount", r["msg"])
                if r["ok"] and not PlexManager.is_running():
                    self.log_event("Starting Plex...")
                    p = PlexManager.start()
                    self.log_event(f"Plex: {p['msg']}")
            else:
                self.log_event("Mount already healthy at startup")
        except Exception as e:
            self.log_event(f"Startup error: {e}")

    def _plex_watchdog(self):
        """Restart Plex when its process is up but its API has stopped answering.

        A running process is NOT a working server: on 2026-10-22 Plex stayed
        alive ~17 h with its HTTP service wedged — the dashboard said "Plex
        offline", every client failed, and nothing was actually down. The
        poller already tracks `plex.reachable`; this watches that flag.

        Deliberately conservative: only fires on a PROCESS-UP / API-DOWN state
        (a Plex that is simply not running is left alone — the boot chain owns
        that), needs the mount healthy first (restarting Plex against a dead
        mount just makes it scan empty folders), backs off exponentially, and
        gives up after PLEX_WD_MAX_ATTEMPTS so a real fault never becomes a
        restart loop."""
        from .plexm import PlexManager
        from .rclone import RcloneManager
        if not bool(load().get("plex_watchdog", True)):
            return
        misses = 0
        down_since = 0.0
        attempts = 0
        last_attempt = 0.0
        while not self._stop.wait(30.0):
            try:
                if not bool(load().get("plex_watchdog", True)):
                    continue
                procs = PlexManager.processes()
                if not procs:
                    misses = 0
                    down_since = 0.0
                    attempts = 0        # Plex is legitimately stopped — reset
                    continue
                if PlexManager.reachable():
                    misses = 0
                    down_since = 0.0
                    if attempts and time.monotonic() - last_attempt > 900:
                        attempts = 0    # stayed healthy 15 min → budget back
                    continue

                # process up, API silent — require it to persist, not a blip
                if not down_since:
                    down_since = time.monotonic()
                misses += 1
                if misses < 3 or self._is_busy("plex"):
                    continue
                now = time.monotonic()
                if attempts >= PLEX_WD_MAX_ATTEMPTS:
                    continue
                if now - last_attempt < PLEX_WD_COOLDOWN_S:
                    continue
                if not RcloneManager.mount_healthy():
                    continue            # never restart Plex onto a dead mount

                attempts += 1
                last_attempt = now
                self.log_event(
                    f"Plex watchdog: process up but API silent for "
                    f"{int(now - down_since)}s — restarting "
                    f"(attempt {attempts}/{PLEX_WD_MAX_ATTEMPTS})")
                r = PlexManager.restart()
                self.log_event(f"Plex watchdog: {r.get('msg', r)}")
                if r.get("ok"):
                    self.toast(TOAST_WARN, "Plex restarted",
                               "Plex had stopped answering its local API, so "
                               "it was restarted.", category="plex")
                else:
                    self.toast(TOAST_ERROR, "Plex restart failed",
                               str(r.get("msg") or "unknown error"),
                               category="plex")
                misses = 0
                down_since = 0.0
            except Exception as e:
                self.log_event(f"Plex watchdog error: {e}")

    def _trash_guard(self):
        """Turn off Plex's automatic trash emptying once Plex is reachable.

        THIS IS THE FIX FOR THE "MY LIBRARY KEEPS GETTING CLEANED" FAILURE.
        Scans read the network mount; when an upstream listing errors, Plex
        sees missing files. With autoEmptyTrash on, every one of those phantom
        removals is committed permanently, and the next successful pass
        re-adds the item with a fresh ratingKey — watch history, collections
        and share filters attached to the old record are gone. Off makes the
        same blip harmless: removed items sit in trash and come back.

        Deliberately narrow: one preference, read back to verify, user can
        switch it off (`plex_trash_guard`), and a Plex that is not up yet is
        a no-op — never an error the user has to clear."""
        from .plexm import PlexManager
        if not bool(load().get("plex_trash_guard", True)):
            return

        # Plex may still be starting (the boot chain launches it seconds
        # later). Poll briefly instead of racing it, then give up quietly —
        # the next app start retries.
        deadline = time.monotonic() + PLEX_GUARD_WAIT_S
        while not self._stop.is_set() and time.monotonic() < deadline:
            if PlexManager.is_running() and PlexManager.reachable():
                break
            time.sleep(2.0)
        else:
            self.log_event("Plex not up yet — trash guard deferred")
            return
        if self._stop.is_set() or not bool(load().get("plex_trash_guard", True)):
            return

        risk = PlexManager.trash_risk()
        if not risk["known"]:
            self.log_event("Trash guard: could not read Plex preferences")
            return
        if not risk["risky"]:
            self.log_event("Trash guard: automatic trash emptying already off")
            return

        result = PlexManager.protect_trash()
        self.log_event(f"Trash guard: {result['msg']}")
        if result["ok"]:
            self.toast(TOAST_SUCCESS, "Library protected",
                       "Plex will no longer empty its trash automatically, so "
                       "a network hiccup can't permanently drop items.",
                       category="plex")
        else:
            self.toast(TOAST_WARN, "Library not protected",
                       f"{result['msg']} — turn off \"Empty trash "
                       "automatically after every scan\" in Plex settings.",
                       category="plex")

    def _emit_versions_later(self):
        from .rclone import RcloneManager
        import PySide6
        data = {
            "app": __version__,
            "python": platform.python_version(),
            "pyside6": getattr(PySide6, "__version__", "?"),
            "rclone": RcloneManager.version().replace("rclone ", ""),
        }
        # Store BEFORE emitting: the one-shot emission can land before QML's
        # Connections receiver exists (engine still loading), so Main.qml also
        # pulls the payload via getVersions().
        self._versions_json = json.dumps(data)
        if self._stop.is_set():
            return
        self.versionsChanged.emit(self._versions_json)

    @Slot(result=str)
    def getVersions(self) -> str:
        return self._versions_json

    @Slot(result=str)
    def getStatus(self) -> str:
        """Pull the last status payload (race-guard for engine load).

        The one-shot statusChanged emit can fire before Main.qml exists;
        pulling here means the Overview renders the real verdict immediately
        instead of a false 'disconnected' blank state until the next poll.

        Never returns a non-object JSON: a blank/null payload is normalized to
        "{}" so QML's `JSON.parse` yields a real object (not JS null, which
        would poison every downstream binding and blank the page).
        """
        raw = self._status_json
        try:
            return raw if isinstance(json.loads(raw), dict) else "{}"
        except (ValueError, TypeError):
            return "{}"

    @Slot(result=str)
    def getHistory(self) -> str:
        """Pull the last history payload (same race-guard as getStatus)."""
        raw = self._history_json
        try:
            return raw if isinstance(json.loads(raw), dict) else "{}"
        except (ValueError, TypeError):
            return "{}"

    # ─────────────────────── first-run / setup ──────────────────────
    @Slot(result=bool)
    def isFirstRun(self) -> bool:
        """True until the user has completed the setup screen once. The flag
        lives in settings.json (first_run_done) and is written only by
        completeSetup() — the app's own save path, never elsewhere."""
        return not bool(config.load().get("first_run_done", False))

    @Slot()
    def runSetupProbe(self) -> None:
        """Run the read-only setup probes on a worker thread and push the
        result as JSON. One-shot emit + getSetupProbe() pull — same
        engine-load race guard as getVersions. Nothing here writes to disk."""
        if self._stop.is_set():
            return
        self._spawn("setup-probe", self._run_setup_probe)

    def _run_setup_probe(self):
        from . import setup
        self._setup_json = json.dumps(setup.probe_all())
        if self._stop.is_set():
            return
        self.setupProbeChanged.emit(self._setup_json)

    @Slot(result=str)
    def getSetupProbe(self) -> str:
        return self._setup_json

    @Slot()
    def completeSetup(self) -> None:
        """The user confirmed the setup screen: persist the flag via the
        sanctioned save path, log it, and tell QML to switch to the
        dashboard (setupComplete)."""
        if self._stop.is_set():
            return
        config.save({"first_run_done": True})
        self.log_event("Setup completed — first_run_done set")
        self.toast(TOAST_SUCCESS, "Setup complete", "Welcome to LANflix.")
        self.setupComplete.emit()

    # ── dev mode (hidden gesture / --dev) ────────────────────────────
    # Per release-plan: the gesture ships in the release build so a real install
    # can be diagnosed in place. Entry is a 5-click on the version text in the
    # nav rail (plus `--dev` on the command line), and it only reveals an
    # existing flow — the wizard was always reachable, it just had no UI door.
    @Slot(result=bool)
    def devModeEnabled(self) -> bool:
        """True when dev mode is on: either forced by the environment for a
        harness, or toggled by the hidden gesture this session."""
        if os.environ.get("PLEXCTRL_DEV"):
            return True
        return bool(getattr(self, "_dev_mode", False))

    @Slot(result=bool)
    def toggleDevMode(self) -> bool:
        """Flip dev mode; returns the new state. Session-only on purpose:
        persisting it would need a key in the PROTECTED settings schema for
        something that is inherently a temporary debugging aid."""
        self._dev_mode = not bool(getattr(self, "_dev_mode", False))
        self.log_event(f"Dev mode {'ON' if self._dev_mode else 'OFF'}")
        self.toast(TOAST_INFO, "Dev mode",
                   "Enabled" if self._dev_mode else "Disabled")
        return bool(self._dev_mode)

    @Slot()
    def replaySetup(self) -> None:
        """Re-run the first-run wizard without losing the user's state.

        completeSetup() unconditionally sets first_run_done, so re-entering the
        wizard would otherwise overwrite the previous value. Remember it here and
        restore it if the wizard is skipped rather than completed.
        """
        if not self.devModeEnabled():
            self.toast(TOAST_WARN, "Dev mode", "Enable dev mode first")
            return
        self._pre_replay_first_run = config.load().get("first_run_done", True)
        config.save({"first_run_done": False})
        self.log_event("Dev: replaying first-run wizard")
        self.setupComplete.emit()      # ensure QML is on the dashboard first
        self.pageRequested.emit(0)

    # ── wizard: environment discovery (read-only, worker threads) ────
    def _wizard_env_fixture(self) -> dict:
        """Deterministic wizard environment for the sandbox (PLEXCTRL_SELFTEST).

        The production values all come from real probes; under SELFTEST those
        return empty (rclone/remote/plex probing is suppressed), which would
        leave the wizard's success paths untestable. This fixture exercises the
        happy-path layout, exactly as setup._selftest_fixture() does for probe
        rows. Every field is a real value from this machine's setup."""
        from .rclone import current_mount
        try:
            suggested = str(current_mount())
        except Exception:
            suggested = str(ROOT.parent / "media-mount")
        return {
            "selftest": True,
            "rclone_found": True,
            "rclone_path": "M:\\PLEX\\LANflix-Portable\\rclone\\rclone.exe",
            "rclone_version": "rclone v1.74.4",
            "rclone_available": True,
            "drives": [
                {"root": "C:\\", "label": "fixed", "total_gb": 476.1, "free_gb": 37.0},
                {"root": "M:\\", "label": "fixed", "total_gb": 238.5, "free_gb": 80.5},
            ],
            "suggested_target": suggested,
            "suggested_target_empty": False,
            "remotes": [{"name": "DhakaFlixAll", "type": "http",
                         "url": "http://172.16.50.9"}],
            "remote_names": ["DhakaFlixAll"],
            "plex_base_url": "http://127.0.0.1:32400",
            "plex_installed": True,
            "app_folder": str(ROOT),
            "active_target": suggested,
            "mount_healthy": True,
        }

    def _check_remote_fixture(self, remote: str) -> dict:
        """Sandbox twin of checkRemote: validates shape for real, then treats the
        one known fixture remote as configured so the success path is testable."""
        from . import links as mlinks
        r = str(remote or "").strip()
        out = {"remote": r, "ok": False, "problem": "", "name": "",
               "configured": False, "type": "", "url": ""}
        if not r:
            out["problem"] = "Choose or enter a remote"
            return out
        if not mlinks.REMOTE_RE.match(r):
            out["problem"] = ("Use rclone remote syntax: name: or name:/sub/path "
                              "(no wildcards)")
            return out
        name = r.split(":", 1)[0]
        out["name"] = name
        if name == "DhakaFlixAll":
            out["configured"] = True
            out["type"] = "http"
            out["url"] = "http://172.16.50.9"
            out["ok"] = True
        else:
            out["problem"] = (f"'{name}' is not a configured rclone remote — "
                              f"add it with `rclone config` first")
        return out

    @Slot(result=str)
    def getWizardEnv(self) -> str:
        """Everything the wizard needs to populate its steps, as one JSON
        object. Cheap enough to call on entry; each expensive part stays behind
        its own cache.

        Keys: rclone_found/path/version, drives[], suggested_target,
        remotes[{name,type,url}], remote_names, plex_base_url, app_folder,
        active_target, mount_healthy.
        """
        if self._selftest_mode():
            return json.dumps(self._wizard_env_fixture())

        from .rclone import (RcloneManager, current_mount, detect_rclone,
                             remote_info, SELFTEST as _RC_ST)
        from .plexm import detect_plex_exe, plex_base_url

        rclone_path = detect_rclone()
        version = RcloneManager.version() if not _RC_ST else "unknown"
        found = version != "unknown"

        # Suggest the folder Plex is most likely already pointed at: the active
        # link's target when the registry has one, else the classic sibling
        # "media-mount" next to the app folder. Both are real paths; nothing is
        # invented here.
        try:
            suggested = str(current_mount())
        except Exception:
            suggested = str(ROOT.parent / "media-mount")

        from .util import dir_is_empty, list_drives
        env = {
            "rclone_found": found,
            "rclone_path": rclone_path if found else "",
            "rclone_version": version if found else "",
            "rclone_available": not _RC_ST,
            "drives": list_drives(),
            "suggested_target": suggested,
            "suggested_target_empty": dir_is_empty(suggested),
            "remotes": remote_info(),
            "remote_names": RcloneManager.list_remotes() if not _RC_ST else [],
            "plex_base_url": plex_base_url(),
            "plex_installed": Path(detect_plex_exe()).exists() if not _RC_ST else False,
            "app_folder": str(ROOT),
            "active_target": suggested,
            "mount_healthy": RcloneManager.mount_healthy() if not _RC_ST else False,
        }
        return json.dumps(env)

    @Slot(str, result=str)
    def checkTargetFolder(self, path: str) -> str:
        """Validate a candidate mount folder and report honestly.

        Returns {ok, problem, exists, empty, is_mount, in_use, free_gb}.

        This exists because rclone mounts OVER the target, and the boot script
        renames a populated folder aside to make room for the mount — so
        pointing the target at a real media folder is quietly destructive. We
        warn rather than silently proceeding.
        """
        from . import links as mlinks
        from .util import dir_is_empty

        p = str(path or "").strip()
        out = {"path": p, "ok": False, "problem": "", "exists": False,
               "empty": None, "is_mount": False, "in_use": False,
               "free_gb": None}

        if not p:
            out["problem"] = "Enter a folder path"
            return json.dumps(out)
        if not mlinks.TARGET_RE.match(p):
            out["problem"] = "Must be an absolute path (e.g. M:\\mounts\\tv)"
            return json.dumps(out)

        norm = lambda s: str(s).replace("/", "\\").rstrip("\\").lower()
        if norm(p) == norm(str(ROOT)):
            out["problem"] = "Must not be the app folder itself"
            return json.dumps(out)

        out["exists"] = os.path.isdir(p)
        out["empty"] = dir_is_empty(p)

        # Is this folder already the live mount point? Then rclone owns it and
        # its contents are the remote's — not user data to warn about.
        from .rclone import current_mount
        try:
            out["is_mount"] = norm(p) == norm(str(current_mount()))
        except Exception:
            out["is_mount"] = False

        # A populated, non-mount folder is the destructive case.
        if out["exists"] and out["empty"] is False and not out["is_mount"]:
            out["problem"] = ("This folder already has files in it. rclone mounts "
                              "OVER this folder, so its contents would be hidden "
                              "while the mount is up.")
        elif not out["exists"]:
            out["problem"] = ""            # will be created — fine
        why = mlinks.protected_reason(p)
        if why:
            out["problem"] = (out["problem"] + " " + why).strip()
        out["ok"] = not out["problem"]

        try:
            parent = p
            while parent and not os.path.isdir(parent):
                nxt = os.path.dirname(parent.rstrip("\\/"))
                if nxt == parent:
                    break
                parent = nxt
            if parent and os.path.isdir(parent):
                u = shutil.disk_usage(parent)
                out["free_gb"] = round(u.free / 1024 ** 3, 1)
        except OSError:
            pass
        return json.dumps(out)

    @Slot(str, result=str)
    def checkRemote(self, remote: str) -> str:
        """Validate an rclone remote reference and report whether it is
        configured locally. {ok, problem, name, configured, type, url}."""
        if self._selftest_mode():
            return json.dumps(self._check_remote_fixture(remote))

        from . import links as mlinks
        from .rclone import remote_info

        r = str(remote or "").strip()
        out = {"remote": r, "ok": False, "problem": "", "name": "",
               "configured": False, "type": "", "url": ""}
        if not r:
            out["problem"] = "Choose or enter a remote"
            return json.dumps(out)
        if not mlinks.REMOTE_RE.match(r):
            out["problem"] = ("Use rclone remote syntax: name: or name:/sub/path "
                              "(no wildcards)")
            return json.dumps(out)
        name = r.split(":", 1)[0]
        out["name"] = name
        info = next((i for i in remote_info() if str(i.get("name", "")) == name), None)
        out["configured"] = info is not None
        if info:
            out["type"] = str(info.get("type", ""))
            out["url"] = str(info.get("url") or info.get("host") or "")
        else:
            out["problem"] = (f"'{name}' is not a configured rclone remote — "
                              f"add it with `rclone config` first")
        out["ok"] = not out["problem"]
        return json.dumps(out)

    @Slot(str, result=str)
    def checkPlexUrl(self, url: str) -> str:
        """Validate a Plex API base URL. Blank = use the loopback default."""
        from .plexm import plex_base_url
        u = str(url or "").strip()
        out = {"url": u, "ok": True, "problem": "", "effective": plex_base_url()}
        if not u:
            return json.dumps(out)          # blank is valid: keep the default
        if not re.match(r"^https?://[^\s/]+(?::\d+)?/?$", u):
            out["ok"] = False
            out["problem"] = "Must look like http://host:port (no path)"
            return json.dumps(out)
        out["effective"] = u.rstrip("/")
        return json.dumps(out)

    # ── wizard: rclone download (explicit user action only) ──────────
    downloadProgress = Signal(str, arguments=["data"])
    downloadFinished = Signal(str, arguments=["data"])

    @Slot()
    def startRcloneDownload(self) -> None:
        """Download + SHA-256-verify rclone into <ROOT>/rclone/ on a worker
        thread, emitting downloadProgress/downloadFinished as JSON.

        Strictly user-initiated: this slot is only reachable from the wizard's
        explicit "Download rclone" button. Refuses in the selftest sandbox so
        the harness can never hit the network.
        """
        if self._stop.is_set():
            return
        if self._selftest_mode():
            self.downloadFinished.emit(json.dumps({
                "ok": False, "reason": "sandbox",
                "msg": "[selftest] download suppressed"}))
            return
        if getattr(self, "_dl_running", False):
            self.toast(TOAST_WARN, "Download", "A download is already running")
            return
        self._dl_running = True
        self._dl_cancel = threading.Event()
        self._spawn("rclone-download", self._run_rclone_download)

    @Slot()
    def cancelRcloneDownload(self) -> None:
        ev = getattr(self, "_dl_cancel", None)
        if ev is not None:
            ev.set()

    def _run_rclone_download(self):
        from . import fetch
        dest = ROOT / "rclone"

        def prog(pct, done, total):
            if self._stop.is_set():
                return
            self.downloadProgress.emit(json.dumps({
                "pct": round(pct, 1), "done": done, "total": total}))

        try:
            res = fetch.ensure_rclone(dest, progress=prog,
                                     cancel=self._dl_cancel)
        except Exception as e:                    # never let a worker die silently
            res = {"ok": False, "reason": "error", "msg": str(e)}
        finally:
            self._dl_running = False

        if self._stop.is_set():
            return
        if res.get("ok"):
            # The new exe is now the one detect_rclone() prefers; drop the
            # cache so the wizard's next probe sees it immediately.
            from .rclone import _rclone_cache, RcloneManager
            _rclone_cache.invalidate()
            RcloneManager._cache.invalidate()
            self.log_event(f"rclone installed: {res.get('version', '')}")
        self.downloadFinished.emit(json.dumps(res))

    # ── wizard: state discovery for the Source step ──────────────────
    @Slot(result=str)
    def listDrives(self) -> str:
        from .util import list_drives
        return json.dumps(list_drives())

    # ─────────────────────── events / toasts ────────────────────────
    def log_event(self, msg: str):
        line = f"{time.strftime('%H:%M:%S')} | {msg}"
        with self._events_lock:
            self._events.append(line)
        self._events_dirty.set()

    def toast(self, kind: int, title: str, msg: str, category: str | None = None):
        """Emit a toast. Manual action feedback passes no category (always
        shown for errors; INFO/SUCCESS honor the master switch). Background
        events pass category='mount'/'plex' and additionally honor that
        domain's notify_* preference."""
        if self._stop.is_set():
            return          # shutting down — no Qt emits from teardown threads
        if kind in (TOAST_INFO, TOAST_SUCCESS):
            if not bool(config.load().get("notifications", True)):
                return
        if category is not None and not bool(
                config.load().get(f"notify_{category}", True)):
            return
        self.toastRequested.emit(int(kind), title, msg)

    # ─────────────────────── action dispatch ────────────────────────
    def _set_busy(self, group: str, val: bool):
        with self._busy_lock:
            self._busy[group] = val
            snap = dict(self._busy)
        self.busyChanged.emit(json.dumps(snap))

    def _is_busy(self, group: str) -> bool:
        with self._busy_lock:
            return bool(self._busy.get(group))

    def _dispatch(self, group: str, name: str, fn):
        if self._is_busy(group):
            self.toast(TOAST_WARN, "Busy", "Another action is still running")
            return
        self._set_busy(group, True)
        self.actionStarted.emit(name)
        self.log_event(f"{name}: started")

        def runner():
            ok, msg = False, ""
            try:
                res = fn()
                if isinstance(res, dict):
                    ok = bool(res.get("ok"))
                    msg = str(res.get("msg", ""))
                else:
                    ok, msg = True, str(res or "done")
            except Exception as e:
                ok, msg = False, f"Error: {e}"
            if self._stop.is_set():
                return          # app shutting down — skip Qt emits from teardown
            if ok and group == "rclone":
                # A successful manual rclone action restores the heal budget —
                # the user just proved the remote is workable.
                self._heal_attempts = 0
                self._heal_exhausted_notified = False
            self._set_busy(group, False)
            self.actionFinished.emit(name, ok, msg)
            kind = TOAST_SUCCESS if ok else TOAST_ERROR
            self.toast(kind, name.replace("_", " ").title(), msg)
            self.log_event(f"{name}: {'OK' if ok else 'FAILED'} — {msg}")

        t = threading.Thread(target=runner, name=f"action-{name}", daemon=True)
        self._threads.append(t)
        t.start()

    @Slot(str)
    def requestAction(self, name: str):
        from .rclone import RcloneManager
        from .plexm import PlexManager

        def start_plex():
            if not RcloneManager.mount_healthy():
                self.log_event("Mount unhealthy — starting rclone first")
                r = RcloneManager.start(timeout=120)
                if not r["ok"]:
                    return r
            return PlexManager.start()

        def restart_plex_action():
            # Legacy one-click behavior: stop Plex, auto-heal a dead mount,
            # then start again (plexm.restart's health refusal stays as
            # defense-in-depth elsewhere).
            stopped = PlexManager.stop()
            if not stopped.get("ok"):
                return stopped
            if not RcloneManager.mount_healthy():
                self.log_event("Mount unhealthy — healing rclone before Plex restart")
                r = RcloneManager.start(timeout=120)
                if not r["ok"]:
                    return r
            return PlexManager.start()

        actions = {
            "start_rclone": lambda: RcloneManager.start(timeout=120),
            "stop_rclone": lambda: (RcloneManager.stop(), {"ok": True, "msg": "rclone stopped"})[1],
            "remount": lambda: RcloneManager.restart(timeout=120),
            "start_plex": start_plex,
            "restart_plex": restart_plex_action,
            "stop_plex": lambda: PlexManager.stop(),
            "scan_all": PlexManager.scan_all,
        }
        groups = {
            "start_rclone": "rclone", "stop_rclone": "rclone", "remount": "rclone",
            "start_plex": "plex", "restart_plex": "plex", "stop_plex": "plex",
            "scan_all": "scan",
        }
        if name not in actions:
            self.toast(TOAST_ERROR, "Unknown action", name)
            return
        self._dispatch(groups[name], name, actions[name])

    @Slot(str)
    def scanLibrary(self, key: str):
        from .plexm import PlexManager
        self._dispatch("scan", f"scan_{key}", lambda: PlexManager.scan_library(key))

    # ── library section management (official Plex HTTP API only) ────
    @Slot(str)
    def addLibrary(self, spec_json: str):
        from .plexm import PlexManager
        try:
            spec = json.loads(spec_json or "{}")
        except ValueError:
            spec = None
        if not isinstance(spec, dict):
            self.toast(TOAST_ERROR, "Add Library", "Malformed request")
            return
        paths = spec.get("paths")
        if not isinstance(paths, list) or not paths:
            paths = [spec.get("path", "")]
        self._dispatch("scan", "add_library", lambda: PlexManager.add_library(
            spec.get("name", ""), spec.get("type", ""),
            [str(p) for p in paths], spec.get("language", "en-US")))

    @Slot(str)
    def updateLibrary(self, spec_json: str):
        from .plexm import PlexManager
        try:
            spec = json.loads(spec_json or "{}")
        except ValueError:
            spec = None
        if not isinstance(spec, dict):
            self.toast(TOAST_ERROR, "Edit Library", "Malformed request")
            return
        add_paths = [str(p) for p in (spec.get("add_paths") or []) if p]
        remove_paths = [str(p) for p in (spec.get("remove_paths") or []) if p]
        self._dispatch("scan", "edit_library",
                       lambda: PlexManager.update_library(
                           spec.get("key", ""),
                           name=str(spec.get("name") or ""),
                           add_paths=add_paths,
                           remove_paths=remove_paths))

    @Slot(str)
    def removeLibrary(self, key: str):
        from .plexm import PlexManager
        self._dispatch("scan", "remove_library",
                       lambda: PlexManager.remove_library(key))

    @Slot(str, result=str)
    def agentsForType(self, t: str) -> str:
        """Metadata agent choices for the Add-Library dialog (JSON list)."""
        from .plexm import PlexManager
        return json.dumps(PlexManager.agents_for_type(t))

    # ── mount links (remote → local folder pairings) ────────────────
    @Slot(str, result=bool)
    def copyText(self, text: str) -> bool:
        """Clipboard for QML (Qt.application.clipboard is undefined here)."""
        cb = QGuiApplication.clipboard()
        if cb is None:
            return False
        cb.setText(text or "")
        return True

    @Slot(result=str)
    def getMountLinks(self) -> str:
        """Pull-style payload for Main.qml (same race-avoidance as
        getVersions — one-shot emissions can race engine load)."""
        from . import links as mlinks
        return json.dumps(mlinks.load_links())

    @Slot(str)
    def saveMountLinks(self, reg_json: str):
        """Persist the whole registry {active, links:[…]} from the Links page."""
        from . import links as mlinks
        try:
            d = json.loads(reg_json or "{}")
        except ValueError:
            d = None
        if not isinstance(d, dict):
            self.toast(TOAST_ERROR, "Mount Links", "Malformed request")
            return
        active = str(d.get("active", ""))
        result = mlinks.save_registry(active, d.get("links") or [])
        if not result["ok"]:
            self.toast(TOAST_ERROR, "Mount Links", result["msg"])
            return
        self.mountLinksChanged.emit(reg_json)
        self.log_event(f"Mount links saved (active: {active})")

    @Slot(str)
    def activateMountLink(self, name: str):
        """Switch the active link and remount rclone onto it (worker thread).
        Registry is updated first so the UI reflects the switch immediately;
        Plex is NOT restarted by this action."""
        from . import links as mlinks
        from .rclone import RcloneManager

        def _do():
            d = mlinks.load_links()
            tgt = next((l for l in d["links"] if l["name"] == name), None)
            if tgt is None:
                return {"ok": False, "msg": f"No link named '{name}'"}
            # Already active AND a live rclone process is mounting this exact
            # pairing AND healthy ⇒ nothing to do.  An edited-but-unremounted
            # active link will show the *old* remote/target on the live process,
            # so the check fails and the restart happens (new pairing takes
            # effect).  live_mounts() returns {pid, remote, target} dicts
            # directly (parse_mount_cmdline has already run) — no .cmd lookup.
            live = RcloneManager.live_mounts()
            already = any(
                p.get("remote", "") == tgt.get("remote", "")
                and p.get("target", "") == tgt.get("target", "")
                for p in live)
            if name == d["active"] and already and RcloneManager.mount_healthy():
                return {"ok": True, "msg": f"'{name}' already mounted"}
            res = mlinks.save_registry(name, d["links"])
            if not res["ok"]:
                return res
            d["active"] = name
            self.mountLinksChanged.emit(json.dumps(d))
            return RcloneManager.restart()

        self._dispatch("rclone", f"activate_{name}", _do)

    @Slot(str, str, str)
    def requestAsync(self, kind: str, token: str, arg: str) -> None:
        """Run a slow lookup on a worker thread; the answer arrives via
        asyncResult(kind, token, json). QML keeps the newest token and drops
        stale replies, so fast typing can't show an older result."""
        fns = {
            "wizardEnv": lambda: self.getWizardEnv(),
            "targetFolder": lambda: self.checkTargetFolder(arg),
            "remote": lambda: self.checkRemote(arg),
            "remotes": lambda: self.rcloneRemotes(),
            "sources": lambda: self.remoteSources(),
            "addServer": lambda: self._add_server(arg),
        }
        fn = fns.get(str(kind))
        if fn is None:
            return

        def run():
            try:
                data = fn()
            except Exception as e:
                data = json.dumps({"ok": False, "problem": f"Check failed: {e}"})
            if not self._stop.is_set():
                self.asyncResult.emit(str(kind), str(token), data)
        threading.Thread(target=run, name=f"async-{kind}", daemon=True).start()

    def _add_server(self, spec_json: str) -> str:
        """Create an rclone remote for an HTTP or FTP server (worker thread,
        via requestAsync "addServer"). The password never reaches a log."""
        from . import remotes
        try:
            spec = json.loads(spec_json or "{}")
        except ValueError:
            spec = None
        if not isinstance(spec, dict):
            return json.dumps({"ok": False, "msg": "Malformed request"})
        r = remotes.add_server(spec)
        if r.get("ok"):
            self.log_event(f"Server added: {r.get('name')} ({spec.get('kind')})")
        return json.dumps(r)

    @Slot(result=str)
    def rcloneRemotes(self) -> str:
        """Configured rclone remote NAMES for the Add-Link dialog (JSON list;
        names only — config contents are never exposed)."""
        from .rclone import RcloneManager
        return json.dumps(RcloneManager.list_remotes())

    @Slot(result=str)
    def remoteSources(self) -> str:
        """Configured rclone remotes with their NON-SECRET details (type,
        endpoint url) — what the Links page SOURCES card shows. Parsed
        through a whitelist in app/rclone.py; credentials never surface."""
        from .rclone import remote_info
        return json.dumps(remote_info())

    @Slot(result=str)
    def appFolder(self) -> str:
        """Absolute path of the app folder. Used by QML to validate that
        mount targets are not the app folder itself."""
        return str(ROOT)

    # ─────────────────────── settings / misc ─────────────────────────
    @Slot(result="QVariantMap")
    def getSettings(self) -> dict:
        return config.load()

    @Slot(result=str)
    def getPresets(self) -> str:
        """Caching presets + which one (if any) matches the live config.
        JSON string — QVariantMap lists don't marshal reliably to QML."""
        try:
            s = config.load()
            active = config.match_preset(s)
            presets = [{"key": k, "label": p["label"], "blurb": p["blurb"],
                        "best_for": p["best_for"], "values": dict(p["values"]),
                        "active": active == k}
                       for k, p in config.CACHE_PRESETS.items()]
            return json.dumps({"presets": presets, "active": active})
        except Exception:
            return '{"presets": [], "active": null}'

    @Slot("QVariantMap")
    def saveSettings(self, new_settings):
        try:
            old_vfs = {k: config.load().get(k) for k in MOUNT_KEYS}
            merged = config.save(dict(new_settings))
            self._settings = merged
            self.settingsChanged.emit(json.dumps(merged))
            self.log_event("Settings saved")
            changed_vfs = [k for k in MOUNT_KEYS
                           if old_vfs[k] != merged.get(k)]
            if changed_vfs:
                self.toast(TOAST_WARN, "Remount required",
                           "Cache/bandwidth changes apply after remount")
        except Exception as e:   # surface any failure as a toast, never a silent slot error
            self.toast(TOAST_ERROR, "Save failed", str(e))

    @Slot(result=bool)
    def closeAllowed(self) -> bool:
        if self._force_quit:
            return True
        return not bool(config.load().get("close_to_tray", True))

    # ───────────────────────── quick links ──────────────────────────
    @Slot(result=str)
    def getLinks(self) -> str:
        """Pull-style payload: the one-shot emission would race engine load
        (same pattern as getVersions), so Main.qml pulls on completion."""
        try:
            return json.dumps(config.load().get("links") or [])
        except Exception:
            return "[]"

    @Slot(str)
    def saveLinks(self, links_json: str):
        try:
            links = json.loads(links_json)
            if not isinstance(links, list):
                raise ValueError("expected a list of links")
            merged = config.save({"links": links})
            kept = merged.get("links") or []
            self._settings = merged
            self.linksChanged.emit(json.dumps(kept))
            if len(kept) != len(links):
                dropped = len(links) - len(kept)
                self.toast(TOAST_WARN, "Links saved",
                           f"{dropped} invalid entr{'y' if dropped == 1 else 'ies'} dropped")
            else:
                self.log_event(f"Quick links saved ({len(kept)})")
        except Exception as e:
            self.toast(TOAST_ERROR, "Save failed", str(e))

    @Slot(str)
    def openLink(self, target: str):
        """Open an http(s)/file url or a local path (Explorer / assoc app)."""
        t = str(target or "").strip()
        if not t:
            return
        if self._selftest_mode():
            self.log_event(f"[selftest] open suppressed: {t}")
            return
        try:
            has_scheme = re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", t)
            url = QUrl(t) if has_scheme else QUrl.fromLocalFile(t)
            if QDesktopServices.openUrl(url):
                self.log_event(f"Opened: {t}")
            else:
                self.toast(TOAST_WARN, "Couldn't open", t[:80])
        except Exception as e:
            self.toast(TOAST_ERROR, "Open failed", str(e))

    @Slot(str)
    def openLibrary(self, key: str):
        """Deep-link a library section in Plex Web (falls back to web root)."""
        from .plexm import PlexManager, plex_base_url
        base = plex_base_url().rstrip("/")
        mid = PlexManager.machine_id()
        target = (f"{base}/web/index.html#!/media/{mid}/{key}" if mid
                  else f"{base}/web")
        self.openLink(target)

    @Slot()
    def hiddenToTray(self):
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            self.toast(TOAST_INFO, "Still running",
                       "Minimized to tray — use the tray icon to restore or quit")

    @Slot()
    def quitApp(self):
        self._force_quit = True
        from PySide6.QtGui import QGuiApplication
        QGuiApplication.quit()

    @Slot(result=bool)
    def isStartupEnabled(self) -> bool:
        return (STARTUP_FOLDER / LAUNCHER_VBS).exists()

    @staticmethod
    def _launcher_is_managed(target: Path) -> bool:
        """True when the Startup VBS byte-matches our managed copy — never
        delete or overwrite a file we didn't install."""
        try:
            return target.read_bytes() == LAUNCHER_SOURCE.read_bytes()
        except OSError:
            return False

    @Slot(bool)
    def toggleStartup(self, enabled: bool):
        target = STARTUP_FOLDER / LAUNCHER_VBS
        try:
            if enabled:
                # Validate the source BEFORE touching the destination: a
                # delete-then-copy would destroy the working autostart entry
                # on a failed copy.
                if not LAUNCHER_SOURCE.is_file():
                    raise OSError(f"Launcher source missing: {LAUNCHER_SOURCE}")
                STARTUP_FOLDER.mkdir(parents=True, exist_ok=True)
                if target.exists() and not self._launcher_is_managed(target):
                    aside = target.with_name(LAUNCHER_VBS + ".user")
                    target.rename(aside)
                    self.log_event(f"Custom startup launcher kept as {aside.name}")
                    self.toast(TOAST_WARN, "Start at logon",
                               f"Existing custom launcher kept as {aside.name}")
                tmp = target.with_suffix(".tmp")
                shutil.copy2(str(LAUNCHER_SOURCE), str(tmp))
                os.replace(str(tmp), str(target))   # atomic; old entry survives failure
                self.log_event("Startup shortcut created")
                self.toast(TOAST_SUCCESS, "Start at logon", "Enabled")
            else:
                if not target.exists():
                    self.toast(TOAST_INFO, "Start at logon", "Already disabled")
                elif self._launcher_is_managed(target):
                    target.unlink()
                    self.log_event("Startup shortcut removed")
                    self.toast(TOAST_INFO, "Start at logon", "Disabled")
                else:
                    self.log_event("Startup launcher differs from managed copy — left untouched")
                    self.toast(TOAST_WARN, "Start at logon",
                               "launch-controller.vbs is custom — left untouched")
        except OSError as e:
            self.toast(TOAST_ERROR, "Startup toggle failed", str(e))

    # ─────────────────────────── shutdown ────────────────────────────
    def shutdown(self):
        self._stop.set()
        if self._poll_thread is not None:
            self._poll_thread.join(timeout=3)
        # Best-effort reap of action/heal/version threads; every emit path
        # bails on _stop, and main() hard-exits right after us, so a slow
        # daemon can no longer crash interpreter teardown.
        deadline = time.monotonic() + 2.0
        for t in self._threads:
            if t is self._poll_thread or not t.is_alive():
                continue
            t.join(timeout=max(0.0, deadline - time.monotonic()))
            if time.monotonic() >= deadline:
                break
