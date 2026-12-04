"""Mount-link registry: which rclone remote mounts to which local folder.

Stored in ``mount-links.json`` next to the app — deliberately NOT in
settings.json, so the 9-key runtime schema stays untouched and this file can
be managed (and monkeypatched in tests) independently. Exactly one link is
active at a time; RcloneManager and the boot script mount the active link.

Schema:
{
  "active": "main",
  "links": [
    {"name": "main", "remote": "DhakaFlixAll:",
     "target": "M:\\PLEX\\media-mount"}
  ]
}

Backward compatibility: a missing/corrupt file is seeded IN MEMORY with the
classic hardcoded pairing; the file is only created when the user first saves
a change. An existing file is never silently overwritten.
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

from .config import DATA_DIR, ROOT

LINKS_FILE = DATA_DIR / "mount-links.json"

DEFAULT_REMOTE = "DhakaFlixAll:"
# Plex's expected mountpoint is one level up from the app dir
# (M:\PLEX\media-mount — the path the Plex library is configured to scan).
# A fresh install that has never saved a mount-links.json must still mount
# to that path; otherwise the user gets a generic "everything is red" because
# the auto-heal points at an internal folder Plex never looks at.
DEFAULT_TARGET = (str(ROOT.parent / "media-mount") if os.name == "nt"
                  else str(Path.home() / "media-mount"))

# rclone remote syntax:  name:  or  name:/sub/path  (no wildcards/quotes).
REMOTE_RE = re.compile(r"^[A-Za-z0-9_\- .]+:(?:/[^*?\"<>|]*)?$")
NAME_RE = re.compile(r"^[A-Za-z0-9_\- ]{1,40}$")
# Absolute Windows path (drive or UNC) for the mount target.
TARGET_RE = (re.compile(r"^(?:[A-Za-z]:[\\/].+|\\\\.+)$") if os.name == "nt"
             else re.compile(r"^/.+"))           # Linux: absolute POSIX path

_lock = threading.Lock()

# Selftest sandbox: validation still runs, but nothing is written to disk.
SELFTEST = bool(os.environ.get("PLEXCTRL_SELFTEST"))


def _seed() -> dict:
    return {"active": "main",
            "links": [{"name": "main", "remote": DEFAULT_REMOTE,
                       "target": DEFAULT_TARGET}]}


def _normalize(entry: object) -> dict | None:
    if not isinstance(entry, dict):
        return None
    return {"name": str(entry.get("name", "")).strip(),
            "remote": str(entry.get("remote", "")).strip(),
            "target": str(entry.get("target", "")).strip()}


def load_links() -> dict:
    """Registry contents (or the in-memory seed). Read-only, never creates."""
    with _lock:
        try:
            d = json.loads(LINKS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return _seed()
        if not isinstance(d, dict) or not isinstance(d.get("links"), list):
            return _seed()
        links = [m for m in (_normalize(e) for e in d["links"]) if m]
        if not links:
            return _seed()
        active = str(d.get("active", "")).strip()
        if not any(l["name"] == active for l in links):
            active = links[0]["name"]
        return {"active": active, "links": links}


def _save_unlocked(d: dict) -> None:
    LINKS_FILE.parent.mkdir(parents=True, exist_ok=True)   # fresh Linux install
    tmp = LINKS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(LINKS_FILE))


def _norm(p: str) -> str:
    if os.name != "nt":
        return os.path.normpath(str(p)).rstrip("/") or "/"
    return os.path.normcase(os.path.normpath(str(p).replace("/", "\\"))).rstrip("\\")


_POSIX_SYSTEM = ("/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc", "/run",
                 "/sbin", "/snap", "/sys", "/usr", "/var/lib", "/var/log")


def _protected_posix(nt: str) -> str | None:
    if nt == "/":
        return "Target must not be the filesystem root"
    app = _norm(str(ROOT))
    if nt == app or app.startswith(nt + "/"):
        return "Target must not be the app folder or a folder that contains it"
    for p in _POSIX_SYSTEM + (str(DATA_DIR),):
        if nt == p or nt.startswith(p + "/"):
            return f"Target must not be inside a protected folder ({p})"
    if nt in (_norm(str(Path.home())), "/home", "/root", "/mnt", "/media", "/srv", "/opt"):
        return "Target must be a dedicated folder, not a top-level or home folder"
    return None


def protected_reason(target: str) -> str | None:
    """Why *target* must never be a mount folder, or None if it may be.

    rclone mounts OVER the folder, and a stale-mount cleanup may remove or
    rename it, so system folders, drive roots, the app folder (and anything
    containing or inside it) and Plex's data/backup folders are refused."""
    t = str(target or "").strip()
    if not t:
        return None
    nt = _norm(t)
    if os.name != "nt":
        return _protected_posix(nt)
    if re.fullmatch(r"[a-z]:", nt):
        return "Target must not be a drive root"
    app = _norm(str(ROOT))
    if nt == app or app.startswith(nt + "\\"):
        return "Target must not be the app folder or a folder that contains it"
    env = os.environ
    protected = [env.get(k) for k in ("SystemRoot", "WINDIR", "ProgramFiles",
                                      "ProgramFiles(x86)", "ProgramData",
                                      "APPDATA", "LOCALAPPDATA")]
    protected += [str(ROOT.parent / "Plex Media Server"), str(ROOT.parent / "Backups")]
    for p in filter(None, protected):
        np_ = _norm(p)
        if nt == np_ or nt.startswith(np_ + "\\"):
            return f"Target must not be inside a protected folder ({p})"
    prof = env.get("USERPROFILE")
    if prof and nt == _norm(prof):
        return "Target must not be your user profile folder"
    return None


def validate_entry(entry: dict, others: list[dict]) -> str | None:
    """Return an error string, or None when the entry is acceptable.

    ``others`` = the entries this one will live alongside (its own name is
    allowed to collide with itself only if identical name — caller handles
    replacement).
    """
    name = str(entry.get("name", "")).strip()
    remote = str(entry.get("remote", "")).strip()
    target = str(entry.get("target", "")).strip()
    if not NAME_RE.match(name):
        return "Link name must be 1–40 letters/digits/space/_/-"
    for o in others:
        if o.get("name") == name and o is not entry:
            return f"A link named '{name}' already exists"
    if not REMOTE_RE.match(remote):
        return ("Remote must look like 'name:' or 'name:/sub/path' "
                "(rclone remote syntax, no wildcards)")
    if not TARGET_RE.match(target):
        return "Target must be an absolute folder path (e.g. M:\\mounts\\tv)"
    if target.rstrip("\\/").lower() == str(ROOT).rstrip("\\/").lower():
        return "Target must not be the app folder itself"
    return protected_reason(target)


def active() -> dict:
    """The active link entry (falls back to the first, then the seed)."""
    d = load_links()
    for l in d["links"]:
        if l["name"] == d["active"]:
            return l
    return d["links"][0]


def active_remote() -> str:
    return str(active().get("remote", DEFAULT_REMOTE))


def active_target() -> str:
    return str(active().get("target", DEFAULT_TARGET))


def save_registry(active_name: str, entries: list[dict]) -> dict:
    """Validate + persist the whole registry. Returns {ok, msg}."""
    links = [m for m in (_normalize(e) for e in entries) if m]
    if not links:
        return {"ok": False, "msg": "At least one mount link must exist"}
    seen: set[str] = set()
    for l in links:
        if l["name"] in seen:
            return {"ok": False, "msg": f"Duplicate link name '{l['name']}'"}
        seen.add(l["name"])
        err = validate_entry(l, [o for o in links if o is not l])
        if err:
            return {"ok": False, "msg": f"'{l['name']}': {err}"}
    name = str(active_name or "").strip()
    if name not in seen:
        return {"ok": False, "msg": f"Active link '{name}' is not in the list"}
    if SELFTEST:
        return {"ok": True, "msg": "[selftest] save suppressed"}
    with _lock:
        try:
            _save_unlocked({"active": name, "links": links})
        except OSError as e:
            return {"ok": False, "msg": f"Could not write {LINKS_FILE.name}: {e}"}
    return {"ok": True, "msg": "Mount links saved"}
