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
    """Plex processes with a task in D state and a file open under `mount`.

    Returns [{pid, comm, file, rchar}]; rchar (bytes read so far) lets the
    caller tell a slow read (moves) from a hung one (doesn't)."""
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
        if not any(_state(base / "task" / t) == "D" for t in tasks):
            continue
        f = ""
        try:
            for fd in os.listdir(base / "fd"):
                try:
                    tgt = os.readlink(base / "fd" / fd)
                except OSError:
                    continue
                if tgt.startswith(m):
                    f = tgt
                    break
        except OSError:
            continue
        if not f:
            continue
        rchar = 0
        for line in _read(base / "io").splitlines():
            if line.startswith("rchar:"):
                try:
                    rchar = int(line.split()[1])
                except (IndexError, ValueError):
                    pass
        out.append({"pid": int(pid), "comm": comm, "file": f, "rchar": rchar})
    return out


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
