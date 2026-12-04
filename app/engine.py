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

HEAL_COOLDOWN_S = 120.0
HEAL_MAX_ATTEMPTS = 3
HEAL_STABLE_RESET_S = 600.0
PLEX_WD_INTERVAL_S = 30.0
PLEX_WD_COOLDOWN_S = 300.0
PLEX_WD_MAX_ATTEMPTS = 3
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
    def __init__(self, heal: bool = True, on_event=None):
        self.health = HealthModel()
        self.heal = heal
        self.on_event = on_event
        self.history = {k: collections.deque(maxlen=120) for k in ("cpu", "ram", "mount")}
        self._cpu_prev = cpu_ticks()
        self._lock = threading.Lock()
        self._busy = False
        # auto-heal
        self._heal_attempts = 0
        self._heal_last = 0.0
        self._heal_stable_since: float | None = None
        self._heal_exhausted = False
        # plex watchdog
        self._wd = {"misses": 0, "down_since": 0.0, "attempts": 0, "last": 0.0, "next": 0.0}
        self._trash_done = False
        self._prev = {}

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
                     "libraries": PlexManager.libraries() if reachable else []},
            "heal": {"enabled": self.heal and bool(load().get("auto_heal", True)),
                     "attempts": self._heal_attempts, "max": HEAL_MAX_ATTEMPTS,
                     "busy": self._busy},
            "system": {"cpu_pct": round(cpu), "memory": mem,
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
        self._edges(st)
        if self.heal:
            self._auto_heal(st)
            self._plex_watchdog(st)
            self._trash_guard(st)

    def _edges(self, st: dict) -> None:
        cur = {"mount": st["health"].get("state"), "plex": st["plex"]["reachable"]}
        if self._prev:
            if cur["mount"] != self._prev["mount"]:
                self.event(f"Mount health: {self._prev['mount']} -> {cur['mount']}")
            if cur["plex"] != self._prev["plex"]:
                self.event("Plex online" if cur["plex"] else "Plex unavailable")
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
        if state != "disconnected" or RcloneManager._stop_intent.is_set():
            return                         # slow/degraded/unknown: show, never restart
        if self._heal_attempts >= HEAL_MAX_ATTEMPTS:
            if not self._heal_exhausted:
                self._heal_exhausted = True
                self.event("Auto-heal: failed 3 times - manual action needed")
            return
        if now - self._heal_last < HEAL_COOLDOWN_S:
            return
        self._heal_attempts += 1
        self._heal_last = now
        self.event(f"Auto-heal: remounting (attempt {self._heal_attempts}/{HEAL_MAX_ATTEMPTS})")
        self.health.reconnecting = True       # verdict shows RECONNECTING meanwhile
        self.health.invalidate()

        def done(_r):
            self.health.reconnecting = False
            self.health.invalidate()
        self.run_action("remount_auto", lambda: RcloneManager.start(timeout=120), done)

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
            return
        if st["plex"]["reachable"]:
            w.update(misses=0, down_since=0.0)
            if w["attempts"] and now - w["last"] > 900:
                w["attempts"] = 0
            return
        w["down_since"] = w["down_since"] or now
        w["misses"] += 1
        if (w["misses"] < 3 or self._busy or w["attempts"] >= PLEX_WD_MAX_ATTEMPTS
                or now - w["last"] < PLEX_WD_COOLDOWN_S or not RcloneManager.mount_healthy()):
            return
        w["attempts"] += 1
        w["last"] = now
        self.event(f"Plex watchdog: API silent {int(now - w['down_since'])}s - restarting "
                   f"(attempt {w['attempts']}/{PLEX_WD_MAX_ATTEMPTS})")
        self.run_action("plex_watchdog", PlexManager.restart)
        w.update(misses=0, down_since=0.0)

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

        def run():
            try:
                r = fn()
                r = r if isinstance(r, dict) else {"ok": True, "msg": str(r or "done")}
            except Exception as e:      # an action must never kill the loop
                r = {"ok": False, "msg": str(e)}
            self._busy = False
            self.event(f"{name}: {'ok' if r.get('ok') else 'FAILED'} - {r.get('msg', '')}")
            if done:
                done(r)
        threading.Thread(target=run, name=f"action-{name}", daemon=True).start()
        return True

    @property
    def busy(self) -> bool:
        return self._busy


def recent_events(n: int = 50) -> list[str]:
    from .util import tail_lines
    return tail_lines(EVENTS_LOG, max_bytes=32_768, max_lines=n) if os.path.exists(EVENTS_LOG) else []
