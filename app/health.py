"""Media-pipeline health model: classification + real diagnostics.

Every number reported here is MEASURED, never synthesized:
- listing latency   → wall-clock time of a guarded directory enumeration
- rclone uptime     → kernel32 GetProcessTimes creation timestamp
- cache usage       → byte size of .rclone-cache (budgeted scan)
- remote errors     → ERROR/NOTICE lines in the rclone log's recent window
- last success      → monotonic timestamp of the last healthy probe

When a metric cannot be measured (scan over budget, process gone, log
unreadable) it is reported as None and the UI omits it.
"""
from __future__ import annotations

import os
import re
import threading
import time

from .config import load, parse_size
from .util import (TTLCache, is_reparse_point, tail_lines, timed_dir_entries)

# States (JSON-facing strings)
OK = "ok"
DEGRADED = "degraded"
SLOW = "slow"
RECONNECTING = "reconnecting"
DISCONNECTED = "disconnected"
JAMMED = "jammed"
UNKNOWN = "unknown"

# Listing slower than this (ms) reports SLOW even when it eventually answers.
SLOW_LISTING_MS = 2000.0
# Recent-window (s) for rclone log error scanning; more than this many
# errors in the window downgrades OK → DEGRADED (remote is struggling).
REMOTE_WINDOW_S = 300.0
REMOTE_ERROR_LIMIT = 3
# Unanswered FUSE requests (Linux, /sys/fs/fuse/connections/<id>/waiting).
# Streaming keeps a few dozen in flight; the 2026-12-11 jam had 93,092. At this
# many, every file read on the mount hangs while folder listings - served from
# rclone's memory - still look fine, so the listing probe alone said "healthy".
JAM_WAITING = int(os.environ.get("LANFLIX_JAM_WAITING", "1000") or 1000)
_LOG_TS_RE = re.compile(r"^(\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2})")


def classify(running: bool, stop_intent: bool, reparse: bool,
             count: int, latency_ms: float,
             slow_ms: float = SLOW_LISTING_MS,
             reconnecting: bool = False,
             remote_errors: int = 0,
             fuse_waiting: int | None = None) -> str:
    """Pure state machine — unit-testable, no I/O.

    count < 0 means the listing probe timed out (unresponsive mount);
    count == 0 means the mount answered but is empty.
    """
    if reconnecting:
        return RECONNECTING
    if not running:
        # Same state whether the user stopped it or it crashed — explain()
        # differentiates via stopped_by_user.
        return DISCONNECTED
    if not reparse:
        return DISCONNECTED
    if fuse_waiting is not None and fuse_waiting >= JAM_WAITING:
        return JAMMED
    if count < 0:
        return SLOW
    if latency_ms > slow_ms:
        return SLOW
    if count == 0:
        return DEGRADED
    if remote_errors > REMOTE_ERROR_LIMIT:
        return DEGRADED
    return OK


def explain(state: str, *, stopped_by_user: bool = False,
            latency_ms: float | None = None) -> dict:
    """Human-readable verdict for the Overview banner / error surfaces:
    what happened, why, and which actions apply."""
    if state == OK:
        return {"title": "SYSTEM READY",
                "why": "Remote library is mounted and responding.",
                "actions": []}
    if state == RECONNECTING:
        return {"title": "RECONNECTING",
                "why": "rclone is being restarted — the mount will be verified before use.",
                "actions": []}
    if state == SLOW:
        lat = f"{latency_ms:.0f} ms" if latency_ms else "long"
        return {"title": "ATTENTION REQUIRED",
                "why": f"Media mount is answering slowly ({lat} per listing). Streaming may buffer.",
                "actions": ["open_logs"]}
    if state == JAMMED:
        return {"title": "MOUNT STUCK",
                "why": "rclone stopped answering file reads (thousands of requests waiting) - "
                       "films won't start. The watcher resets the mount automatically.",
                "actions": ["start_rclone", "open_logs"]}
    if state == DEGRADED:
        return {"title": "ATTENTION REQUIRED",
                "why": "Mount responds but the remote looks unhealthy (empty listing or repeated remote errors).",
                "actions": ["open_logs"]}
    if state == DISCONNECTED:
        why = ("Mount was stopped by you — start it again to stream."
               if stopped_by_user else
               "rclone is not serving the media mount. Plex may still run, but nothing can stream.")
        return {"title": "REMOTE SOURCE UNAVAILABLE",
                "why": why, "actions": ["start_rclone", "open_logs"]}
    return {"title": "CHECKING",
            "why": "Health probe in flight — verdict on the next poll.",
            "actions": []}


class HealthModel:
    """Owns the probe cadence and the rolling 'last healthy' bookkeeping."""

    def __init__(self):
        self._cache = TTLCache()
        self._lock = threading.Lock()
        self._last_ok_monotonic: float | None = None
        self._last_probe_monotonic: float | None = None
        self._last_full: tuple[float, dict] | None = None   # last non-skipped verdict
        self.reconnecting = False          # set by the bridge's heal engine

    # ── probe ──
    def _probe(self) -> dict:
        """One guarded measurement round (TTL-cached by mount_ttl)."""
        from .rclone import current_mount, RcloneManager   # import late: no cycle

        # The ACTIVE mount link's target. Never a hardcoded path — and never
        # RcloneManager.MOUNT, which is a MODULE constant (attribute access
        # raises AttributeError, verdict() swallows it as "skipped", and the
        # banner sits at CHECKING forever — the live bug this replaces).
        mount = current_mount()
        running = RcloneManager.is_running()
        reparse = is_reparse_point(mount) if running else False
        count, latency = -1, 0.0
        waiting = None
        if running and reparse and os.name != "nt":
            from .rclone import fuse_waiting
            waiting = fuse_waiting(mount)
        if running and reparse and not (waiting is not None and waiting >= JAM_WAITING):
            # (a jammed mount is not probed: the listing would only add one
            # more stuck request to the pile)
            # Share the manager's probe lock: a listing already wedged
            # inside mount_healthy() must not get a second concurrent probe
            # stacked behind it (each timeout leaks an abandoned thread).
            if not RcloneManager._probe_lock.acquire(blocking=False):
                with self._lock:
                    self._last_probe_monotonic = time.monotonic()
                return {"skipped": True}
            try:
                count, latency = timed_dir_entries(mount, timeout=3.0)
            finally:
                RcloneManager._probe_lock.release()
        stopped = RcloneManager._stop_intent.is_set()
        remote_errors = self._recent_remote_errors()
        state = classify(running, stopped, reparse, count, latency,
                         reconnecting=self.reconnecting,
                         remote_errors=remote_errors, fuse_waiting=waiting)
        now = time.monotonic()
        result = {
            "skipped": False,
            "state": state,
            "running": running,
            "stopped_by_user": stopped and not running,
            "reparse": reparse,
            "count": count,
            "latency_ms": round(latency, 1) if count >= 0 else None,
            "remote_errors": remote_errors,
            "fuse_waiting": waiting,
        }
        with self._lock:
            self._last_probe_monotonic = now
            self._last_full = (now, dict(result))
            if state == OK:
                self._last_ok_monotonic = now
        return result

    def verdict(self) -> dict:
        """TTL-cached verdict dict; never raises."""
        ttl = float(load().get("mount_ttl", 10))
        try:
            v = self._cache.get_or_set("verdict", ttl, self._probe)
        except Exception:
            v = {"skipped": True}
        return v if isinstance(v, dict) else {"skipped": True}

    def invalidate(self):
        self._cache.invalidate()

    # ── real metrics ──
    @staticmethod
    def rclone_uptime_s() -> float | None:
        """Seconds since our first rclone process started (None if unknown)."""
        from .rclone import RcloneManager
        from .util import process_start_time
        procs = RcloneManager.processes()
        if not procs:
            return None
        starts = [process_start_time(p["pid"]) for p in procs]
        starts = [s for s in starts if s is not None]
        if not starts:
            return None
        return round(max(0.0, time.time() - min(starts)), 1)

    @staticmethod
    def _recent_remote_errors() -> int:
        """ERROR/NOTICE lines in the last REMOTE_WINDOW_S of rclone-mount.log.

        The log's own timestamps decide recency — an old error never counts.
        """
        from .rclone import RCLONE_LOG
        lines = tail_lines(RCLONE_LOG, max_bytes=32_768, max_lines=120)
        cutoff = time.time() - REMOTE_WINDOW_S
        n = 0
        for line in lines:
            if " ERROR " not in line and " NOTICE " not in line:
                continue
            m = _LOG_TS_RE.match(line)
            if not m:
                continue
            try:
                ts = time.mktime(time.strptime(m.group(1), "%Y/%m/%d %H:%M:%S"))
            except ValueError:
                continue
            if ts >= cutoff:
                n += 1
        return n

    def cache_usage(self) -> dict | None:
        """Byte size of the rclone VFS cache vs the configured cap.

        Read-only scan with a hard time budget, TTL-cached at 60 s — if the
        cache is too large to measure quickly we report None rather than a
        stale guess.
        """
        return self._cache.get_or_set("cache", 60.0, HealthModel._cache_scan)

    @staticmethod
    def _cache_scan() -> dict | None:
        from .rclone import CACHE_DIR

        box: dict = {}

        def _scan():
            total = 0
            deadline = time.monotonic() + 2.5
            for root, _dirs, files in os.walk(str(CACHE_DIR), onerror=lambda e: None):
                if time.monotonic() > deadline:
                    box["timeout"] = True
                    return
                for f in files:
                    try:
                        st = os.stat(os.path.join(root, f))
                        # Full-mode cache files are SPARSE (apparent size = the
                        # whole movie, disk use = what was played): count the
                        # blocks really stored where the OS reports them.
                        blocks = getattr(st, "st_blocks", None)
                        total += blocks * 512 if blocks is not None else st.st_size
                    except OSError:
                        pass
            box["bytes"] = total

        t = threading.Thread(target=_scan, daemon=True)
        t.start()
        t.join(2.0)
        if "bytes" not in box:
            return None
        limit = parse_size(load().get("vfs_cache_max_size", "10G"))
        used = box["bytes"]
        return {
            "used_gb": round(used / 1024 ** 3, 2),
            "limit_gb": round(limit / 1024 ** 3, 2) if limit else None,
            "pct": round(used / limit * 100, 1) if limit else None,
        }

    # ── assembled diagnostics block for the status payload ──
    def diagnostics(self) -> dict:
        v = self.verdict()
        if v.get("skipped"):
            # Probe lock was busy (another probe in flight). Reuse the last
            # full verdict if fresh enough instead of flapping to UNKNOWN.
            with self._lock:
                last = self._last_full
            if last and time.monotonic() - last[0] <= 60.0:
                v = dict(last[1])
                v["stale"] = True
        if v.get("skipped"):
            state = RECONNECTING if self.reconnecting else UNKNOWN
        else:
            state = v.get("state", UNKNOWN)
        with self._lock:
            last_ok = self._last_ok_monotonic
            last_probe = self._last_probe_monotonic
        cache = self.cache_usage()
        d = {
            "state": state,
            "latency_ms": v.get("latency_ms"),
            "listing_count": v.get("count") if v.get("count", -1) >= 0 else None,
            "remote_errors": v.get("remote_errors", 0),
            "fuse_waiting": v.get("fuse_waiting"),
            "rclone_uptime_s": self.rclone_uptime_s(),
            "last_check_ago_s": (round(time.monotonic() - last_probe, 1)
                                 if last_probe is not None else None),
            "last_ok_ago_s": (round(time.monotonic() - last_ok, 1)
                              if last_ok is not None else None),
            "cache": cache,
        }
        d.update(explain(state, stopped_by_user=bool(v.get("stopped_by_user")),
                         latency_ms=v.get("latency_ms")))
        return d
