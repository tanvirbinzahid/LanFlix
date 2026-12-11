"""Shared helpers: PowerShell runner, seek-based log tailing, TTL cache,
event bus, process listing, and ctypes-based system stats (no subprocess
in the poll loop).
"""
from __future__ import annotations

import csv
import io
import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import shutil
import ctypes
from pathlib import Path
from typing import Callable

# 0x08000000 on Windows; 0 elsewhere (POSIX subprocess rejects non-zero
# creationflags), so every call site works unchanged on Linux.
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ── PowerShell helper (used sparingly; poll loop avoids it entirely) ──────
def run_ps(script: str, timeout: int = 15, as_json: bool = False):
    with tempfile.NamedTemporaryFile(mode="w", suffix=".ps1", delete=False,
                                     encoding="utf-8") as f:
        f.write(script)
        tmppath = f.name
    try:
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", tmppath],
            capture_output=True, text=True, timeout=timeout,
            creationflags=CREATE_NO_WINDOW)
        out = (r.stdout or "").strip()
        if as_json and out:
            try:
                return json.loads(out)
            except json.JSONDecodeError:
                return {"raw": out[:500]}
        return out
    except (subprocess.TimeoutExpired, OSError):
        return {} if as_json else ""
    finally:
        try:
            os.unlink(tmppath)
        except OSError:
            pass


# ── Seek-based log tailing ────────────────────────────────────────────────
# Reads only the last `max_bytes` of a file no matter how large it is.
# This is what makes a multi-GB rclone-mount.log harmless to display.
def tail_lines(path: Path, max_bytes: int = 49_152, max_lines: int | None = None) -> list[str]:
    try:
        size = path.stat().st_size
        if size == 0:
            return []
        with open(path, "rb") as f:
            f.seek(max(0, size - max_bytes))
            chunk = f.read(max_bytes)
        lines = chunk.decode("utf-8", errors="replace").splitlines()
        # Drop the first line unless we started at file offset 0 (it is likely
        # a partial line cut mid-way by the seek window).
        if size > max_bytes and lines:
            lines = lines[1:]
        if max_lines is not None:
            lines = lines[-max_lines:]
        return lines
    except FileNotFoundError:
        return []
    except OSError:
        return []


# ── TTL cache ─────────────────────────────────────────────────────────────
class TTLCache:
    """Thread-safe memoization cache keyed by string."""

    def __init__(self):
        self._data: dict[str, tuple[float, object]] = {}
        self._lock = threading.Lock()
        self._gen = 0                   # bumped by invalidate()

    def get_or_set(self, key: str, ttl: float, fn: Callable[[], object]):
        now = time.monotonic()
        with self._lock:
            hit = self._data.get(key)
            if hit and now - hit[0] < ttl:
                return hit[1]
            gen = self._gen
        val = fn()                      # computed outside the lock
        with self._lock:
            # Only store if nobody invalidated mid-compute — otherwise a slow,
            # stale verdict (e.g. "mount down") would overwrite a fresh one.
            if gen == self._gen:
                self._data[key] = (time.monotonic(), val)
        return val

    def invalidate(self, key: str | None = None):
        with self._lock:
            self._gen += 1
            if key is None:
                self._data.clear()
            else:
                self._data.pop(key, None)


# ── Event bus ─────────────────────────────────────────────────────────────
class EventBus:
    def __init__(self):
        self._subs: dict[str, list[Callable]] = {}
        self._lock = threading.Lock()

    def on(self, event: str, fn: Callable):
        with self._lock:
            self._subs.setdefault(event, []).append(fn)

    def off(self, event: str, fn: Callable):
        with self._lock:
            try:
                self._subs[event].remove(fn)
            except (KeyError, ValueError):
                pass

    def emit(self, event: str, **data):
        with self._lock:
            fns = list(self._subs.get(event, []))
        for fn in fns:
            try:
                fn(**data)
            except Exception:
                pass


bus = EventBus()


# ── Process helpers ───────────────────────────────────────────────────────
_PN_CACHE: dict = {}
_PN_TTL = 1.5


def processes_named(image_name: str) -> list[dict]:
    """List running processes matching an image name via tasklist.

    Display/liveness view only (kill targets use processes_cmdline/exe).
    Results are shared for _PN_TTL seconds: one poll tick used to spawn
    tasklist ~4 times for the same answer."""
    key = image_name.lower()
    hit = _PN_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < _PN_TTL:
        return [dict(p) for p in hit[1]]
    res = _processes_named_uncached(image_name)
    _PN_CACHE[key] = (time.monotonic(), res)
    return [dict(p) for p in res]


def _processes_named_uncached(image_name: str) -> list[dict]:
    try:
        r = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {image_name}", "/FO", "CSV"],
            capture_output=True, text=True, timeout=10,
            creationflags=CREATE_NO_WINDOW)
        result = []
        for row in csv.reader(io.StringIO(r.stdout)):
            if row and row[0].strip().lower() == image_name.lower():
                result.append({
                    "pid": int(row[1]),
                    "session": row[2].strip(),
                    "mem": row[4].strip() if len(row) > 4 else "",
                })
        return result
    except Exception:
        return []


def processes_cmdline(image_name: str, must_contain: tuple[str, ...] = ()) -> list[dict]:
    """PIDs of *image_name* whose command line contains every substring in
    *must_contain* (case-insensitive).

    Unlike processes_named() this cannot match unrelated instances of the
    same image (e.g. a manual `rclone copy` running alongside the mount), so
    it is the safe source of kill targets.  Slower than tasklist — use for
    lifecycle actions, not the poll loop.
    """
    script = (
        f"Get-CimInstance Win32_Process -Filter \"Name='{image_name}'\" | "
        "Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress"
    )
    out = run_ps(script, timeout=10)
    if not out:
        return []
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return []
    if isinstance(data, dict):
        data = [data]
    result: list[dict] = []
    for row in data or []:
        try:
            pid = int(row.get("ProcessId", 0))
        except (TypeError, ValueError):
            continue
        cmd = str(row.get("CommandLine") or "")
        if all(s.lower() in cmd.lower() for s in must_contain):
            result.append({"pid": pid, "cmd": cmd})
    return result


def processes_exe(image_name: str, exe_path: str) -> list[dict]:
    """PIDs of *image_name* whose ExecutablePath equals *exe_path*.

    Strongest validation available for kill targets: an image name alone can
    match an unrelated copy of the same binary started from elsewhere; the
    full executable path pins the install we manage.  Same CIM cost as
    processes_cmdline — lifecycle actions only, never the poll loop.
    """
    script = (
        f"Get-CimInstance Win32_Process -Filter \"Name='{image_name}'\" | "
        "Select-Object ProcessId, ExecutablePath | ConvertTo-Json -Compress"
    )
    out = run_ps(script, timeout=10)
    if not out:
        return []
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return []
    if isinstance(data, dict):
        data = [data]
    want = os.path.normcase(os.path.normpath(str(exe_path)))
    result: list[dict] = []
    for row in data or []:
        try:
            pid = int(row.get("ProcessId", 0))
        except (TypeError, ValueError):
            continue
        exe = str(row.get("ExecutablePath") or "")
        if exe and os.path.normcase(os.path.normpath(exe)) == want:
            result.append({"pid": pid})
    return result


def process_start_time(pid: int) -> float | None:
    """Process creation time as a unix epoch float (None if gone/no access).

    Uses kernel32 OpenProcess + GetProcessTimes — no subprocess, safe for the
    poll loop.  This is what makes 'rclone uptime' a real measurement.
    """
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.windll.kernel32
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return None
    try:
        create, exit_, kernel, user = (_FILETIME(), _FILETIME(),
                                       _FILETIME(), _FILETIME())
        if not kernel32.GetProcessTimes(h, ctypes.byref(create), ctypes.byref(exit_),
                                        ctypes.byref(kernel), ctypes.byref(user)):
            return None
        to64 = lambda ft: (ft.dwHighDateTime << 32) | ft.dwLowDateTime
        # 100ns units since 1601-01-01 → unix epoch seconds
        return to64(create) / 10_000_000.0 - 11_644_473_600.0
    finally:
        kernel32.CloseHandle(h)


def wait_gone(list_fn: Callable[[], list], timeout: float = 20.0,
              interval: float = 0.5) -> bool:
    """Poll until *list_fn()* returns empty; False if still present on timeout.

    taskkill /F returns as soon as the kill is issued — the process can take
    another moment to actually leave the process table, so callers must wait
    before restarting or the new start may short-circuit on the dying one.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not list_fn():
            return True
        time.sleep(interval)
    return not list_fn()


def stop_pids_gracefully(pids: list[int], alive: Callable[[], list],
                         grace: float = 25.0) -> bool:
    """Ask processes to exit (taskkill without /F = WM_CLOSE), wait up to
    *grace* seconds, then force-kill the tree only if still alive.
    Returns True if a force kill was needed."""
    for pid in pids:
        try:
            subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True,
                           timeout=10, creationflags=CREATE_NO_WINDOW)
        except Exception:
            pass
    wait_gone(alive, timeout=grace)
    left = [p["pid"] for p in alive()]
    for pid in left:
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, timeout=10,
                           creationflags=CREATE_NO_WINDOW)
        except Exception:
            pass
    return bool(left)


def terminate_pids(pids: list[int], timeout: int = 5):
    """taskkill /F specific PIDs. Callers must only ever pass GUI PIDs here
    unless they are deliberately managing rclone/Plex lifecycle."""
    for pid in pids:
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                           capture_output=True, timeout=timeout,
                           creationflags=CREATE_NO_WINDOW)
        except Exception:
            pass


# ── Mount probing (pure Python, replaces per-poll PowerShell) ─────────────
FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def is_reparse_point(path: Path) -> bool:
    """True when path exists and is a reparse point (junction/mount point)."""
    try:
        if os.name != "nt":                 # Linux: a FUSE mount is a mount point
            # The kernel's mount table, not os.path.ismount(): that stats the
            # mount itself, which blocks on a jammed rclone.
            from .posix import is_mounted
            return is_mounted(path)
        st = os.lstat(str(path))
        return bool(st.st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT)
    except (OSError, AttributeError):
        return False


def count_dir_entries(path: Path, timeout: float = 3.0) -> int:
    """Count entries directly inside *path*, guarded by a watchdog timeout.

    A dead network reparse point can make directory enumeration hang at the
    OS level, which no pure-Python call can interrupt — so we run it in a
    throwaway daemon thread and abandon it on timeout (rare; daemon dies
    silently with the process).
    """
    box: list[int] = []

    def _probe():
        try:
            n = 0
            with os.scandir(str(path)) as it:
                for entry in it:
                    n += 1
            box.append(n)
        except OSError:
            box.append(0)

    t = threading.Thread(target=_probe, daemon=True)
    t.start()
    t.join(timeout)
    return box[0] if box else -1        # -1 ⇒ timed out ⇒ treat as unhealthy


def timed_dir_entries(path: Path, timeout: float = 3.0) -> tuple[int, float]:
    """count_dir_entries + real elapsed ms: (-1, timeout*1000) on timeout.

    The elapsed value is the honest 'directory listing responsiveness' metric
    — how long the mounted filesystem took to answer a listing request.
    """
    t0 = time.monotonic()
    n = count_dir_entries(path, timeout=timeout)
    return n, (time.monotonic() - t0) * 1000.0


# ── System stats via ctypes (instant, zero subprocess cost) ───────────────
# Windows-only system calls; None on Linux (the Qt dashboard that uses them
# is Windows-only, the CLI never calls them).
_kernel32 = ctypes.windll.kernel32 if os.name == "nt" else None
_user32 = ctypes.windll.user32 if os.name == "nt" else None


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32),
                ("dwHighDateTime", ctypes.c_uint32)]


def cpu_ticks() -> tuple[int, int]:
    """(idle, total) kernel time in 100ns units — diff two calls for CPU %."""
    idle, kernel, user = _FILETIME(), _FILETIME(), _FILETIME()
    if not _kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        return (0, 0)
    to64 = lambda ft: (ft.dwHighDateTime << 32) | ft.dwLowDateTime
    i, k, u = to64(idle), to64(kernel), to64(user)
    return (i, k + u)


def cpu_percent_between(prev: tuple[int, int], cur: tuple[int, int]) -> float:
    di = cur[0] - prev[0]
    dt = cur[1] - prev[1]
    if dt <= 0 or di < 0:
        return 0.0
    return max(0.0, min(100.0, (1.0 - di / dt) * 100.0))


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


def memory_stats() -> dict:
    m = _MEMORYSTATUSEX()
    m.dwLength = ctypes.sizeof(m)
    if not _kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
        return {}
    total_gb = m.ullTotalPhys / 1024 ** 3
    free_gb = m.ullAvailPhys / 1024 ** 3
    used_gb = total_gb - free_gb
    return {
        "total_gb": round(total_gb, 1),
        "free_gb": round(free_gb, 1),
        "used_gb": round(used_gb, 1),
        "used_pct": round(used_gb / total_gb * 100) if total_gb else 0,
    }


def uptime_hours() -> float:
    _kernel32.GetTickCount64.restype = ctypes.c_uint64
    return _kernel32.GetTickCount64() / 3_600_000.0


def hostname() -> str:
    return socket.gethostname()


def list_drives() -> list[dict]:
    """Ready fixed/removable/network drives, for the wizard's folder
    suggestions. Uses GetLogicalDrives + GetDriveTypeW — no subprocess.

    Network drives are included (an rclone target may legitimately live on
    one); CD-ROM and RAM disks are omitted since they are never mount targets.
    A drive that reports no size (empty card reader, disconnected share) is
    skipped rather than guessed at.
    """
    DRIVE_REMOVABLE, DRIVE_FIXED, DRIVE_REMOTE = 2, 3, 4
    try:
        _kernel32.GetLogicalDrives.restype = ctypes.c_uint32
        mask = _kernel32.GetLogicalDrives()
    except Exception:
        return []
    out: list[dict] = []
    for i in range(26):
        if not (mask >> i) & 1:
            continue
        root = f"{chr(65 + i)}:\\"
        try:
            kind = int(_kernel32.GetDriveTypeW(root))
        except Exception:
            continue
        if kind not in (DRIVE_REMOVABLE, DRIVE_FIXED, DRIVE_REMOTE):
            continue
        try:
            u = shutil.disk_usage(root)
        except OSError:
            continue                      # not ready — skip, never fabricate
        total = u.total / 1024 ** 3
        free = u.free / 1024 ** 3
        if total <= 0:
            continue
        out.append({
            "root": root,
            "label": {DRIVE_REMOVABLE: "removable", DRIVE_FIXED: "fixed",
                      DRIVE_REMOTE: "network"}.get(kind, "other"),
            "total_gb": round(total, 1),
            "free_gb": round(free, 1),
        })
    return out


def dir_is_empty(path: str) -> bool | None:
    """True/False for an existing directory; None when it is missing or
    unreadable (the caller reports honestly instead of assuming empty).

    Exists for the mount-target guard: rclone mounts OVER the target folder, and
    the boot script renames a populated folder aside to make room. A user
    pointing the target at a real media folder therefore needs an explicit
    warning, and this is how we detect that case before writing any registry.
    """
    p = str(path or "").strip()
    if not p:
        return None
    try:
        if not os.path.isdir(p):
            return None
        with os.scandir(p) as it:
            for _entry in it:
                return False
        return True
    except OSError:
        return None


def disk_stats(path: str = "M:\\", timeout: float = 2.0) -> dict:
    """Drive usage, guarded against hanging on dead network reparse points.

    ``shutil.disk_usage`` calls ``GetDiskFreeSpaceExW`` which blocks
    indefinitely when the path is a dead network mount (SMB/rclone).
    We run it in a throwaway daemon thread and abandon it on timeout.
    """
    box: list[dict] = []

    def _probe():
        try:
            u = shutil.disk_usage(path)
            total = u.total / 1024 ** 3
            free = u.free / 1024 ** 3
            used = u.used / 1024 ** 3
            box.append({
                "total_gb": round(total, 1),
                "free_gb": round(free, 1),
                "used_gb": round(used, 1),
                "used_pct": round(used / total * 100) if total else 0,
            })
        except OSError:
            box.append({})

    t = threading.Thread(target=_probe, daemon=True)
    t.start()
    t.join(timeout)
    return box[0] if box else {}


# ── Linux: same API, /proc-based implementations (app/posix.py) ───────────
# Rebinding the module names here reaches every caller: other modules import
# these names after util.py has finished executing, and util's own helpers
# look them up at call time. Windows code above is untouched.
if os.name != "nt":
    from . import posix as _posix

    _processes_named_uncached = _posix.processes_named  # noqa: F811
    processes_cmdline = _posix.processes_cmdline  # noqa: F811
    processes_exe = _posix.processes_exe  # noqa: F811
    process_start_time = _posix.process_start_time  # noqa: F811
    terminate_pids = _posix.terminate_pids  # noqa: F811
    cpu_ticks = _posix.cpu_ticks  # noqa: F811
    memory_stats = _posix.memory_stats  # noqa: F811
    uptime_hours = _posix.uptime_hours  # noqa: F811

    def run_ps(script: str, timeout: int = 15, as_json: bool = False):  # noqa: F811
        return {} if as_json else ""      # no PowerShell on Linux


def foreign_path(p: str) -> bool:
    """A library folder that belongs to ANOTHER computer of the same Plex
    library (an E:\\Movies path seen from Linux, or /srv/... from Windows).
    It can never exist here, so it is not 'missing'."""
    p = str(p)
    if os.name == "nt":
        return p.startswith("/")
    return not p.startswith("/")


def library_folder_report(libs: list[dict], timeout: float = 3.0) -> dict[str, dict]:
    """{library title: {'missing': [...], 'foreign': [...], 'unknown': bool}}.

    Folder checks run on a helper thread with ONE overall time limit: these
    folders live on the network mount, and a stuck mount must never freeze
    the caller (the dashboard used to check them in its drawing loop - and
    each check added one more stuck request to a jammed mount)."""
    report: dict[str, dict] = {}
    local: list[str] = []
    for lb in libs or []:
        paths = [str(x) for x in lb.get("paths", []) or []]
        foreign = [x for x in paths if foreign_path(x)]
        report[str(lb.get("title", ""))] = {"missing": [], "foreign": foreign, "unknown": False,
                                            "_paths": [x for x in paths if x not in foreign]}
        local += report[str(lb.get("title", ""))]["_paths"]
    found: dict[str, bool] = {}

    def _check():
        for x in local:
            found[x] = os.path.isdir(x)

    t = threading.Thread(target=_check, daemon=True)
    t.start()
    t.join(timeout)
    for r in report.values():
        ps = r.pop("_paths")
        if any(x not in found for x in ps):
            r["unknown"] = True               # timed out: say "unknown", never "missing"
        r["missing"] = [x for x in ps if found.get(x) is False]
    return report
