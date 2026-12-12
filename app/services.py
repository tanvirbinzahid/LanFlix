"""What LANflix runs, and starting/stopping/restarting each part.

Backs the dashboard's Services screen and its auto-heal hand-over: the
dashboard heals by itself only while no watcher is running, so two healers
never fight over the same mount.

    watcher   `lanflix watch` - heals the mount, watches Plex (kept alive by
              lanflix-svc / systemd, which also restart it when it HANGS:
              no heartbeat for LANFLIX_HANG_S seconds, default 300)
    rclone    the media mount
    plex      Plex Media Server
    prefetch  read-ahead for films being played (a thread of the watcher)
    phone     Android helpers outside Ubuntu (guard, Wi-Fi watch, SSH):
              shown when seen, status only
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from .config import DATA_DIR

HEARTBEAT = DATA_DIR / "watch.heartbeat"
WATCH_LOG = DATA_DIR / "watch.log"
UNIT = "lanflix.service"


def hang_s() -> float:
    try:
        return float(os.environ.get("LANFLIX_HANG_S", "300") or 300)
    except ValueError:
        return 300.0


# ── processes ─────────────────────────────────────────────────────────────
def _cmdlines() -> list[tuple[int, str]]:
    out = []
    if not os.path.isdir("/proc"):
        return out
    me = os.getpid()
    for d in os.listdir("/proc"):
        if not d.isdigit() or int(d) == me:
            continue
        try:
            with open(f"/proc/{d}/cmdline", "rb") as f:
                raw = f.read()
        except OSError:
            continue
        if raw:
            out.append((int(d), raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()))
    return out


def find(pattern: str, procs: list[tuple[int, str]] | None = None) -> list[int]:
    rx = re.compile(pattern)
    return [p for p, cmd in (procs if procs is not None else _cmdlines()) if rx.search(cmd)]


SUPERVISOR_RX = r"lanflix-svc(\.sh)? _loop"


def _is_watcher(cmd: str) -> bool:
    """`lanflix watch …` or `python3 /path/lanflix watch …` - the program
    itself, never a command that merely mentions it (grep, an editor)."""
    a = cmd.split()
    if len(a) >= 2 and re.search(r"python[\d.]*$", a[0]):
        a = a[1:]
    return len(a) >= 2 and re.search(r"(^|/)lanflix(\.py)?$", a[0]) is not None and a[1] == "watch"


def watcher_pids(procs=None) -> list[int]:
    return [p for p, cmd in (procs if procs is not None else _cmdlines()) if _is_watcher(cmd)]


def supervisor_pids(procs=None) -> list[int]:
    return find(SUPERVISOR_RX, procs)


def watcher_running() -> bool:
    return bool(watcher_pids())


def uptime(pid: int | None) -> float | None:
    if not pid:
        return None
    try:
        from .posix import process_start_time
        t = process_start_time(pid)
    except Exception:
        return None
    return max(0.0, time.time() - t) if t else None


def heartbeat_age() -> float | None:
    try:
        return max(0.0, time.time() - HEARTBEAT.stat().st_mtime)
    except OSError:
        return None


def beat() -> None:
    """The watcher calls this every loop; lanflix-svc restarts it when the
    file stops changing (a hung watcher - alive, but doing nothing). Under
    systemd it also pings the unit's watchdog (WatchdogSec)."""
    try:
        HEARTBEAT.parent.mkdir(parents=True, exist_ok=True)
        HEARTBEAT.write_text(f"{time.time():.0f}\n")
    except OSError:
        pass
    sd_notify("WATCHDOG=1")


def sd_notify(msg: str) -> bool:
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr or os.name == "nt":
        return False
    import socket
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect(addr)
            s.sendall(msg.encode())
        return True
    except OSError:
        return False


def watcher_restarts() -> int:
    try:
        with open(WATCH_LOG, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 400_000))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return 0
    return text.count("watcher exited") + text.count("watcher hung")


def systemd_unit_active() -> bool:
    if not os.path.isdir("/run/systemd/system") or not shutil.which("systemctl"):
        return False
    try:
        r = subprocess.run(["systemctl", "--user", "is-active", UNIT], capture_output=True,
                           text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.stdout.strip() == "active"


def fmt_age(s: float | None) -> str:
    if s is None:
        return "?"
    s = int(s)
    if s < 90:
        return f"{s} s"
    if s < 5400:
        return f"{s // 60} min"
    if s < 172800:
        return f"{s // 3600} h {s % 3600 // 60:02d} m"
    return f"{s // 86400} days"


# ── the list the Services screen shows ────────────────────────────────────
def list_services(st: dict | None = None) -> list[dict]:
    """[{key, name, state: ok|warn|bad|off, pid, up, detail, actions}]"""
    st = st or {}
    procs = _cmdlines()
    rows: list[dict] = []

    # watcher
    wp = watcher_pids(procs)
    sup = supervisor_pids(procs)
    unit = systemd_unit_active()
    hb = heartbeat_age()
    if wp:
        stale = hb is not None and hb > hang_s() and (uptime(wp[0]) or 0) > hang_s()
        by = ("systemd" if unit else "lanflix-svc" if sup else "nothing (not restarted if it dies)")
        n = watcher_restarts()
        detail = (f"heals the mount, watches Plex · heartbeat {fmt_age(hb)} ago · kept alive by {by}"
                  + (f" · restarted {n}x so far" if n else ""))
        rows.append({"key": "watcher", "name": "LANflix watcher", "pid": wp[0], "up": uptime(wp[0]),
                     "state": "bad" if stale else ("ok" if (sup or unit) else "warn"),
                     "detail": ("HUNG: no heartbeat for " + fmt_age(hb) + " - " if stale else "") + detail,
                     "actions": ("restart",)})
    else:
        rows.append({"key": "watcher", "name": "LANflix watcher", "pid": None, "up": None, "state": "off",
                     "detail": "not running - nothing heals the mount unless this dashboard does "
                               "(it does while auto-heal is on)", "actions": ("start",)})

    # rclone
    rp = (st.get("rclone") or {}).get("pids") or []
    h = st.get("health") or {}
    state = str(h.get("state") or "")
    link = st.get("link") or {}
    where = f"{link.get('remote', '?')} → {link.get('target', '?')}"
    if rp:
        lat = h.get("latency_ms") or h.get("listing_ms")
        sty = {"ok": "ok", "slow": "warn", "degraded": "warn", "reconnecting": "warn"}.get(state, "bad")
        rows.append({"key": "rclone", "name": "rclone mount", "pid": rp[0], "up": uptime(rp[0]), "state": sty,
                     "detail": f"{where} · {state or 'unknown'}" + (f" ({lat} ms)" if lat is not None else "")
                               + (f" · {h.get('fuse_waiting'):,} requests stuck" if state == "jammed" else ""),
                     "actions": ("restart", "stop")})
    else:
        rows.append({"key": "rclone", "name": "rclone mount", "pid": None, "up": None, "state": "bad",
                     "detail": f"{where} · not mounted", "actions": ("start",)})

    # plex
    pl = st.get("plex") or {}
    pp = []
    try:
        from .plexm import PlexManager
        pp = [p["pid"] for p in PlexManager.processes()]
    except Exception:
        pass
    perf = pl.get("perf") or {}
    if pl.get("reachable"):
        busy = perf.get("busy_with") or ""
        db = perf.get("db_ms")
        rows.append({"key": "plex", "name": "Plex Media Server", "pid": pp[0] if pp else None,
                     "up": uptime(pp[0]) if pp else None,
                     "state": "warn" if perf.get("state") in ("slow", "busy") else "ok",
                     "detail": "answering" + (f" · database {db} ms" if db is not None else "")
                               + (f" · busy: {busy}" if busy else ""),
                     "actions": ("restart", "stop")})
    else:
        rows.append({"key": "plex", "name": "Plex Media Server", "pid": pp[0] if pp else None,
                     "up": uptime(pp[0]) if pp else None, "state": "bad",
                     "detail": "process running but NOT answering" if pp else "not running",
                     "actions": ("restart", "stop") if pp else ("start",)})

    # read-ahead (watcher thread)
    pf = st.get("_prefetch") or {}
    fresh = time.time() - float(pf.get("t") or 0) < 120
    n = len(pf.get("streams") or []) if fresh else 0
    rows.append({"key": "prefetch", "name": "Read-ahead", "pid": None, "up": None,
                 "state": "ok" if fresh else ("off" if not wp else "warn"),
                 "detail": (f"buffering {n} film{'s' if n != 1 else ''} ahead" if n else "idle - nothing playing")
                           if fresh else "no report (part of the watcher)",
                 "actions": ()})

    # Android helpers (same process table when Ubuntu runs in a chroot)
    for key, name, rx, what in (("guard", "Phone guard", r"lanflix-guard", "restarts LANflix / SSH after Android kills them"),
                                ("netwatch", "Wi-Fi watch", r"lanflix-netwatch _loop", "resets a stuck Wi-Fi"),
                                ("sshd", "SSH server", r"(^|/)sshd( |$)", "remote access")):
        pids = find(rx, procs)
        if pids:
            rows.append({"key": key, "name": name, "pid": pids[0], "up": uptime(pids[0]), "state": "ok",
                         "detail": what + " · runs outside Ubuntu (status only)", "actions": ()})
    return rows


# ── actions ───────────────────────────────────────────────────────────────
def _launcher() -> Path:
    return Path(__file__).resolve().parent.parent / "lanflix"


def _wait(cond, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.5)
    return cond()


def start_watcher() -> dict:
    if watcher_running():
        return {"ok": True, "msg": "the watcher is already running"}
    if os.path.isdir("/run/systemd/system") and shutil.which("systemctl"):
        r = subprocess.run(["systemctl", "--user", "start", UNIT], capture_output=True, text=True, timeout=60)
        if r.returncode == 0:
            return {"ok": True, "msg": "started (systemd)"}
    svc = shutil.which("lanflix-svc")
    if svc:
        r = subprocess.run([svc, "start"], capture_output=True, text=True, timeout=60)
        return {"ok": r.returncode == 0, "msg": (r.stdout or r.stderr).strip().splitlines()[-1:][0]
                if (r.stdout or r.stderr).strip() else f"lanflix-svc exit {r.returncode}"}
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    log = open(WATCH_LOG, "ab")
    subprocess.Popen([sys.executable, str(_launcher()), "watch", "--mount"], stdout=log, stderr=log,
                     stdin=subprocess.DEVNULL, start_new_session=True)
    ok = _wait(watcher_running, 10)
    return {"ok": ok, "msg": "started (no keep-alive: install the service to have it restarted)"
            if ok else "did not start - see " + str(WATCH_LOG)}


def restart_watcher() -> dict:
    old = watcher_pids()
    if not old:
        return start_watcher()
    if systemd_unit_active():
        r = subprocess.run(["systemctl", "--user", "restart", UNIT], capture_output=True, text=True, timeout=90)
        return {"ok": r.returncode == 0, "msg": "restarted (systemd)" if r.returncode == 0
                else (r.stderr or "").strip()[-160:]}
    supervised = bool(supervisor_pids())
    for p in old:
        try:
            os.kill(p, signal.SIGTERM)
        except OSError:
            pass
    if not _wait(lambda: not set(old) & set(watcher_pids()), 15):
        for p in old:
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
    if supervised:
        ok = _wait(lambda: bool(set(watcher_pids()) - set(old)), 40)
        return {"ok": ok, "msg": "restarted by its keep-alive" if ok
                else "stopped; the keep-alive will start it again shortly"}
    return start_watcher()


def run(key: str, action: str) -> dict:
    from .plexm import PlexManager
    from .rclone import RcloneManager
    table = {
        ("watcher", "restart"): restart_watcher,
        ("watcher", "start"): start_watcher,
        ("rclone", "restart"): lambda: RcloneManager.restart(timeout=120),
        ("rclone", "start"): lambda: RcloneManager.start(timeout=120),
        ("rclone", "stop"): lambda: (RcloneManager.stop(), {"ok": True, "msg": "mount stopped (stays down "
                                                                         "until you start it)"})[1],
        ("plex", "restart"): PlexManager.restart,
        ("plex", "start"): PlexManager.start,
        ("plex", "stop"): PlexManager.stop,
    }
    fn = table.get((key, action))
    if not fn:
        return {"ok": False, "msg": f"can't {action} {key} from here"}
    return fn()
