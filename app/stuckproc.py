"""Find Plex processes stuck reading the media mount (Linux /proc).

2026-12-15: a source server (BDFlix4) stopped answering. Three Plex matcher
processes sat 42 min in an uninterruptible read of its files, holding the
artwork refresh and the database; only 4 FUSE requests were waiting, far
below the mass-jam alarm, so nothing healed it. A read that hasn't moved for
minutes is hung no matter how few there are.
"""
from __future__ import annotations

import os
from pathlib import Path

PLEX_COMMS = ("Plex Media Scan", "Plex Media Serv", "Plex Transcoder", "Plex Media Fing",
              "Plex Script Hos", "Plex Tuner Serv")
KILLABLE = ("Plex Media Scan", "Plex Media Fing", "Plex Script Hos")   # background helpers only


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def blocked_readers(mount: str, proc: str = "/proc") -> list[dict]:
    """Plex THREADS in D state reading the media mount.

    Per thread, not per process (2026-12-16): four Plex Media Server threads
    (the scanner pipe, media analysis) hung 3 h on reads of a source that had
    been down, while the same process kept streaming a film - its total read
    counter moved, so a per-process check called it healthy.

    A thread counts when its kernel stack is in FUSE (or, if the stack can't
    be read, its process has a file open under `mount`). Returns
    [{pid, tid, comm, file, rchar}]; rchar is the thread's bytes read so far,
    so the caller tells a slow read (moves) from a hung one (doesn't)."""
    if not mount:
        return []
    m = str(mount).rstrip("/") + "/"
    out = []
    try:
        pids = [d for d in os.listdir(proc) if d.isdigit()]
    except OSError:
        return []
    for pid in pids:
        base = Path(proc) / pid
        comm = _read(base / "comm").strip()
        if comm not in PLEX_COMMS:
            continue
        try:
            tasks = os.listdir(base / "task")
        except OSError:
            continue
        dtasks = [t for t in tasks if _state(base / "task" / t) == "D"]
        if not dtasks:
            continue
        f = _mount_file(base, m)
        for t in dtasks:
            tb = base / "task" / t
            stack = _read(tb / "stack")
            if stack:
                if "fuse" not in stack:
                    continue                      # blocked on something else (SD card, DB)
            elif not f:
                continue
            out.append({"pid": int(pid), "tid": int(t), "comm": comm, "file": f or m,
                        "rchar": _rchar(tb / "io")})
    return out


def item_of(pid: int, proc: str = "/proc") -> int | None:
    """The library item a Plex matcher works on (`--item 845015` on its command line)."""
    try:
        with open(os.path.join(proc, str(pid), "cmdline"), "rb") as f:
            args = f.read().decode("utf-8", "replace").split("\0")
    except OSError:
        return None
    for i, a in enumerate(args[:-1]):
        if a == "--item":
            try:
                return int(args[i + 1])
            except ValueError:
                return None
    return None


def _mount_file(base: Path, m: str) -> str:
    try:
        for fd in os.listdir(base / "fd"):
            try:
                tgt = os.readlink(base / "fd" / fd)
            except OSError:
                continue
            if tgt.startswith(m):
                return tgt
    except OSError:
        pass
    return ""


def _rchar(io: Path) -> int:
    for line in _read(io).splitlines():
        if line.startswith("rchar:"):
            try:
                return int(line.split()[1])
            except (IndexError, ValueError):
                return 0
    return 0


def _state(task: Path) -> str:
    for line in _read(task / "status").splitlines():
        if line.startswith("State:"):
            parts = line.split()
            return parts[1] if len(parts) > 1 else ""
    return ""


def source_of(path: str, mount: str) -> str:
    """First folder under the mount = the source server in a union (BDFlix4)."""
    mount = str(mount or "").rstrip("/")
    rel = path[len(mount) + 1:] if mount and path.startswith(mount + "/") else path
    return rel.split("/", 1)[0] or "?"
