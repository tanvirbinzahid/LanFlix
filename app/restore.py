"""Bring back films Plex hid by mistake.

2026-12-20 05:50: the phone's Wi-Fi dropped for 10 minutes in the middle of a
Movies scan. Every folder listing failed at once ("network is unreachable"), so
Plex took ~9,900 files for deleted and marked them missing: the films stay in
the library but don't play. The trash guard kept Plex from removing them for
good, yet nothing brought them back for 4 days - each later scan of that library
was cancelled or stalled before it reached those folders.

online()   is there a route to the source servers? Asked on every watcher step
           (it sends no traffic), so a scan is stopped seconds after the network
           goes, not after thousands of films (engine._scan_shield).
run()      files Plex marks as missing that ARE on the mount: rescan just their
           folders, one after the other. A folder scan
           (/library/sections/<k>/refresh?path=...) deletes nothing. Files that
           are really gone stay hidden.
"""
from __future__ import annotations

import collections
import errno
import ipaddress
import json
import os
import socket
import sqlite3
import threading
import time
import urllib.parse

from .config import DATA_DIR

STATE = DATA_DIR / "restore.json"
FEW = 10                  # up to this many hidden files in a folder: rescan only their own folders
SAMPLE = 3                # files looked at per folder to see whether they are back
POLL_S = 10.0
QUIET_POLLS = 6           # no scan at all for this many polls = ours is done (or was cancelled)
FOLDER_TRIES = 5
FOLDER_MAX_S = 6 * 3600.0
SKIP_S = 86400.0          # a folder that didn't come back is left alone this long
_NO_ROUTE = {errno.ENETUNREACH, errno.ENETDOWN, errno.EHOSTUNREACH, errno.EADDRNOTAVAIL}


# ── is the network there? ────────────────────────────────────────────────
def has_route(hosts) -> bool:
    """Can packets leave for any of these addresses? connect() on a UDP socket sends
    nothing, it only makes the kernel pick a route, so this takes microseconds and says
    no the moment the Wi-Fi is gone. Any other error is no proof of an outage."""
    for h in hosts:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((h, 80))
            return True
        except OSError as e:
            if e.errno not in _NO_ROUTE:
                return True
    return False


_hosts: dict = {"at": -1e18, "ips": []}


def source_ips(max_age: float = 600.0) -> list[str]:
    """Numeric addresses of the mount's servers (names would need DNS: slow when offline)."""
    now = time.monotonic()
    if now - _hosts["at"] < max_age:
        return _hosts["ips"]
    ips = []
    try:
        from .rclone import current_remote
        from .remotes import source_tree
        for r in source_tree(current_remote())["rows"]:
            h = urllib.parse.urlparse(r.get("url") or "").hostname or ""
            try:
                ips.append(str(ipaddress.IPv4Address(h)))
            except ValueError:
                continue
    except Exception:
        pass
    _hosts.update(at=now, ips=ips or ["1.1.1.1"])
    return _hosts["ips"]


def online() -> bool:
    return has_route(source_ips())


# ── what is hidden, and is it back? ──────────────────────────────────────
def _text(b: bytes) -> str:
    return b.decode("utf-8", "surrogateescape")      # some servers have names in other encodings


def open_db() -> sqlite3.Connection:
    from . import artwork
    con = artwork.open_db()
    con.text_factory = _text
    return con


def _like(prefix: str) -> str:
    for ch in ("\\", "%", "_"):
        prefix = prefix.replace(ch, "\\" + ch)
    return prefix.rstrip("/") + "/%"


def _sql(path: str):
    try:
        path.encode("utf-8")
        return path
    except UnicodeEncodeError:
        return path.encode("utf-8", "surrogateescape")


def hidden(con, mount: str) -> list[tuple[str, str]]:
    """(library section, file) for every file on the mount that Plex marks as missing."""
    return [(str(s), f) for s, f in con.execute(
        "select i.library_section_id, p.file from media_parts p join media_items i on i.id = p.media_item_id "
        "where p.deleted_at is not null and p.file like cast(? as text) escape '\\'", (_like(mount),))
        if s is not None and f]


def count_hidden(con, folder: str) -> int:
    return con.execute("select count(*) from media_parts where deleted_at is not null "
                       "and file like cast(? as text) escape '\\'", (_sql(_like(folder)),)).fetchone()[0]


def group(files: list[tuple[str, str]], roots: dict[str, list[str]]) -> list[dict]:
    """The folders to rescan, most hidden files first: the folder below the library folder
    ('English Movies/(2019)'), or just the films' own folders when only a few are hidden.
    Files outside today's library folders are left out (nothing would scan them)."""
    by: dict[tuple[str, str], list[str]] = collections.defaultdict(list)
    for sec, f in files:
        root = max((r for r in roots.get(sec, []) if f.startswith(r + "/")), key=len, default=None)
        if root:
            rel = f[len(root) + 1:]
            by[(sec, f"{root}/{rel.split('/', 1)[0]}" if "/" in rel else root)].append(f)
    out = []
    for (sec, folder), fs in by.items():
        if len(fs) > FEW:
            out.append({"section": sec, "path": folder, "files": fs})
            continue
        own = collections.defaultdict(list)
        for f in fs:
            own[f.rsplit("/", 1)[0]].append(f)
        out += [{"section": sec, "path": d, "files": x} for d, x in own.items()]
    return sorted(out, key=lambda g: (-len(g["files"]), g["path"]))


def exists(path: str, timeout: float = 25.0) -> bool | None:
    """os.path.exists that gives up (None): a listing on a dead server can block for minutes."""
    box: list[bool] = []
    t = threading.Thread(target=lambda: box.append(os.path.exists(path)), daemon=True)
    t.start()
    t.join(timeout)
    return box[0] if box else None


def is_back(files: list[str], look=exists) -> bool | None:
    """Are they on the server again? None = the server didn't answer, so nobody knows."""
    for f in files[::max(1, len(files) // SAMPLE)][:SAMPLE]:
        r = look(f)
        if r is not False:
            return r
    return False


# ── Plex ─────────────────────────────────────────────────────────────────
def scan_folder(section: str, path: str) -> bool:
    from .plexm import _get
    r = _get(f"/library/sections/{section}/refresh?path="
             + urllib.parse.quote(path, errors="surrogateescape"), timeout=30)
    return bool(r) and r.get("status") in (200, 202)


def any_scan() -> bool:
    """Is Plex scanning anything? It scans one library at a time, so ours waits its turn
    behind the others. Not answering counts as yes (busy, not finished)."""
    from . import plexhealth as ph
    acts = ph.activities()
    return acts is None or any(a["type"] in ph.SCAN_TYPES for a in acts)


def save_state(s: dict) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps({**s, "updated": time.time()}), encoding="utf-8")
        os.replace(tmp, STATE)
    except (OSError, UnicodeError):
        pass


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _short(path: str, mount: str) -> str:
    p = path[len(mount) + 1:] if path.startswith(mount + "/") else path
    return p.encode("utf-8", "replace").decode("utf-8")


# ── the run ──────────────────────────────────────────────────────────────
def run(event, mount: str, hold=lambda: False, stop=lambda: False, tried: dict | None = None, con=None,
        scan=scan_folder, scanning=any_scan, look=exists, sleep=time.sleep, clock=time.monotonic) -> dict:
    """One pass over everything that is hidden but back. `hold` = wait (network or mount
    away, someone is starting a film); `tried` {folder: when} remembers folders that did not
    come back. Returns {hidden, back, restored, folders}."""
    mount = str(mount).rstrip("/")
    tried = {} if tried is None else tried
    own = con is None
    con = con or open_db()
    try:
        roots: dict[str, list[str]] = collections.defaultdict(list)
        for s, r in con.execute("select library_section_id, root_path from section_locations"):
            roots[str(s)].append((r or "").rstrip("/"))
        files = hidden(con, mount)
        todo = [g for g in group(files, roots) if clock() - tried.get(g["path"], -1e18) >= SKIP_S]
        res = {"hidden": len(files), "back": 0, "restored": 0, "folders": 0}
        work, silent = [], set()
        for g in todo:
            if stop():
                return res
            source = _short(g["path"], mount).split("/", 1)[0]
            back = None if source in silent else is_back(g["files"], look)
            if back:
                work.append(g)
            elif back is None:
                silent.add(source)            # don't wait for a dead server once per folder
            else:
                tried[g["path"]] = clock()
        res["back"] = sum(len(g["files"]) for g in work)
        if not work:
            save_state({**res, "running": ""})
            return res
        event(f"{res['back']:,} files are marked missing in Plex although they are on the server (a scan ran "
              f"while the network was away) - rescanning {len(work)} folder(s) to bring them back")
        for g in work:
            if stop():
                break
            save_state({**res, "running": _short(g["path"], mount)})
            before = left = count_hidden(con, g["path"])
            t0 = clock()
            for _ in range(FOLDER_TRIES):
                while hold() and not stop():
                    sleep(POLL_S)
                if stop() or not left or clock() - t0 > FOLDER_MAX_S:
                    break
                if not scan(g["section"], g["path"]):
                    sleep(3 * POLL_S)
                    continue
                left = _wait(con, g["path"], scanning, stop, sleep, clock, t0)
            res["restored"] += before - left
            res["folders"] += 1
            if left >= before:
                tried[g["path"]] = clock()
            elif before >= 100:
                event(f"Back in Plex: {before - left:,} of {before:,} in {_short(g['path'], mount)}")
        res["hidden"] = len(hidden(con, mount))
        save_state({**res, "running": ""})
        event(f"Restore finished: {res['restored']:,} files are back in Plex, {res['hidden']:,} still marked missing"
              if res["restored"] else
              f"Restore: nothing came back from {res['folders']} folder scan(s) - next try tomorrow")
        return res
    finally:
        if own:
            con.close()


def _wait(con, folder: str, scanning, stop, sleep, clock, t0: float) -> int:
    """Until the folder has nothing hidden left, or Plex has stopped scanning."""
    quiet, left = 0, count_hidden(con, folder)
    while left and quiet < QUIET_POLLS and not stop() and clock() - t0 <= FOLDER_MAX_S:
        sleep(POLL_S)
        quiet = 0 if scanning() else quiet + 1
        try:
            left = count_hidden(con, folder)
        except sqlite3.Error:                 # Plex is writing: ask again next time
            continue
    return left
