"""Linux implementations of the system helpers in app/util.py.

util.py keeps its Windows code untouched and delegates here when
os.name != "nt", so the managers (rclone.py, plexm.py, health.py) work the
same on both platforms. Pure /proc + os calls: no subprocess on the poll path.
"""
from __future__ import annotations

import os
import signal
import time

_CLK_TCK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100


def _comm_name(image_name: str) -> str:
    # Linux truncates /proc/<pid>/comm to 15 chars; Windows names carry ".exe".
    n = image_name.lower()
    return (n[:-4] if n.endswith(".exe") else n)[:15]


def _pids():
    for d in os.listdir("/proc"):
        if d.isdigit():
            yield int(d)


def _read(path: str, binary: bool = False):
    with open(path, "rb" if binary else "r", **({} if binary else {"errors": "replace"})) as f:
        return f.read()


def is_mounted(path) -> bool:
    """True if *path* is a mount point, INCLUDING a dead FUSE mount left by a
    crashed rclone. os.path.ismount() says False for those (lstat fails with
    ENOTCONN "Transport endpoint is not connected"), so read the kernel's
    mount table instead."""
    target = os.path.normpath(os.path.abspath(str(path)))
    try:
        with open("/proc/self/mounts", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) > 1:
                    mp = parts[1].replace("\\040", " ").replace("\\011", "\t").replace("\\134", "\\")
                    if mp == target:
                        return True
    except OSError:
        pass
    return os.path.ismount(target)


def processes_named(image_name: str) -> list[dict]:
    want = _comm_name(image_name)
    out = []
    for pid in _pids():
        try:
            if (_read(f"/proc/{pid}/comm").strip().lower() == want
                    and not _zombie(pid)):
                out.append({"pid": pid, "session": "", "mem": ""})
        except OSError:
            continue
    return out


def _zombie(pid: int) -> bool:
    """An exited-but-unreaped process is not running (state Z/X)."""
    try:
        return _read(f"/proc/{pid}/stat").rsplit(")", 1)[1].split()[0] in ("Z", "X")
    except (OSError, IndexError):
        return False


def processes_cmdline(image_name: str, must_contain: tuple[str, ...] = ()) -> list[dict]:
    want = _comm_name(image_name)
    out = []
    for pid in _pids():
        try:
            if _read(f"/proc/{pid}/comm").strip().lower() != want:
                continue
            argv = [a.decode("utf-8", "replace")
                    for a in _read(f"/proc/{pid}/cmdline", True).split(b"\0") if a]
        except OSError:
            continue
        if not argv:                      # zombie: already exited
            continue
        cmd = " ".join(argv)
        if all(s.lower() in cmd.lower() for s in must_contain):
            out.append({"pid": pid, "cmd": cmd, "argv": argv})
    return out


def processes_exe(image_name: str, exe_path: str) -> list[dict]:
    want = os.path.realpath(exe_path)
    out = []
    for p in processes_named(image_name):
        try:
            if os.path.realpath(os.readlink(f"/proc/{p['pid']}/exe")) == want:
                out.append({"pid": p["pid"]})
        except OSError:
            continue
    return out


def _boot_time() -> float:
    for line in _read("/proc/stat").splitlines():
        if line.startswith("btime "):
            return float(line.split()[1])
    return time.time() - float(_read("/proc/uptime").split()[0])


def process_start_time(pid: int) -> float | None:
    try:
        stat = _read(f"/proc/{int(pid)}/stat")
    except OSError:
        return None
    fields = stat.rsplit(")", 1)[1].split()          # comm may contain spaces
    try:
        return _boot_time() + int(fields[19]) / _CLK_TCK   # field 22 = starttime
    except (IndexError, ValueError):
        return None


def terminate_pids(pids: list[int], timeout: int = 5) -> None:
    """SIGTERM, then SIGKILL whatever is still alive after *timeout* s."""
    for pid in pids:
        try:
            os.kill(int(pid), signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + timeout
    left = list(pids)
    while left and time.monotonic() < deadline:
        time.sleep(0.2)
        left = [p for p in left if _alive(p)]
    for pid in left:
        try:
            os.kill(int(pid), signal.SIGKILL)
        except OSError:
            pass


def _alive(pid: int) -> bool:
    try:
        state = _read(f"/proc/{int(pid)}/stat").rsplit(")", 1)[1].split()[0]
        return state != "Z"
    except (OSError, IndexError):
        return False


def cpu_ticks() -> tuple[int, int]:
    """(idle, total) jiffies from /proc/stat — diff two calls for CPU %."""
    try:
        parts = [int(x) for x in _read("/proc/stat").splitlines()[0].split()[1:]]
    except (OSError, ValueError, IndexError):
        return (0, 0)
    idle = parts[3] + (parts[4] if len(parts) > 4 else 0)   # idle + iowait
    return (idle, sum(parts))


def memory_stats() -> dict:
    info = {}
    try:
        for line in _read("/proc/meminfo").splitlines():
            k, _, v = line.partition(":")
            info[k] = int(v.split()[0]) * 1024
    except (OSError, ValueError, IndexError):
        return {}
    total = info.get("MemTotal", 0) / 1024 ** 3
    free = info.get("MemAvailable", info.get("MemFree", 0)) / 1024 ** 3
    used = total - free
    return {"total_gb": round(total, 1), "free_gb": round(free, 1), "used_gb": round(used, 1),
            "used_pct": round(used / total * 100) if total else 0}


def uptime_hours() -> float:
    try:
        return float(_read("/proc/uptime").split()[0]) / 3600.0
    except (OSError, ValueError):
        return 0.0


_FS_ERR_RE = None
# routine messages every mount prints - not errors (a reboot showed "5 errors")
_FS_INFO = ("mounted with", "mounted filesystem", "using encoding defined", "reduce reserved blocks",
            "recovery complete", "re-mounted", "unmounting", "quota mode", "orphan cleanup")


def fs_errors(timeout: float = 5.0) -> dict | None:
    """Filesystem / disk errors in the kernel log (Linux, needs root).

    {'count', 'dev', 'mount', 'sample'} for the device with the most error
    lines, {'count': 0} when the log is clean, None when it can't be read.
    A damaged SD card shows up here long before anything else notices
    (2026-12-11: 'F2FS-fs (dm-9): inconsistent node block' x 6,196 while Plex
    only reported odd "Invalid argument" errors and films stopped starting)."""
    import subprocess
    try:
        r = subprocess.run(["dmesg"], capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    return parse_fs_errors(r.stdout.decode("utf-8", "replace"))


def parse_fs_errors(text: str) -> dict:
    """Count kernel-log filesystem/disk error lines per device (see fs_errors)."""
    global _FS_ERR_RE
    import re
    if _FS_ERR_RE is None:
        _FS_ERR_RE = re.compile(
            r"(?:F2FS-fs|EXT4-fs error|EXT4-fs warning|XFS|BTRFS error|FAT-fs|exFAT-fs)"
            r"\s*\((?P<dev>[\w.-]+)\)|(?:Buffer )?I/O error,? (?:on )?dev(?:ice)? (?P<dev2>[\w.-]+)")
    counts: dict[str, int] = {}
    sample: dict[str, str] = {}
    for line in text.splitlines():
        m = _FS_ERR_RE.search(line)
        if not m or any(w in line.lower() for w in _FS_INFO):
            continue
        dev = (m.group("dev") or m.group("dev2") or "?").rstrip(",:")
        counts[dev] = counts.get(dev, 0) + 1
        sample[dev] = line.split("]", 1)[-1].strip()[:160]
    if not counts:
        return {"count": 0}
    dev = max(counts, key=counts.get)
    return {"count": counts[dev], "dev": dev, "mount": _mount_of_dev(dev), "sample": sample[dev]}


def _mount_of_dev(dev: str) -> str | None:
    """Where /dev/.../<dev> is mounted (first match in this process's view)."""
    try:
        with open("/proc/self/mounts", encoding="utf-8", errors="replace") as f:
            for line in f:
                p = line.split()
                if len(p) > 1 and p[0].rsplit("/", 1)[-1] == dev:
                    return p[1].replace("\\040", " ")
    except OSError:
        pass
    return None
