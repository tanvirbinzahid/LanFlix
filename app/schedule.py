"""Scheduled restarts: "every day at 06:00", "Sun and Wed at 04:30".

Settings (config.py):
    restart_schedule  "off" | "daily HH:MM[,HH:MM…]" | "weekly mon,thu HH:MM[,…]"
    restart_what      "all" (mount, then Plex) | "plex" | "mount"
    restart_wait      minutes to wait while someone is watching: "30".."240";
                      after that the restart is skipped for that slot.
                      "0" = restart at the set time even if someone watches.

The watcher (`lanflix watch`, or a healing dashboard) runs it. A restart of
the mount first releases requests stuck on it (the FUSE abort the jam heal
uses), which is what a long-running phone mount needs once in a while
(2026-12-13: readers hung for 35 min on a mount that answered listings in
11 ms). Parts stopped on purpose are left alone. The handled slot is kept in
a file, so a watcher restart at 06:00 can't run it twice.
"""
from __future__ import annotations

import datetime as _dt
import re

from .config import DATA_DIR

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
WHAT = {"all": "mount + Plex", "plex": "Plex", "mount": "mount"}
WAITS = ("0", "30", "60", "120", "240")
LAST_FILE = DATA_DIR / "restart-schedule.last"
NO_WAIT_WINDOW_MIN = 15        # restart_wait 0: a watcher that was down at the time still catches up
_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def parse(spec: str) -> dict | None:
    """{'kind': 'off'} | {'kind': 'daily'|'weekly', 'days': [0..6], 'times': [(h, m)]};
    None when the text is not a schedule."""
    s = " ".join(str(spec or "").lower().replace(", ", ",").split())
    if s in ("", "off", "none", "never"):
        return {"kind": "off"}
    parts = s.split(" ")
    kind = parts[0]
    if kind == "daily" and len(parts) == 2:
        days, times = list(range(7)), parts[1]
    elif kind == "weekly" and len(parts) == 3:
        try:
            days = sorted({DAYS.index(d[:3]) for d in parts[1].split(",") if d})
        except ValueError:
            return None
        times = parts[2]
        if not days:
            return None
    else:
        return None
    out = []
    for t in times.split(","):
        m = _TIME.match(t)
        if not m:
            return None
        out.append((int(m.group(1)), int(m.group(2))))
    return {"kind": kind, "days": days, "times": sorted(set(out))}


def normalize(spec: str) -> str | None:
    """Canonical text ('daily 06:00', 'weekly sun,wed 04:30') or None if invalid."""
    p = parse(spec)
    if p is None:
        return None
    if p["kind"] == "off":
        return "off"
    t = ",".join(f"{h:02d}:{m:02d}" for h, m in p["times"])
    if p["kind"] == "daily":
        return f"daily {t}"
    return f"weekly {','.join(DAYS[d] for d in p['days'])} {t}"


def _slots(p: dict, day: _dt.date) -> list[_dt.datetime]:
    if p.get("kind") in (None, "off") or day.weekday() not in p["days"]:
        return []
    return [_dt.datetime.combine(day, _dt.time(h, m)) for h, m in p["times"]]


def last_slot(p: dict, now: _dt.datetime) -> _dt.datetime | None:
    """The most recent scheduled time at or before *now* (within a week)."""
    for back in range(8):
        day = (now - _dt.timedelta(days=back)).date()
        past = [s for s in _slots(p, day) if s <= now]
        if past:
            return max(past)
    return None


def next_slot(p: dict, now: _dt.datetime) -> _dt.datetime | None:
    for ahead in range(8):
        day = (now + _dt.timedelta(days=ahead)).date()
        fut = [s for s in _slots(p, day) if s > now]
        if fut:
            return min(fut)
    return None


def describe(spec: str, what: str = "all", wait: str = "120", now: _dt.datetime | None = None) -> str:
    """One line for humans: 'daily 06:00 · mount + Plex · next Mon 06:00 · waits up to 2 h for viewers'."""
    p = parse(spec)
    if not p or p["kind"] == "off":
        return "off"
    nxt = next_slot(p, now or _dt.datetime.now())
    w = int(wait) if str(wait).isdigit() else 120
    wt = ("restarts even if someone watches" if w == 0 else
          f"waits up to {w // 60} h for viewers" if w % 60 == 0 else f"waits up to {w} min for viewers")
    return (f"{normalize(spec)} · {WHAT.get(what, what)}"
            + (f" · next {nxt:%a %d %b %H:%M}" if nxt else "") + f" · {wt}")


def read_last() -> str:
    try:
        return LAST_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def write_last(slot: _dt.datetime) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        LAST_FILE.write_text(f"{slot:%Y-%m-%d %H:%M}\n", encoding="utf-8")
    except OSError:
        pass


def decide(p: dict, now: _dt.datetime, last: str, wait_min: int, viewers) -> tuple[str, _dt.datetime | None]:
    """What to do this check: ('idle'|'run'|'wait'|'skip'|'late', slot).

    run   - a slot is due and nobody watches (or wait_min is 0)
    wait  - due, someone watches, still inside the wait window
    skip  - due, someone watched the whole window: give this slot up
    late  - the slot passed while nothing was checking (watcher down, first
            install at 14:00 with a 06:00 schedule): mark it, do nothing
    viewers: int, or a callable returning one (asked only when a slot is due)."""
    slot = last_slot(p, now)
    if slot is None or f"{slot:%Y-%m-%d %H:%M}" <= last:
        return "idle", slot
    age_min = (now - slot).total_seconds() / 60
    window = wait_min if wait_min > 0 else NO_WAIT_WINDOW_MIN
    if age_min > window:
        return "late", slot
    if wait_min == 0:
        return "run", slot
    n = viewers() if callable(viewers) else viewers
    if not n:
        return "run", slot
    return "wait", slot


def restart(what: str) -> dict:
    """The restart itself (runs as an engine action, off the loop thread)."""
    import os

    from .config import load
    from .plexhealth import user_stopped as plex_user_stopped
    from .plexm import PlexManager
    from .rclone import RcloneManager, current_mount, fuse_abort
    msgs, ok = [], True
    if what in ("all", "mount"):
        if RcloneManager.stopped_by_user():
            msgs.append("mount stopped on purpose - left alone")
        else:
            freed = os.name != "nt" and fuse_abort(current_mount())
            r = RcloneManager.restart(timeout=120)
            ok = ok and bool(r.get("ok"))
            msgs.append(("stuck requests released, " if freed else "") + f"mount: {r.get('msg', '')}")
    if what in ("all", "plex"):
        if not load().get("plex_local", True):
            msgs.append("Plex runs on another machine - not restarted")
        elif plex_user_stopped():
            msgs.append("Plex stopped on purpose - left alone")
        else:
            r = PlexManager.restart()
            ok = ok and bool(r.get("ok"))
            msgs.append(f"Plex: {r.get('msg', '')}")
    return {"ok": ok, "msg": "; ".join(msgs)}
