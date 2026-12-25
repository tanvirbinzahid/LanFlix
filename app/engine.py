"""Monitoring + self-healing engine without Qt (used by the CLI and its
dashboard; the Windows dashboard runs the same policies in bridge.py).

Policies mirror bridge.py exactly:
  auto-heal     remount only on health state 'disconnected' and no user stop;
                cooldown 120 s, max 3 attempts, budget restored after 600 s ok;
                slow/degraded never trigger a restart; Plex never auto-restarted
                for a mount problem.
  Plex watchdog restart Plex only when its process is up but its API has been
                silent for 3 checks (30 s apart), the mount is healthy, cooldown
                300 s, max 3 attempts (reset after 15 min healthy).
  trash guard   once Plex answers, turn OFF autoEmptyTrash (setting
                plex_trash_guard), so an outage can never commit mass removals.

Headless watcher extras (`lanflix watch`, see plexhealth.py):
  crash recovery  with --plex: Plex's process gone (not stopped by a person)
                  -> start it again after 2 checks; backoff 30 s .. 10 min;
                  the cause is read from Plex's own log.
  responsiveness  every 60 s time a database-backed request: fast / busy /
                  stalled, and say WHAT Plex is busy with. Busy is never
                  "fixed" by a restart (it would only lose the work); stalled
                  with nothing running for 10 min is a hang -> restart.
  stuck scans     a scan at the same progress for 2 h is reported.
  tuning guard    libraries on the media mount -> keep Plex's scan settings
                  network-friendly (setting plex_tuning; every 6 h).
  refresh resume  a `lanflix plex refresh --metadata` is re-issued after any
                  Plex restart until Plex reports it finished.
  write guard     playback needs database WRITES; a big refresh/scan can block
                  them ("busy database" in Plex's log -> "An error occurred
                  loading items to play"). When that happens while someone
                  watches or has just pressed play, or someone starts
                  watching during a metadata refresh, the refresh is cancelled
                  and continues in plex_heavy_hours (default 01-07) when nobody
                  is watching. With nobody there it is left alone: cancelling
                  every scan at the first busy line meant none ever finished.
  scan shield     no route to the servers (Wi-Fi gone) -> stop library scans at
                  once: Plex reads a failed listing as "deleted" and hid 9,900
                  films in 10 minutes on 2026-12-20.
  restore         files Plex marks missing that are on the mount again: rescan
                  their folders (restore.py, setting plex_restore).
  overdue scans   Plex counts its scan interval from its own start: with a
                  restart every morning it scanned once a day, and a library
                  whose scan was cut off waited for days (TV: 43 h, no new
                  episodes, 2026-12-25). A library not scanned for the
                  interval is scanned from here, the most overdue first, one
                  at a time (setting plex_rescan).
  pressure        memory thrashing / no swap on a small box is reported.
Events go to <config>/events.log so `lanflix logs events` and the dashboard
see what a background `lanflix watch` did.
"""
from __future__ import annotations

import collections
import os
import socket
import threading
import time

from .config import DATA_DIR, load
from .health import HealthModel
from .util import cpu_percent_between, cpu_ticks, disk_stats, memory_stats, uptime_hours

# Tests only: LANFLIX_TIMER_SCALE=0.1 runs every timer 10x faster.
try:
    _S = max(0.001, float(os.environ.get("LANFLIX_TIMER_SCALE", "1")))
except ValueError:
    _S = 1.0

HEAL_COOLDOWN_S = 120.0
HEAL_MAX_ATTEMPTS = 3
HEAL_STABLE_RESET_S = 600.0
HEAL_SLOW_RETRY_S = (1800.0) * _S        # after 3 failed heals: keep trying, this often
PLEX_WD_SLOW_S = (1800.0) * _S           # same for the Plex watchdog
PLEX_WD_INTERVAL_S = (30.0) * _S
PLEX_WD_COOLDOWN_S = (300.0) * _S
PLEX_WD_MAX_ATTEMPTS = 3
CRASH_BACKOFF_S = tuple(x * _S for x in (30.0, 60.0, 120.0, 300.0, 600.0))
CRASH_RESET_S = (1800.0) * _S
PERF_INTERVAL_S = (60.0) * _S
STALL_RESTART_S = (600.0) * _S
BUSY_NOTE_S = (1800.0) * _S
STUCK_SCAN_S = (7200.0) * _S
TUNE_INTERVAL_S = (6 * 3600.0) * _S
TUNE_RETRY_S = (300.0) * _S         # a failed tuning (Plex busy starting up) is retried soon
REFRESH_DONE_QUIET_S = (900.0) * _S
REFRESH_MAX_AGE_S = (7 * 86400.0) * _S
PRESSURE_NOTE_S = (1800.0) * _S
WRITE_GUARD_COOLDOWN_S = (300.0) * _S     # between two cancels
WRITE_NOTE_S = (1800.0) * _S              # repeat "writes blocked, nothing to pause"
PAUSE_HOLD_S = (1800.0) * _S              # a pause for playback lasts at least this long
BUSY_IDLE_HOLD_S = (300.0) * _S           # ...but only this long for a busy database with nobody
                                          # watching: long enough for a failed play to be retried,
                                          # short enough that the refresh isn't stuck at 2 min per 30
ACTION_STUCK_S = (600.0) * _S             # an action running longer is released as stuck
DRAIN_GRACE_S = (600.0) * _S              # queued metadata still running this long after a pause
DRAIN_EVERY_S = (3600.0) * _S             # at most one queue-clearing restart per hour
JAM_HEAL_S = (90.0) * _S                  # mount jammed this long -> abort + remount
# smaller jam: this many unanswered reads for STUCK_HEAL_S -> reset when nobody watches
STUCK_WAITING = int(os.environ.get("LANFLIX_STUCK_WAITING", "100") or 100)
STUCK_HEAL_S = (300.0) * _S
STUCK_CHECK_S = (60.0) * _S               # ask Plex for viewers at most this often
STUCK_EVERY_S = (1800.0) * _S             # at most one such reset per 30 min
HUNG_READ_S = (600.0) * _S                # one Plex process blocked on the mount, not a byte read
                                          # for this long = hung (a dead source server)
HUNG_CHECK_S = (60.0) * _S
UNDEAD_S = (120.0) * _S                   # killed this long ago and still there: the kill can't work
REDO_AFTER_S = (120.0) * _S               # after a hang fix: restart what it stopped this much later
REDO_ONCE_S = (86400.0) * _S              # ...but an item at most once a day (a dead file hangs again)
ART_CHECK_S = (300.0) * _S                # artwork download: is the worker alive?
ART_DAILY_S = (86400.0) * _S              # and look for new gaps this often
CANCEL_RETRY_S = (60.0) * _S              # a cancel Plex didn't answer is retried this soon
FS_CHECK_S = (600.0) * _S                 # kernel log scan for disk/filesystem errors
FS_NOTE_S = (3600.0) * _S                 # repeat a storage warning at most hourly
SCHED_CHECK_S = (20.0) * _S               # scheduled restart: how often to look
PLAY_RECENT_S = (180.0) * _S              # a play button pressed this recently counts as "someone is there"
SHIELD_EVERY_S = (5.0) * _S               # network away: make sure this often that no scan runs
RESTORE_FIRST_S = (180.0) * _S            # hidden films: first look after the watcher starts
RESTORE_AFTER_S = (60.0) * _S             # ...and after an outage: before REDO_AFTER_S scans the whole library
RESTORE_EVERY_S = (1800.0) * _S           # ...and then this often
RESCAN_FIRST_S = (600.0) * _S             # overdue library scans: let a fresh start settle first
RESCAN_CHECK_S = (600.0) * _S
RESCAN_NEXT_S = (120.0) * _S              # one was started: look for the next library this soon
RESCAN_RETRY_S = (3600.0) * _S            # the same library again at most this often
RESCAN_GRACE_S = 1800.0                   # Plex's own scheduled scan goes first (wall clock)
EVENTS_LOG = DATA_DIR / "events.log"


def log_event(msg: str) -> str:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}"
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(EVENTS_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    return line


class Engine:
    def __init__(self, heal: bool = True, on_event=None, manage_plex: bool = False,
                 light: bool = False):
        self.health = HealthModel()
        self.heal = heal
        self.on_event = on_event
        self.manage_plex = manage_plex      # this watcher owns Plex's lifecycle (--plex)
        self.light = light                  # headless: skip per-library counts each tick
        self.history = {k: collections.deque(maxlen=120) for k in ("cpu", "ram", "mount")}
        self._cpu_prev = cpu_ticks()
        self._lock = threading.Lock()
        self._busy = False
        self._action: dict = {}             # the running action: name, since, token
        # auto-heal
        self._heal_attempts = 0
        self._heal_last = 0.0
        self._heal_stable_since: float | None = None
        self._heal_exhausted = False
        # plex watchdog
        self._wd = {"misses": 0, "down_since": 0.0, "attempts": 0, "last": 0.0, "next": 0.0}
        self._trash_done = False
        self._prev = {}
        # crash recovery
        self._crash = {"misses": 0, "attempts": 0, "next": 0.0, "up_since": None}
        # responsiveness / tuning / resume (results come from a worker thread)
        self._perf = {"state": None, "cand": None, "cand_n": 0, "since": 0.0,
                      "stall_idle_since": None, "busy_note": 0.0, "next": 0.0,
                      "sample": None, "acts": None, "busy_with": ""}
        self._perf_result = None
        self._perf_running = False
        self._scans: dict[str, list] = {}     # uuid -> [progress, since, reported]
        self._tune_next = 0.0
        self._pressure = {}
        self._pressure_note: float | None = None
        self._plex_back = False               # Plex came back since last refresh issue
        from .plexhealth import LogTail
        self._logtail = LogTail()             # Plex log: "busy database" = writes failing
        self._guard_next = 0.0
        self._write_note: float | None = None
        self._was_heavy: bool | None = None   # inside plex_heavy_hours at the last check
        self._drain = {"since": None, "last": -1e18}
        self._jam_since: float | None = None
        self._cancel_fails = 0
        self._fs = {"next": 0.0, "note": None, "seen": 0, "last": None}
        self._sched = {"next": 0.0, "waiting": None}
        self._stuck = {"since": None, "next": 0.0, "last": -1e18, "noted": False}
        self._hung = {"seen": {}, "next": 0.0, "noted": set(), "redo": None, "redone": {}}
        self._art = {"next": 0.0, "respawned": -1e18}
        self._play_seen = -1e18               # last time someone pressed play / reported progress
        self._guard_cancel = -1e18            # last time background work was cancelled for playback
        self._shield = {"lost": None, "next": 0.0, "sections": set(), "busy": False}
        self._restore = {"next": time.monotonic() + RESTORE_FIRST_S, "thread": None, "tried": {}}
        self._rescan = {"next": time.monotonic() + RESCAN_FIRST_S, "started": {}}

    def event(self, msg: str) -> None:
        line = log_event(msg)
        if self.on_event:
            self.on_event(line)

    # ── snapshot ──
    def status(self) -> dict:
        from .plexm import PlexManager
        from .rclone import RcloneManager, current_mount, current_remote
        cur = cpu_ticks()
        cpu = cpu_percent_between(self._cpu_prev, cur)
        self._cpu_prev = cur
        mem = memory_stats()
        procs = RcloneManager.processes()
        pproc = PlexManager.processes()
        reachable = PlexManager.reachable()
        h = self.health.diagnostics()
        mount = str(current_mount())
        st = {
            "time": time.time(),
            "link": {"remote": current_remote(), "target": mount},
            "rclone": {"running": bool(procs), "pids": [p["pid"] for p in procs]},
            "mount": {"healthy": h.get("state") in ("ok", "slow", "degraded"),
                      "path": mount},
            "health": h,
            "plex": {"running": bool(pproc) or reachable, "reachable": reachable,
                     "libraries": PlexManager.libraries() if reachable and not self.light else [],
                     "perf": {"state": self._perf["state"],
                              "db_ms": (self._perf["sample"] or {}).get("db_ms"),
                              "busy_with": self._perf["busy_with"]}},
            "heal": {"enabled": self.heal and bool(load().get("auto_heal", True)),
                     "attempts": self._heal_attempts, "max": HEAL_MAX_ATTEMPTS,
                     "busy": self._busy},
            "system": {"cpu_pct": round(cpu), "memory": mem, "pressure": self._pressure,
                       "storage": self._fs["last"],
                       "uptime_hours": round(uptime_hours(), 1),
                       "hostname": socket.gethostname()},
            "disk": disk_stats(str(DATA_DIR)) if DATA_DIR.exists() else {},
        }
        self.history["cpu"].append(st["system"]["cpu_pct"])
        self.history["ram"].append(int(mem.get("used_pct") or 0))
        self.history["mount"].append(1 if st["mount"]["healthy"] else 0)
        return st

    # ── one control-loop step (call every few seconds) ──
    def tick(self, st: dict) -> None:
        self._release_stuck_action()
        self._edges(st)
        if self.heal:
            self._scan_shield()               # first: every second counts here
            self._auto_heal(st)
            self._plex_watchdog(st)
            self._trash_guard(st)
            self._perf_tick(st)
            self._scheduled_restart()
            self._stuck_reads(st)
            self._hung_readers(st)
            self._artwork_keeper()
            self._restore_hidden(st)
            self._scan_keeper(st)

    # ── scans on a network that comes and goes (2026-12-20) ──
    def _scan_shield(self, now: float | None = None, online=None) -> None:
        """No route to the source servers: stop library scans before Plex takes every
        film for deleted; start them again when the network is back."""
        if os.name == "nt":
            return
        from . import restore
        now = time.monotonic() if now is None else now
        s = self._shield
        if (online or restore.online)():
            if s["lost"] is not None:
                away, s["lost"] = now - s["lost"], None
                self.event(f"Network back after {away / 60:.0f} min" if away >= 90 else
                           f"Network back after {away:.0f} s")
                if s["sections"]:
                    self._plan_redo(now, sections=s["sections"])
                    s["sections"] = set()
                self._restore["next"] = min(self._restore["next"], now + RESTORE_AFTER_S)
            return
        if s["lost"] is None:
            s.update(lost=now, next=0.0)
            self.event("Network gone (no route to the source servers) - library scans stop until it is back, "
                       "so Plex doesn't take the films for deleted")
        if now < s["next"] or s["busy"]:
            return
        s["next"], s["busy"] = now + SHIELD_EVERY_S, True
        threading.Thread(target=self._stop_scans, name="shield", daemon=True).start()

    def _stop_scans(self) -> None:
        from . import plexhealth as ph
        try:
            acts = ph.activities()
            scans = [a for a in acts or [] if a["type"] in ph.SCAN_TYPES]
            if scans or acts is None:
                self._shield["sections"] |= {str(a["section"]) for a in scans if a.get("section")}
                ph.cancel_refresh()
        finally:
            self._shield["busy"] = False

    def _restore_hidden(self, st: dict, now: float | None = None) -> None:
        """Films Plex marked missing whose files are there: rescan their folders (own thread)."""
        now = time.monotonic() if now is None else now
        r = self._restore
        if now < r["next"] or os.name == "nt" or (r["thread"] is not None and r["thread"].is_alive()):
            return
        r["next"] = now + RESTORE_EVERY_S
        if str(load().get("plex_restore", "on")) == "off" or not st["plex"]["reachable"] or not st["mount"]["healthy"]:
            return
        from . import artwork as art
        from .plexm import _plex_is_local
        if not _plex_is_local() or not os.path.exists(art.db_path()):
            return
        r["thread"] = threading.Thread(target=self._restore_worker, name="restore", daemon=True)
        r["thread"].start()

    def _scan_keeper(self, st: dict, now: float | None = None, wall: float | None = None) -> None:
        """Scan a library that Plex has not finished scanning for its interval, so new films and
        episodes arrive even when Plex's own scan was missed or cut off by a restart."""
        now = time.monotonic() if now is None else now
        wall = time.time() if wall is None else wall
        k = self._rescan
        if now < k["next"] or os.name == "nt":
            return
        k["next"] = now + RESCAN_CHECK_S
        t = self._restore["thread"]
        if (str(load().get("plex_rescan", "on")) == "off" or self._busy
                or not st["plex"]["reachable"] or not st["mount"]["healthy"]
                or self._shield["lost"] is not None or self._hung.get("redo")
                or (t is not None and t.is_alive())):      # hidden films first; never two on one library
            return
        from . import plexhealth as ph
        from .plexm import PlexManager, _on_media_mount
        acts = ph.activities()
        if acts is None or any(a["type"] in ph.SCAN_TYPES for a in acts):
            return
        prefs = ph.read_prefs(("ScheduledLibraryUpdatesEnabled", "ScheduledLibraryUpdateInterval"))
        if (prefs.get("ScheduledLibraryUpdatesEnabled") or {}).get("value") not in ("1", "true"):
            return                                         # switched off in Plex: the owner's choice
        try:
            every = float(prefs["ScheduledLibraryUpdateInterval"]["value"])
        except (KeyError, TypeError, ValueError):
            return
        from . import scancut
        libs = [lb for lb in PlexManager.libraries() if lb.get("last_scanned")]
        last_scan = {str(lb["key"]): lb["last_scanned"] for lb in libs}
        cut = scancut.still_open(last_scan, REDO_AFTER_S)
        for key, t in cut.items():                         # Plex's stamp is wrong there: due now
            last_scan[key] = t - every - RESCAN_GRACE_S - 1
        due = sorted((last_scan[str(lb["key"])], str(lb["key"]), lb["title"]) for lb in libs
                     if wall - last_scan[str(lb["key"])] > every + RESCAN_GRACE_S
                     and any(_on_media_mount(p) for p in lb.get("paths", []))
                     and now - k["started"].get(str(lb["key"]), -1e18) >= RESCAN_RETRY_S)
        if not due:
            return
        last, key, title = due[0]
        late = wall - last
        if ph.sessions() != 0 and late < 2 * every:        # someone is watching: it can wait a little
            return
        r = PlexManager.scan_library(key)
        k["started"][key] = now
        k["next"] = now + RESCAN_NEXT_S
        self.event((f"{title}: its last scan was cut off - " if key in cut else
                    f"{title}: last scan finished {late / 3600:.0f} h ago (missed or cut off) - ")
                   + ("looking for new films and episodes now" if r.get("ok") else f"scan not started: {r.get('msg')}"))

    def _restore_worker(self) -> None:
        from . import restore
        from .rclone import current_mount
        try:
            restore.run(self.event, str(current_mount()), hold=self._restore_hold, tried=self._restore["tried"])
        except Exception as e:                # never take the watcher down with it
            self.event(f"Restore of hidden films stopped: {type(e).__name__}: {e} - next try in "
                       f"{int(RESTORE_EVERY_S / 60)} min")

    def _restore_hold(self) -> bool:
        """Not now: network or mount away, an action running, or playback just needed the database."""
        return bool(self._shield["lost"] is not None or self._busy or self.health.reconnecting
                    or time.monotonic() - self._guard_cancel < WRITE_GUARD_COOLDOWN_S)

    def _stuck_reads(self, st: dict, now: float | None = None) -> None:
        """A smaller jam than JAM_WAITING: >= STUCK_WAITING reads unanswered
        for STUCK_HEAL_S while listings still work (2026-12-14: 860 stuck
        reads, films wouldn't start, the 1,000 alarm never fired). Another
        stream may still play next to it, so this reset waits for nobody
        watching; the big jam alarm (_heal_jam) doesn't wait."""
        from .rclone import RcloneManager
        now = time.monotonic() if now is None else now
        s = self._stuck
        waiting = st["health"].get("fuse_waiting")
        if waiting is None or waiting < STUCK_WAITING or st["health"].get("state") == "jammed":
            s["since"], s["noted"] = None, False
            return
        if s["since"] is None:
            s["since"] = now
        if (now - s["since"] < STUCK_HEAL_S or now < s["next"] or now - s["last"] < STUCK_EVERY_S
                or self._busy or RcloneManager.stopped_by_user() or not bool(load().get("auto_heal", True))):
            return
        s["next"] = now + STUCK_CHECK_S
        mins = int((now - s["since"]) / 60) or 1
        from .plexhealth import sessions
        n = sessions() or 0
        if n:
            if not s["noted"]:
                s["noted"] = True
                self.event(f"Mount: {waiting:,} reads stuck for {mins} min (films may not start) - "
                           f"{n} watching, so the reset waits until they stop")
            return
        s["last"] = now
        s["since"], s["noted"] = None, False
        self.event(f"Mount: {waiting:,} reads stuck for {mins} min - films may not start. Nobody "
                   "watching: resetting the mount")
        self._reset_mount("remount_stuck")

    def _hung_readers(self, st: dict, now: float | None = None, scan=None, kill=None) -> None:
        """A FEW reads hung for minutes (a dead source server) - _stuck_reads only
        sees mass jams. Background helpers (scanner/matcher) are killed at once,
        even while someone watches: they hold the database and the refresh, and
        Plex retries those items later. Plex itself or a stream hung: reset the
        mount when nobody watches (same rule as _stuck_reads). So does a helper
        that survived its kill: inside an uninterruptible read not even SIGKILL
        lands, only the reset ends the read (up to 2026-12-24 six such processes
        were "stopped" again every 10 min and kept all of Plex's metadata workers)."""
        from . import stuckproc
        from .rclone import RcloneManager, current_mount
        now = time.monotonic() if now is None else now
        h = self._hung
        if now < h["next"] or os.name == "nt":
            return
        h["next"] = now + HUNG_CHECK_S
        if self._busy or RcloneManager.stopped_by_user() or not bool(load().get("auto_heal", True)):
            return
        self._redo_stopped(now)
        mount = str(current_mount() or "")
        rows = (scan or stuckproc.blocked_readers)(mount)
        seen, alive = h["seen"], {}
        key = lambda r: (r["pid"], r.get("tid", r["pid"]))   # noqa: E731 - per thread
        for r in rows:
            prev = seen.get(key(r))
            if prev and prev[1] == r["rchar"]:
                alive[key(r)] = prev                       # still not a byte further
            else:
                alive[key(r)] = (now, r["rchar"], r["file"])
        h["seen"] = alive
        here = {r["pid"] for r in rows}
        killed = h["killed"] = {p: t for p, t in h.get("killed", {}).items() if p in here}   # the others died
        hung = [r for r in rows if now - alive[key(r)][0] >= HUNG_READ_S
                or now - killed.get(r["pid"], 1e18) >= UNDEAD_S]
        if not hung:
            h["noted"] = {k for k in h["noted"] if any(p in {a[0] for a in alive} for p in k)}
            return
        kill = kill or (lambda pid: os.kill(pid, 9))
        helpers = [r for r in hung if r["comm"] in stuckproc.KILLABLE and r["pid"] not in killed]
        from . import plexhealth as ph
        acts = ph.activities() or []
        scanning = {str(a["section"]) for a in acts if a["type"] in ph.SCAN_TYPES and a.get("section")}
        others = [r for r in hung if r["comm"] not in stuckproc.KILLABLE or r["pid"] in killed]
        if helpers:
            mins = int(max(now - alive[key(r)][0] for r in helpers) / 60)
            done, gone = [], set()
            items = set()
            for r in helpers:
                if r["pid"] not in gone:
                    item = r.get("item", stuckproc.item_of(r["pid"]))
                    try:
                        kill(r["pid"])
                        if item:
                            items.add(item)
                        gone.add(r["pid"])
                        killed[r["pid"]] = now
                        done.append(r)
                    except OSError:
                        pass
                alive.pop(key(r), None)
            if done:
                srcs = sorted({stuckproc.source_of(r["file"], mount) for r in done})
                self.event(f"Mount: {len(done)} Plex background job(s) hung {mins}+ min reading from "
                           f"{', '.join(srcs)} (source not answering?) - stopped them; their items are "
                           f"refreshed again in {int(REDO_AFTER_S / 60)} min. E.g. "
                           f"{os.path.basename(done[0]['file'])}")
                self._plan_redo(now, items=items)
        if others:
            from .plexhealth import sessions
            n = sessions() or 0
            pids = tuple(sorted({r["pid"] for r in others}))
            srcs = sorted({stuckproc.source_of(r["file"], mount) for r in others})
            # no source name here: inside Plex the open file isn't necessarily the hung thread's
            what = f"{len(others)} Plex read(s)"
            del srcs
            if n:
                if pids not in h["noted"]:
                    h["noted"].add(pids)
                    self.event(f"Mount: {what} hung for {int(HUNG_READ_S / 60)}+ min (scans/analysis "
                               f"stop there) - {n} watching, so the mount reset waits until they stop")
                return
            for r in others:
                alive.pop(key(r), None)
                if r["pid"] in killed:          # should it survive the reset too: not one every minute
                    killed[r["pid"]] = now + HUNG_READ_S - UNDEAD_S
            h["noted"].discard(pids)
            self.event(f"Mount: {what} hung for {int(HUNG_READ_S / 60)}+ min. Nobody watching: "
                       "resetting the mount (what it stops is started again after)")
            self._reset_mount("remount_hung")
            self._plan_redo(now, sections=scanning, refresh=True)

    def _artwork_keeper(self, now: float | None = None, wall: float | None = None) -> None:
        """Keep the missing-artwork download (app/artwork.py) running until it is done,
        and start a new pass once a day so new items get their pictures too (user,
        2026-12-18: "the server should periodically refresh")."""
        from . import artwork as art
        now = time.monotonic() if now is None else now
        wall = time.time() if wall is None else wall
        a = self._art
        if now < a["next"]:
            return
        a["next"] = now + ART_CHECK_S
        if str(load().get("artwork_auto", "daily")) == "off" or os.name == "nt":
            return
        from .plexm import _plex_is_local
        if not _plex_is_local() or not self._art.get("db_ok", os.path.exists(art.db_path())):
            return                                    # Plex's database isn't on this machine
        s = art.load_state()
        if s and s.get("done"):
            if not s.get("announced"):
                s["announced"] = True
                art.save_state(s)
                self.event("Artwork download finished - " + art.summary(s))
            if wall - float(s.get("updated", 0)) < ART_DAILY_S:
                return
            s = None                                  # a day later: look for new gaps
        if s and (art.alive(s.get("pid")) or art.STOP.exists() or s.get("stopped") == "disk full"):
            return
        if now - a["respawned"] < 2 * ART_CHECK_S:     # it died again right away: give it time
            return
        a["respawned"] = now
        if s:
            art.spawn()
            self.event("Artwork download was not running - started it again where it stopped ("
                       + art.summary(s) + ")")
            return
        from .plexm import PlexManager
        libs = sorted((lb for lb in PlexManager.libraries(refresh=True) if lb.get("type") in ("movie", "show")),
                      key=lambda lb: int(lb.get("count") or 0))
        if not libs:
            return
        r = art.start([(str(lb["key"]), lb.get("title") or str(lb["key"]), lb["type"]) for lb in libs])
        self.event("Artwork check (daily): looking for missing posters/backgrounds - " + r["msg"])

    def _plan_redo(self, now: float, sections=(), items=(), refresh: bool = False) -> None:
        r = self._hung.get("redo") or {"sections": set(), "items": set(), "refresh": False}
        r["sections"] |= {str(x) for x in sections}
        r["items"] |= set(items)
        r["refresh"] = r["refresh"] or refresh
        r["at"] = now + REDO_AFTER_S
        self._hung["redo"] = r
        from . import scancut
        scancut.note(sections)           # on disk: lost neither to a restart nor to Plex's stamp

    def _redo_stopped(self, now: float) -> None:
        """Restart what a hang fix stopped (user, 2026-12-16: "the detector should
        restart the scan if it stopped anything"): scans of the libraries that
        were scanning, single items whose matcher was killed, and the artwork
        refresh's current library - each only if it isn't running again anyway."""
        from . import plexhealth as ph
        r = self._hung.get("redo")
        if not r or now < r["at"] or self.health.reconnecting:
            return
        t = self._restore["thread"]
        if r["sections"] and t is not None and t.is_alive():
            return                       # hidden films first: a full scan would hold them up for hours
        acts = ph.activities()
        if acts is None:                 # Plex not answering yet: next minute
            return
        self._hung["redo"] = None
        running = {str(a["section"]) for a in acts if a["type"] in ph.SCAN_TYPES and a.get("section")}
        m = ph.refresh_marker()
        done = []
        secs = sorted(r["sections"] - running)
        if secs:
            ok = ph.issue_refresh(secs, force=False)["sections"]
            if ok:
                done.append("scan of " + ", ".join(ph.library_name(m or {}, k) for k in ok))
        redone = self._hung.setdefault("redone", {})
        for k in [k for k, t in redone.items() if now - t > REDO_ONCE_S]:
            del redone[k]
        items = sorted(i for i in r["items"] if i not in redone)
        if items:
            n = ph.refresh_items(items)
            for i in items:
                redone[i] = now
            if n:
                done.append(f"metadata of {n} item(s)")
        if (r["refresh"] and m and not m.get("paused") and m.get("sections")
                and not ph.metadata_active(acts)):
            cur = ph.batch(m)
            if ph.issue_refresh(cur, force=True)["sections"]:
                m.update(issued=time.time(), quiet_since=None)
                ph.save_refresh_marker(m)
                done.append(f"artwork refresh of {ph.batch_names(m, cur)}")
        if done:
            self.event("After the hang fix: started again - " + "; ".join(done))

    def _reset_mount(self, name: str) -> None:
        """Release every read stuck on the mount and mount again (background)."""
        from .rclone import RcloneManager, current_mount, fuse_abort
        self.health.reconnecting = True
        self.health.invalidate()

        def reset():
            from . import plexhealth as ph
            if any(a["type"] in ph.SCAN_TYPES for a in ph.activities() or []):
                ph.cancel_refresh()           # the folder is empty for a moment: no scan may see that
            aborted = fuse_abort(current_mount())
            r = RcloneManager.restart(timeout=120)
            return {**r, "msg": ("stuck requests released; " if aborted else "") + str(r.get("msg", ""))}

        def done(r):
            self.health.reconnecting = False
            self.health.invalidate()
            self.event(f"Mount reset: {r.get('msg', '')}" if r.get("ok")
                       else f"Mount reset FAILED: {r.get('msg', '')}")
        self.run_action(name, reset, done)

    def _scheduled_restart(self, now_dt=None) -> None:
        """Run the restart_schedule (schedule.py). Checked every SCHED_CHECK_S;
        settings are re-read each time (another process - the dashboard or
        `lanflix schedule` - may have changed them)."""
        import datetime as dt

        from . import schedule as sc
        from .config import load as load_settings
        now = time.monotonic()
        if now < self._sched["next"]:
            return
        self._sched["next"] = now + SCHED_CHECK_S
        cfg = load_settings(refresh=True)
        p = sc.parse(cfg.get("restart_schedule", "off"))
        if not p or p["kind"] == "off":
            return
        wait = int(cfg.get("restart_wait", "120") or 0)
        what = cfg.get("restart_what", "all")

        def viewers():
            from .plexhealth import sessions
            return sessions() or 0
        verdict, slot = sc.decide(p, now_dt or dt.datetime.now(), sc.read_last(), wait, viewers)
        if verdict == "idle":
            return
        label = f"{slot:%H:%M}"
        if verdict == "late":
            sc.write_last(slot)
            if self._sched["waiting"] == label:
                self.event(f"Scheduled restart ({label}) skipped: someone was watching for "
                           f"{wait} min - next one as planned")
            self._sched["waiting"] = None
            return
        if verdict == "wait":
            if self._sched["waiting"] != label:
                self._sched["waiting"] = label
                self.event(f"Scheduled restart ({label}) waits: someone is watching - restarting "
                           f"when they stop (up to {wait} min)")
            return
        if self.run_action("scheduled restart", lambda: sc.restart(what)):
            sc.write_last(slot)
            self._sched["waiting"] = None
            self.event(f"Scheduled restart ({label}): restarting {sc.WHAT.get(what, what)}")
            self.health.invalidate()

    def _edges(self, st: dict) -> None:
        cur = {"mount": st["health"].get("state"), "plex": st["plex"]["reachable"]}
        if self._prev and not self.heal:      # a dashboard beside the watcher: the watcher writes the log
            self._plex_back = self._plex_back or (cur["plex"] and not self._prev["plex"])
        elif self._prev:
            # slow <-> degraded is the same news ("answers, but badly"): 14,000 lines in 18 days
            if cur["mount"] != self._prev["mount"] and {cur["mount"], self._prev["mount"]} != {"slow", "degraded"}:
                self.event(f"Mount health: {self._prev['mount']} -> {cur['mount']}")
            if cur["plex"] != self._prev["plex"]:
                self.event("Plex online" if cur["plex"] else "Plex unavailable")
                if cur["plex"]:
                    self._plex_back = True
        self._prev = cur

    def _auto_heal(self, st: dict) -> None:
        if not bool(load().get("auto_heal", True)) or self._busy:
            return
        from .rclone import RcloneManager
        state = str(st["health"].get("state") or "")
        now = time.monotonic()
        if state in ("ok", "reconnecting"):
            if self._heal_stable_since is None:
                self._heal_stable_since = now
            elif self._heal_attempts and now - self._heal_stable_since >= HEAL_STABLE_RESET_S:
                self._heal_attempts, self._heal_exhausted = 0, False
                self.event("Auto-heal budget restored (stable 10 min)")
            return
        self._heal_stable_since = None
        if state != "jammed":
            self._jam_since = None
        if state == "jammed" and not RcloneManager.stopped_by_user():
            self._heal_jam(st, now)
            return
        if state != "disconnected" or RcloneManager.stopped_by_user():
            return                         # slow/degraded/unknown: show, never restart
        label = self._heal_turn(now, "Auto-heal: remounting failed 3 times")
        if not label:
            return
        self.event(f"Auto-heal: remounting ({label})")
        self.health.reconnecting = True       # verdict shows RECONNECTING meanwhile
        self.health.invalidate()

        def done(_r):
            self.health.reconnecting = False
            self.health.invalidate()
        self.run_action("remount_auto", lambda: RcloneManager.start(timeout=120), done)

    def _heal_turn(self, now: float, gave_up: str) -> str:
        """May a heal run now? '' = not yet, else a label for the event.
        3 quick tries (2 min apart); after that it never gives up for good -
        a source server that is down for hours comes back by itself, and the
        mount must follow without anyone at the keyboard: one try every
        HEAL_SLOW_RETRY_S. A stable mount resets the budget (_auto_heal)."""
        if self._heal_attempts >= HEAL_MAX_ATTEMPTS:
            if not self._heal_exhausted:
                self._heal_exhausted = True
                self.event(f"{gave_up} - trying again every {int(HEAL_SLOW_RETRY_S / 60)} min "
                           "(lanflix health / the rclone log show why)")
                self._heal_last = now                  # first slow retry after a full interval
                return ""
            if now - self._heal_last < HEAL_SLOW_RETRY_S:
                return ""
            self._heal_attempts += 1
            self._heal_last = now
            return f"retry every {int(HEAL_SLOW_RETRY_S / 60)} min, try {self._heal_attempts}"
        if now - self._heal_last < HEAL_COOLDOWN_S:
            return ""
        self._heal_attempts += 1
        self._heal_last = now
        return f"attempt {self._heal_attempts}/{HEAL_MAX_ATTEMPTS}"

    def _heal_jam(self, st: dict, now: float) -> None:
        """rclone stopped answering reads: every film hangs, and nothing clears
        it by itself (2026-12-11: 93,092 requests waiting, Plex scanners frozen
        for 15 h). Playback is already broken, so this doesn't wait for an
        empty house: abort the FUSE connection (frees every stuck process at
        once) and mount again."""
        self._jam_since = self._jam_since or now
        if now - self._jam_since < JAM_HEAL_S:
            return
        label = self._heal_turn(now, "Mount stuck and 3 resets didn't fix it")
        if not label:
            return
        waiting = st["health"].get("fuse_waiting") or 0
        self.event(f"Mount stuck: rclone has not answered {waiting:,} file requests for "
                   f"{int((now - self._jam_since) / 60) or 1} min - films can't start. Resetting the "
                   f"mount ({label})")
        self._jam_since = None
        self._reset_mount("remount_jam")

    def _plex_watchdog(self, st: dict) -> None:
        if not bool(load().get("plex_watchdog", True)):
            return
        now = time.monotonic()
        w = self._wd
        if now < w["next"]:
            return
        w["next"] = now + PLEX_WD_INTERVAL_S
        from .plexm import PlexManager
        from .rclone import RcloneManager
        if not PlexManager.processes():
            w.update(misses=0, down_since=0.0, attempts=0)
            if st["plex"]["reachable"]:
                # Its API answers, so Plex IS running — just not under a name
                # we can see (another container/namespace). Starting a second
                # copy is the one thing we must never do.
                self._crash["misses"] = 0
                return
            self._crash_recovery(now)
            return
        c = self._crash
        c["misses"] = 0
        c["up_since"] = c["up_since"] or now
        if c["attempts"] and now - c["up_since"] >= CRASH_RESET_S:
            c["attempts"] = 0
        if st["plex"]["reachable"]:
            w.update(misses=0, down_since=0.0)
            if w["attempts"] and now - w["last"] > 900:
                w["attempts"] = 0
            return
        w["down_since"] = w["down_since"] or now
        w["misses"] += 1
        slow = w["attempts"] >= PLEX_WD_MAX_ATTEMPTS
        if (w["misses"] < 3 or self._busy or not RcloneManager.mount_healthy()
                or now - w["last"] < (PLEX_WD_SLOW_S if slow else PLEX_WD_COOLDOWN_S)):
            return
        w["attempts"] += 1
        w["last"] = now
        label = (f"retry every {int(PLEX_WD_SLOW_S / 60)} min" if slow
                 else f"attempt {w['attempts']}/{PLEX_WD_MAX_ATTEMPTS}")
        self.event(f"Plex watchdog: API silent {int(now - w['down_since'])}s - restarting ({label})")
        self.run_action("plex_watchdog", PlexManager.restart)
        w.update(misses=0, down_since=0.0)

    def _crash_recovery(self, now: float) -> None:
        """Plex's process is gone. Start it again if this watcher manages Plex
        and nobody stopped it on purpose; back off on repeated crashes."""
        c = self._crash
        c["up_since"] = None
        from .plexhealth import crash_cause, user_stopped
        from .plexm import PlexManager, _plex_is_local
        from .rclone import RcloneManager
        if not self.manage_plex or not _plex_is_local() or user_stopped():
            c["misses"] = 0
            return
        c["misses"] += 1
        if c["misses"] < 2 or self._busy or now < c["next"]:
            return
        if not RcloneManager.mount_healthy():
            return                      # start() would refuse anyway; mount heal comes first
        delay = CRASH_BACKOFF_S[min(c["attempts"], len(CRASH_BACKOFF_S) - 1)]
        c["attempts"] += 1
        c["next"] = now + delay
        c["misses"] = 0                 # a new attempt needs 2 fresh misses again
        cause = crash_cause()
        self.event(f"Plex is not running - starting it (recovery {c['attempts']}, next try in "
                   f"{int(delay)}s if it dies again)" + (f". Last Plex error: {cause}" if cause else ""))
        self.run_action("plex_recover", PlexManager.start)

    # ── responsiveness, busy-cause, tuning, refresh resume, pressure ──
    def _perf_tick(self, st: dict) -> None:
        now = time.monotonic()
        res, self._perf_result = self._perf_result, None
        if res is not None:
            self._on_perf(res, st, now)
        if now < self._perf["next"] or self._perf_running:
            return
        self._perf["next"] = now + PERF_INTERVAL_S
        if not st["plex"]["reachable"]:
            self._perf.update(state=None, cand=None, cand_n=0, stall_idle_since=None)
            return
        self._perf_running = True
        tune_due = now >= self._tune_next
        if tune_due:
            self._tune_next = now + TUNE_INTERVAL_S
        threading.Thread(target=self._perf_worker, args=(tune_due,), name="perf",
                         daemon=True).start()

    def _perf_worker(self, tune_due: bool) -> None:
        from . import plexhealth as ph
        try:
            sample, acts, pres = ph.probe(), ph.activities(), ph.pressure()
            chunk = self._logtail.read_new()
            blocked, plays = ph.count_write_blocked(chunk), ph.count_play_attempts(chunk)
            watching = ph.sessions()
            fs = None
            if os.name != "nt" and time.monotonic() >= self._fs["next"]:
                from .posix import fs_errors
                self._fs["next"] = time.monotonic() + FS_CHECK_S
                fs = fs_errors()
            tuned = None
            if tune_due:
                tuned = self._tune()
            self._perf_result = {"sample": sample, "acts": acts, "pressure": pres, "tuned": tuned,
                                 "blocked": blocked, "plays": plays, "sessions": watching, "fs": fs}
        except Exception as e:            # monitoring must never kill the watcher
            self._perf_result = {"sample": {"alive": None, "error": str(e)}, "acts": None,
                                 "pressure": {}, "tuned": None}
        finally:
            self._perf_running = False

    def _tune(self) -> dict | None:
        from . import plexhealth as ph
        from .plexm import _plex_is_local
        s = load()
        if not s.get("plex_tuning", True) or not _plex_is_local() or not ph.libraries_on_mount():
            return None
        hours = {"6h": 6, "12h": 12, "24h": 24}.get(str(s.get("plex_scan_interval", "12h")), 12)
        return ph.apply_tuning(ph.tuning_targets(hours * 3600))

    def _on_perf(self, res: dict, st: dict, now: float) -> None:
        from . import plexhealth as ph
        sample, acts = res["sample"], res["acts"]
        p = self._perf
        p["sample"], p["acts"] = sample, acts
        self._pressure = res.get("pressure") or {}
        if res.get("fs") is not None:
            self._storage_check(res["fs"], now)
        t = res.get("tuned")
        if t and (t.get("changed") or t.get("kept") or not t.get("ok")):
            self.event(f"Plex tuning for a network library: {t.get('msg')}"
                       + ("" if t.get("ok") else f" - retrying in {int(TUNE_RETRY_S / 60)} min"))
        if t and not t.get("ok"):
            self._tune_next = min(self._tune_next, now + TUNE_RETRY_S)
        state = ph.classify(sample)
        if state == "unknown":
            return
        p["busy_with"] = ph.summarize(acts) if acts is not None else "unknown"
        # hysteresis: announce a new state only after 2 samples agree
        if state == p["cand"]:
            p["cand_n"] += 1
        else:
            p["cand"], p["cand_n"] = state, 1
        if p["cand_n"] >= 2 and state != p["state"]:
            old, p["state"], p["since"] = p["state"], state, now
            ms = sample.get("db_ms")
            if state == "fast" and old in ("busy", "stalled"):
                self.event(f"Plex responsive again (database {ms} ms)")
            elif state == "busy":
                self.event(f"Plex is slow (database {ms} ms) - busy with: {p['busy_with']}. "
                           "Not restarting: that would only throw the work away")
                p["busy_note"] = now
            elif state == "stalled":
                self.event(f"Plex database not answering in {ph.STALLED_MS // 1000} s - "
                           f"busy with: {p['busy_with']}")
        elif state == "busy" and p["state"] == "busy" and now - p["busy_note"] >= BUSY_NOTE_S:
            p["busy_note"] = now
            self.event(f"Plex still busy ({int((now - p['since']) / 60)} min): {p['busy_with']}")
        self._stall_check(state, acts, now)
        if res.get("plays"):
            self._play_seen = now
        if acts is not None:
            self._stuck_scans(acts, now)
            self._write_guard(res, acts, now)
            self._refresh_resume(acts, st, res.get("sessions"))
        self._pressure_check(now)

    def _stall_check(self, state: str, acts, now: float) -> None:
        """Stalled with NO background work for STALL_RESTART_S = a real hang."""
        p = self._perf
        idle = acts is not None and len(acts) == 0
        if state != "stalled" or not idle:
            p["stall_idle_since"] = None
            return
        p["stall_idle_since"] = p["stall_idle_since"] or now
        if now - p["stall_idle_since"] < STALL_RESTART_S:
            return
        w = self._wd
        if (self._busy or w["attempts"] >= PLEX_WD_MAX_ATTEMPTS
                or now - w["last"] < PLEX_WD_COOLDOWN_S):
            return
        from .plexm import PlexManager
        from .rclone import RcloneManager
        if not RcloneManager.mount_healthy():
            return
        w["attempts"] += 1
        w["last"] = now
        p["stall_idle_since"] = None
        self.event(f"Plex hung: database silent for {int(STALL_RESTART_S / 60)} min with nothing "
                   f"running - restarting (attempt {w['attempts']}/{PLEX_WD_MAX_ATTEMPTS})")
        self.run_action("plex_hang", PlexManager.restart)

    def _stuck_scans(self, acts: list, now: float) -> None:
        from .plexhealth import SCAN_TYPES
        live = set()
        for a in acts:
            if a["type"] not in SCAN_TYPES:
                continue
            live.add(a["uuid"])
            rec = self._scans.get(a["uuid"])
            if rec is None or rec[0] != a["progress"]:
                self._scans[a["uuid"]] = [a["progress"], now, False]
            elif not rec[2] and now - rec[1] >= STUCK_SCAN_S:
                rec[2] = True
                self.event(f"{a['title']} has been at {a['progress']}% for "
                           f"{int((now - rec[1]) / 3600)} h (at: {a['subtitle'][:60]}). A huge "
                           "network folder can do this; if it never moves, check the mount "
                           "(lanflix health) or the scan interval (lanflix plex tune)")
        for u in list(self._scans):
            if u not in live:
                del self._scans[u]

    def _write_guard(self, res: dict, acts: list, now: float) -> None:
        """Playback must win over background library work (see module doc)."""
        from . import plexhealth as ph
        blocked = int(res.get("blocked") or 0)
        watching = res.get("sessions") or 0
        m = ph.refresh_marker()
        refreshing = bool(m) and not m.get("paused") and ph.metadata_active(acts)
        if blocked:
            why = (f"Plex could not save ({blocked}x 'busy database' in its log) - starting "
                   "playback and saving watch progress fail meanwhile")
        elif watching and refreshing and not _refresh_while_watching():
            why = f"{watching} watching while the metadata/artwork refresh runs"
        else:
            return
        if not ph.background_work(acts):
            if blocked and (self._write_note is None or now - self._write_note >= WRITE_NOTE_S):
                self._write_note = now
                self.event(f"{why}, with no scan or refresh running to pause")
            return
        if blocked and res.get("sessions") == 0 and now - self._play_seen > PLAY_RECENT_S:
            # Nobody watches and nobody pressed play: the work only got in its own way. Up to
            # 2026-12-24 it was cancelled here too, so no scan of the big libraries ever finished.
            if self._write_note is None or now - self._write_note >= WRITE_NOTE_S:
                self._write_note = now
                self.event(f"Plex's database is busy ({blocked}x) with {ph.summarize(acts)} - nobody is "
                           "watching, so it carries on")
            return
        if now < self._guard_next:
            return
        self._guard_next = now + WRITE_GUARD_COOLDOWN_S
        busy = ph.summarize(acts)
        self._guard_cancel = now
        r = ph.cancel_refresh()
        if m:
            m["cancel_tried"] = time.time()   # a timed-out cancel often still lands
            ph.save_refresh_marker(m)
        if not r.get("ok"):
            # Plex was too busy to answer the cancel (05:05 on 2026-12-11: the
            # download then ran on through the film). Don't record a pause that
            # didn't happen - try again in a minute.
            self._guard_next = now + CANCEL_RETRY_S
            self._cancel_fails += 1
            if self._cancel_fails == 1:          # once per run of failures, not every minute
                self.event(f"{why}. Tried to pause the background work ({busy}) but Plex didn't "
                           f"answer ({r['msg']}) - retrying every minute")
            return
        if self._cancel_fails:
            self.event(f"Background work paused after {self._cancel_fails + 1} tries")
        self._cancel_fails = 0
        if m:
            hold = PAUSE_HOLD_S if watching else BUSY_IDLE_HOLD_S
            m.update(paused=True, quiet_since=None, pauses=int(m.get("pauses", 0)) + 1,
                     hold_until=time.time() + hold)           # even at night: someone is watching
            ph.save_refresh_marker(m)
        hours = str(load().get("plex_heavy_hours", "1-7"))
        later = ("it continues when nobody is watching" if hours == "any"
                 else f"it continues between {hours.replace('-', ':00 and ')}:00 when nobody is watching")
        self.event(f"{why}. Paused the background work ({busy}): {r['msg']}"
                   + (f"; {later}" if m else "; a scheduled scan simply runs again later"))

    def _refresh_resume(self, acts: list, st: dict, watching: int | None = None) -> None:
        from . import plexhealth as ph
        m = ph.refresh_marker()
        if not m:
            self._plex_back = False
            return
        wall = time.time()
        if wall - float(m.get("requested", wall)) > REFRESH_MAX_AGE_S:
            ph.save_refresh_marker(None)
            self.event("Metadata refresh: gave up after 7 days")
            return
        hours = str(load().get("plex_heavy_hours", "1-7"))
        heavy = ph.in_heavy_hours(hours, time.localtime(wall).tm_hour)
        was, self._was_heavy = self._was_heavy, heavy
        if was and not heavy and hours != "any" and not m.get("paused"):
            r = ph.cancel_refresh()
            m.update(paused=True, quiet_since=None)
            ph.save_refresh_marker(m)
            self.event(f"Quiet hours over - paused the metadata/artwork refresh until tonight, so "
                       f"daytime playback isn't slowed ({r['msg']})")
            return
        if m.get("paused"):
            self._drain_queue(acts, watching, heavy)
            # wait for the quiet hours and an empty house; a restart changes nothing
            self._plex_back = False
            free = watching == 0 or (_refresh_while_watching() and watching is not None)
            if (free and st["mount"]["healthy"] and heavy
                    and wall >= float(m.get("hold_until", 0))):
                cur = ph.batch(m)
                r = ph.issue_refresh(cur, force=True)
                m.update(paused=False, issued=wall, quiet_since=None, hold_until=0)
                self.event(f"{'Nobody watching' if not watching else 'Pause over'} - continued the paused metadata/artwork refresh with "
                           f"{ph.batch_names(m, cur)} ({_left(m)}; {r['msg']})")
            ph.save_refresh_marker(m)
            return
        restarted = self._plex_back or _plex_started_after(float(m.get("issued", 0)))
        if restarted and st["mount"]["healthy"]:
            cur = ph.batch(m)
            r = ph.issue_refresh(cur, force=True)
            m.update(issued=wall, quiet_since=None, resumes=int(m.get("resumes", 0)) + 1)
            self._plex_back = False
            self.event(f"Plex restarted - resumed the metadata/artwork refresh with "
                       f"{ph.batch_names(m, cur)} ({_left(m)}; {r['msg']})")
        elif ph.metadata_active(acts):
            m["quiet_since"] = None
        else:
            m["quiet_since"] = m.get("quiet_since") or wall
            if wall - float(m["quiet_since"]) >= REFRESH_DONE_QUIET_S:
                cur = ph.batch(m)
                if float(m.get("cancel_tried", 0)) >= float(m.get("issued", 0)):
                    # a pause Plex answered too slowly to confirm did go through (00:19 and
                    # 15:27 on 2026-12-15): quiet means paused, not finished
                    m.update(paused=True, quiet_since=None, hold_until=0)
                    self.event(f"Metadata/artwork refresh of {ph.batch_names(m, cur)} was stopped by a "
                               "pause Plex confirmed late - it continues when nobody is watching")
                else:
                    secs = [str(k) for k in m.get("sections", []) if str(k) not in cur]
                    m["done"] = list(m.get("done", [])) + cur
                    m["sections"] = secs
                    if not secs:
                        ph.save_refresh_marker(None)
                        self.event(f"Metadata/artwork refresh finished ({ph.batch_names(m, cur)} were the "
                                   f"last of {len(m['done'])} libraries)")
                        return
                    nxt = ph.batch(m)
                    r = ph.issue_refresh(nxt, force=True)
                    m.update(issued=wall, quiet_since=None)
                    self.event(f"Metadata/artwork refresh: {ph.batch_names(m, cur)} done - now "
                               f"{ph.batch_names(m, nxt)} ({_left(m)}; {r['msg']})")
        ph.save_refresh_marker(m)

    def _drain_queue(self, acts: list, watching: int | None, heavy: bool) -> None:
        """Cancelling a refresh only stops NEW work: items Plex already queued keep
        downloading for hours (seen 2026-12-08: 07:00 pause, still updating at
        11:53; the phone read a movie at 0.2 MB/s, 1.0 MB/s once Plex restarted
        and dropped the queue). So when a paused refresh keeps running, restart
        Plex - only while nobody is watching, at most once an hour."""
        from . import plexhealth as ph
        d, now = self._drain, time.monotonic()
        if heavy or not ph.metadata_active(acts):
            d["since"] = None
            return
        d["since"] = d["since"] or now
        if (watching != 0 or now - d["since"] < DRAIN_GRACE_S or now - d["last"] < DRAIN_EVERY_S
                or self._busy or ph.user_stopped() or not self.manage_plex):
            return
        from .plexm import PlexManager
        from .rclone import RcloneManager
        if not RcloneManager.mount_healthy():
            return
        d.update(last=now, since=None)
        self.event(f"Plex kept downloading metadata after the refresh was paused ({ph.summarize(acts)}) "
                   "- restarted Plex while nobody is watching to clear its queue; the refresh "
                   "continues tonight")
        self.run_action("plex_drain", PlexManager.restart)

    def _storage_check(self, fs: dict, now: float) -> None:
        """New filesystem errors in the kernel log = a failing disk/SD card.
        Said once, then at most hourly while the count keeps growing."""
        f = self._fs
        f["last"] = fs
        n = int(fs.get("count") or 0)
        grew = n > f["seen"]
        f["seen"] = n
        if not n or not grew:
            return
        if f["note"] is not None and now - f["note"] < FS_NOTE_S:
            return
        f["note"] = now
        where = fs.get("mount")
        self.event(f"Storage: {n:,} filesystem errors on {fs.get('dev')}"
                   + (f" (holds {where})" if where else "")
                   + " in the kernel log - that disk / SD card is damaged; files on it can "
                   f"fail to open or save. Latest: {str(fs.get('sample', ''))[:90]}")

    def _pressure_check(self, now: float) -> None:
        from .plexhealth import pressure_problem
        msg = pressure_problem(self._pressure)
        if msg and (self._pressure_note is None or now - self._pressure_note >= PRESSURE_NOTE_S):
            self._pressure_note = now
            self.event(f"System: {msg}")

    def _trash_guard(self, st: dict) -> None:
        if self._trash_done or not st["plex"]["reachable"]:
            return
        if not bool(load().get("plex_trash_guard", True)):
            self._trash_done = True
            return
        from .plexm import PlexManager
        risk = PlexManager.trash_risk()
        if not risk.get("known"):
            return                         # retry next tick
        self._trash_done = True
        if risk.get("auto_empty_trash"):
            r = PlexManager.protect_trash()
            self.event(f"Trash guard: {r.get('msg')}")

    # ── actions (one at a time, off the caller's thread) ──
    def run_action(self, name: str, fn, done=None) -> bool:
        with self._lock:
            if self._busy:
                return False
            self._busy = True

        token = object()
        self._action = {"name": name, "since": time.monotonic(), "token": token}

        def run():
            try:
                r = fn()
                r = r if isinstance(r, dict) else {"ok": True, "msg": str(r or "done")}
            except Exception as e:      # an action must never kill the loop
                r = {"ok": False, "msg": str(e)}
            with self._lock:
                if self._action.get("token") is not token:
                    return              # released as stuck long ago; don't touch state
                self._busy = False
                self._action = {}
            self.event(f"{name}: {'ok' if r.get('ok') else 'FAILED'} - {r.get('msg', '')}")
            if done:
                done(r)
        threading.Thread(target=run, name=f"action-{name}", daemon=True).start()
        return True

    def _release_stuck_action(self) -> None:
        """An action that never returns (a child process frozen before exec,
        2026-12-09) must not switch healing off for good: after
        ACTION_STUCK_S say so and carry on; its thread is abandoned."""
        with self._lock:
            a = self._action
            if not (self._busy and a and time.monotonic() - a["since"] > ACTION_STUCK_S):
                return
            self._busy, self._action = False, {}
        self.event(f"{a['name']}: no result after {int(ACTION_STUCK_S / 60)} min - stuck; "
                   "carrying on with health checks and healing")

    @property
    def busy(self) -> bool:
        return self._busy


def _refresh_while_watching() -> bool:
    return str(load().get("refresh_while_watching", "on")) != "off"


def _left(m: dict) -> str:
    n = len(m.get("sections", []))
    return f"{n} librar{'y' if n == 1 else 'ies'} left"


def _plex_started_after(t: float) -> bool:
    """Linux: did the running Plex process start after wall-clock *t*?"""
    if os.name == "nt" or not t:
        return False
    try:
        from .plexm import _pms_pids
        from .posix import process_start_time
        starts = [process_start_time(pid) for pid in _pms_pids()]
        return any(s and s > t + 5 for s in starts)
    except Exception:
        return False


def recent_events(n: int = 50) -> list[str]:
    from .util import tail_lines
    return tail_lines(EVENTS_LOG, max_bytes=32_768, max_lines=n) if os.path.exists(EVENTS_LOG) else []
