"""Plex Media Server lifecycle + local HTTP API access.

Read-only against Plex data: the only files touched are the admin token
(read) and the server log (read) — both pre-existing behaviors of this app.
All start/stop methods are no-ops under PLEXCTRL_SELFTEST.
"""
from __future__ import annotations

import os
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

from .config import load
from .util import (CREATE_NO_WINDOW, TTLCache, processes_exe, processes_named,
                   stop_pids_gracefully,
                   wait_gone)

# Last-resort constants (this dev machine's layout). Real callers resolve
# via detect_plex_exe()/plex_base_url() below (release-plan §1 HIGH rows).
_PLEX_EXE_FALLBACK = "C:/Program Files/Plex/Plex Media Server/Plex Media Server.exe"
PLEX_DATA = (Path.home() / "AppData/Local/Plex Media Server" if os.name == "nt"
             else Path("/var/lib/plexmediaserver/Library/Application Support/Plex Media Server"))
PLEX_TOKEN_FILE = PLEX_DATA / ".LocalAdminToken"
PLEX_LOG = Path(os.environ.get("LANFLIX_PLEX_LOG") or PLEX_DATA / "Logs/Plex Media Server.log")

_plex_cache = TTLCache()


def detect_plex_exe() -> str:
    """Settings override `plex_exe` → standard install locations → fallback
    constant. Pure filesystem stats behind a 600 s cache — cheap enough
    that the poll loop can call it freely."""
    def _find() -> str:
        override = str(load().get("plex_exe", "") or "")
        if override and Path(override).exists():
            return override
        for cand in (
                Path("C:/Program Files/Plex/Plex Media Server/Plex Media Server.exe"),
                Path("C:/Program Files (x86)/Plex/Plex Media Server/Plex Media Server.exe"),
                Path.home() / "AppData/Local/Programs/Plex/Plex Media Server"
                              / "Plex Media Server.exe"):
            if cand.exists():
                return str(cand)
        return _PLEX_EXE_FALLBACK

    return str(_plex_cache.get_or_set("plex_exe", 600.0, _find))


def plex_base_url() -> str:
    """Settings override `plex_base_url` → loopback. Plex Media Server
    always listens on 127.0.0.1, so the dist default needs no LAN IP; the
    override exists for split-interface setups."""
    return str(load().get("plex_base_url", "") or "http://127.0.0.1:32400")


SELFTEST = bool(os.environ.get("PLEXCTRL_SELFTEST"))
_REMOTE_MSG = {"ok": False, "msg": ("Plex runs on another server (setting plex_local is off) — "
                                    "this machine never starts or stops it")}


def _plex_is_local() -> bool:
    return bool(load().get("plex_local", True))


def _read_token() -> str | None:
    """$LANFLIX_PLEX_TOKEN, else the local admin token file (Windows), else
    PlexOnlineToken from Preferences.xml (Linux package layout)."""
    env = os.environ.get("LANFLIX_PLEX_TOKEN", "").strip()
    if env:
        return env
    try:
        if PLEX_TOKEN_FILE.exists():
            return PLEX_TOKEN_FILE.read_text().strip() or None
        prefs = PLEX_DATA / "Preferences.xml"
        if os.name != "nt" and prefs.exists():
            return ET.parse(prefs).getroot().attrib.get("PlexOnlineToken") or None
    except (OSError, ET.ParseError):
        return None
    return None


def _request(path: str, method: str = "GET", timeout: int = 15) -> dict | None:
    """Plex API request; returns {'status', 'body'} or {'status': 0, 'error'}.

    Timeout: Plex can stall responding to mutating calls (create/edit/delete)
    while a library scan holds the DB busy — the operation still succeeds
    server-side, so an 8 s default made those look like failures. Default 15 s.
    """
    token = _read_token()
    if not token:
        return {"status": 0, "error": "no token"}
    sep = "&" if "?" in path else "?"
    url = f"{plex_base_url()}{path}{sep}X-Plex-Token={urllib.parse.quote(token)}"
    req = urllib.request.Request(url, method=method)
    try:
        r = urllib.request.urlopen(req, timeout=timeout)
        return {"status": r.status, "body": r.read().decode("utf-8", errors="replace")}
    except urllib.error.HTTPError as e:
        # HTTPError is also a response object — read it so server error text
        # (why a create/edit was refused) reaches the UI.
        try:
            body = e.read().decode("utf-8", errors="replace")[:300]
        except OSError:
            body = ""
        err = f"HTTP {e.code}: {e.reason}"
        if body:
            err += f" — {body.strip()[:200]}"
        return {"status": e.code, "error": err}
    except (urllib.error.URLError, socket.timeout, OSError) as e:
        return {"status": 0, "error": f"Connection error: {e}"}
    except Exception as e:
        return {"status": 0, "error": str(e)}


def _get(path: str, timeout: int = 8) -> dict | None:
    return _request(path, "GET", timeout)


# Library section types → /library/agents type code and stock scanner name.
# NOTE (2026-09-21): the modern Plex scanner enum has NO trailing "Scanner"
# (verified from live sections: "Plex Movie", "Plex TV Series", …). Sending
# "Plex Series Scanner" makes the PUT fail with 400 "'language' is invalid"
# (misleading — the real cause is the scanner enum mismatch).
LIB_TYPES = {
    "movie":  (1, "Plex Movie"),
    "show":   (2, "Plex TV Series"),
    "artist": (8, "Plex Music"),
    "photo":  (13, "Plex Photo"),
}


def _on_media_mount(path: str) -> bool:
    """True when a library path lives under our rclone mountpoint
    (the ACTIVE mount link's target folder)."""
    from .rclone import current_mount
    def norm(p: str) -> str:
        return str(p).replace("\\", "/").rstrip("/").lower()
    mp = norm(str(current_mount()))
    lp = norm(path)
    return bool(lp) and (lp == mp or lp.startswith(mp + "/"))


PMS_HOME = Path(os.environ.get("LANFLIX_PMS_HOME", "/usr/lib/plexmediaserver"))


def _has_systemd() -> bool:
    """systemd is PID 1 (false in chroots, most containers and old WSL)."""
    import shutil
    return os.path.isdir("/run/systemd/system") and bool(shutil.which("systemctl"))


def _pms_pids() -> list[int]:
    # Uncached: start/stop poll this to see a process appear or vanish, and
    # processes_named() shares results for a few seconds.
    from . import posix
    return [p["pid"] for p in posix.processes_named("Plex Media Server.exe")]


def _direct(action: str) -> dict:
    """Linux without systemd: run the packaged server binary ourselves, as
    the `plex` user when we are root (same env as the package's unit file).
    Stop is graceful — SIGTERM, up to 35 s for Plex to close its database —
    and SIGKILL only as the fallback, mirroring the Windows path."""
    import signal
    if action == "restart":
        r = _direct("stop")
        return r if not r["ok"] else _direct("start")
    if action == "stop":
        pids = _pms_pids()
        if not pids:
            return {"ok": True, "msg": "Plex was not running"}
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        if wait_gone(lambda: _pms_pids(), timeout=35.0):
            return {"ok": True, "msg": "Plex stopped"}
        for pid in _pms_pids():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        return {"ok": True, "msg": "Plex stopped (forced after 35 s)"}
    if _pms_pids():
        return {"ok": True, "msg": "Already running"}
    exe = PMS_HOME / "Plex Media Server"
    if not exe.exists():
        return {"ok": False, "msg": (f"Plex Media Server is not installed ({exe} missing) — "
                                     "install the plexmediaserver .deb from plex.tv/media-server-downloads")}
    env = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
           "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "HOME": "/var/lib/plexmediaserver",
           "TMPDIR": "/tmp", "PLEX_MEDIA_SERVER_HOME": str(PMS_HOME),
           "PLEX_MEDIA_SERVER_MAX_PLUGIN_PROCS": "6",
           "PLEX_MEDIA_SERVER_APPLICATION_SUPPORT_DIR": str(PLEX_DATA.parent)}
    kw: dict = {}
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        try:
            import pwd
            pw = pwd.getpwnam(os.environ.get("LANFLIX_PLEX_USER", "plex"))
            # keep plex's supplementary groups (video; aid_inet on Android,
            # where only that group may open network sockets)
            kw = {"user": pw.pw_uid, "group": pw.pw_gid,
                  "extra_groups": os.getgrouplist(pw.pw_name, pw.pw_gid)}
            if not PLEX_DATA.parent.is_dir():   # what the unit's ExecStartPre does
                PLEX_DATA.parent.mkdir(parents=True, exist_ok=True)
                os.chown(PLEX_DATA.parent, pw.pw_uid, pw.pw_gid)
        except (KeyError, OSError):
            pass                                # no plex user: run as root
    try:
        # Double-fork through sh: Plex is re-parented to init, which reaps it,
        # so it never lingers as a zombie of a long-running `lanflix watch`.
        subprocess.run(["/bin/sh", "-c", '"$0" </dev/null >/dev/null 2>&1 &', str(exe)],
                       env=env, cwd="/", start_new_session=True, timeout=15, **kw)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"ok": False, "msg": f"Failed to launch Plex: {e}"}
    deadline = time.monotonic() + 90           # small ARM boards start slowly
    while time.monotonic() < deadline:
        PlexManager._cache.invalidate()
        if PlexManager.reachable():
            return {"ok": True, "msg": "Plex started"}
        if not _pms_pids():
            return {"ok": False, "msg": f"Plex exited during startup — see {PLEX_LOG}"}
        time.sleep(2)
    return {"ok": False, "msg": "Plex is running but its API is not answering yet"}


def _service(action: str) -> dict:
    """Linux: Plex is the `plexmediaserver` systemd unit (override with
    $LANFLIX_PLEX_SERVICE). systemd stops it gracefully (SIGTERM + timeout),
    so the database is never cut off mid-write by this app. Needs root:
    uses `sudo -n` (never prompts) when not already root. Without systemd
    (chroot / container) the server binary is managed directly."""
    if not _has_systemd():
        return _direct(action)
    unit = os.environ.get("LANFLIX_PLEX_SERVICE", "plexmediaserver")
    cmd = ["systemctl", action, unit]
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        cmd = ["sudo", "-n"] + cmd
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"ok": False, "msg": f"systemctl {action} {unit} failed: {e}"}
    if r.returncode != 0:
        err = (r.stderr or "").strip()
        if "password is required" in err or "a terminal is required" in err:
            err = f"needs root - run: sudo systemctl {action} {unit}  (or sudo lanflix plex {action})"
        return {"ok": False, "msg": err or f"systemctl {action} {unit} exited {r.returncode}"}
    if action == "start":
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if PlexManager.reachable():
                return {"ok": True, "msg": "Plex started"}
            time.sleep(1)
        return {"ok": False, "msg": f"{unit} started but the Plex API is not answering yet"}
    return {"ok": True, "msg": f"Plex {action}ped" if action == "stop" else f"Plex {action}ed"}


class _LookupFailed(Exception):
    """Raised inside a TTLCache fill so a failed lookup is never stored."""


class PlexManager:
    _cache = TTLCache()
    _libs_last_good: list = []      # last successful libraries() result
    _libs_retry_at = 0.0            # failure back-off deadline (monotonic)

    # ── state ──
    @staticmethod
    def processes() -> list[dict]:
        """Cheap tasklist view (display only)."""
        return processes_named("Plex Media Server.exe")

    @staticmethod
    def own_processes() -> list[dict]:
        """PIDs whose ExecutablePath equals OUR Plex install.

        The only safe kill targets: an image-name match alone could catch an
        unrelated copy of 'Plex Media Server.exe' started from elsewhere.
        """
        return processes_exe("Plex Media Server.exe", detect_plex_exe())

    @staticmethod
    def is_running() -> bool:
        return len(PlexManager.processes()) > 0

    @staticmethod
    def reachable() -> bool:
        """HTTP /identity responds (server actually serving)."""

        def _probe() -> bool:
            resp = _get("/identity", timeout=3)
            return bool(resp and resp.get("status") == 200)

        return bool(PlexManager._cache.get_or_set("reachable", 8.0, _probe))

    @staticmethod
    def machine_id() -> str:
        """Server machineIdentifier (for Plex-Web deep links). Cached 5 min."""
        def _fetch() -> str:
            resp = _get("/identity", timeout=4)
            if resp and resp.get("body"):
                try:
                    return str(ET.fromstring(resp["body"])
                               .attrib.get("machineIdentifier", "") or "")
                except ET.ParseError:
                    return ""
            return ""
        def _fetch_ok() -> str:
            v = _fetch()
            if not v:
                raise _LookupFailed()       # never cache a failed lookup
            return v
        try:
            return str(PlexManager._cache.get_or_set("machine_id", 300.0, _fetch_ok))
        except _LookupFailed:
            return ""

    # ── lifecycle ──
    @staticmethod
    def start() -> dict:
        if SELFTEST:
            return {"ok": True, "msg": "[selftest] start suppressed"}
        if not _plex_is_local():
            return _REMOTE_MSG
        from .rclone import RcloneManager
        if not RcloneManager.mount_healthy():
            return {"ok": False,
                    "msg": ("Media mount is unhealthy — refusing to start Plex "
                            "against a dead source (library would see empty paths)")}
        from .plexhealth import mark_user_stop
        mark_user_stop(False)
        if os.name != "nt":
            return _service("start")
        if PlexManager.is_running():
            return {"ok": True, "msg": "Already running"}
        try:
            subprocess.Popen([detect_plex_exe()], creationflags=CREATE_NO_WINDOW)
            # Success means OUR executable is in the table — poll rather than
            # a fixed sleep so slow starts aren't false-negatives.
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if PlexManager.own_processes():
                    return {"ok": True, "msg": "Plex started"}
                time.sleep(1)
            return {"ok": False,
                    "msg": ("Plex was launched but its process never appeared — "
                            "check 'Plex Media Server.log' for startup errors")}
        except OSError as e:
            return {"ok": False, "msg": f"Failed to launch Plex: {e}"}

    @staticmethod
    def stop(intent: bool = True) -> dict:
        """Stop ONLY our validated Plex processes.

        intent=True (a person asked for it) leaves a marker so the watchdog's
        crash recovery doesn't start Plex again behind their back; restart()
        passes False. start() clears the marker."""
        if SELFTEST:
            return {"ok": True, "msg": "[selftest] stop suppressed"}
        if not _plex_is_local():
            return _REMOTE_MSG
        if intent:
            from .plexhealth import mark_user_stop
            mark_user_stop(True)
        if os.name != "nt":
            return _service("stop")
        targets = PlexManager.own_processes()
        if not targets:
            if PlexManager.processes():
                return {"ok": False,
                        "msg": ("Plex Media Server is running from a different "
                                "installation — this app will not touch it")}
            return {"ok": True, "msg": "Plex was not running"}
        # Graceful first: Plex may be mid-write on its SQLite DB/WAL, so ask
        # it to close and give it time; force-kill (with children) is only the
        # fallback. Waiting also stops start() racing the dying process.
        forced = stop_pids_gracefully([p["pid"] for p in targets],
                                      PlexManager.own_processes, grace=25.0)
        if forced:
            wait_gone(PlexManager.own_processes, timeout=10.0)
        if PlexManager.own_processes():
            return {"ok": False,
                    "msg": ("Plex did not stop within 35 s — it may be busy; "
                            "try again or stop it manually")}
        return {"ok": True, "msg": ("Plex stopped (forced after it ignored "
                                    "a normal close)" if forced else "Plex stopped")}

    @staticmethod
    def restart() -> dict:
        if SELFTEST:
            return {"ok": True, "msg": "[selftest] restart suppressed"}
        if not _plex_is_local():
            return _REMOTE_MSG
        from .rclone import RcloneManager
        stopped = PlexManager.stop(intent=False)
        if not stopped.get("ok"):
            return stopped
        if not RcloneManager.mount_healthy():
            return {"ok": False,
                    "msg": ("Media mount went unhealthy during the restart — "
                            "Plex was NOT restarted (protecting the library). "
                            "Recover the mount first, then start Plex.")}
        return PlexManager.start()

    # ── API ──
    @staticmethod
    def libraries(refresh: bool = False) -> list[dict]:
        """Library sections with item counts. Cached 30 s."""

        def _fetch() -> list[dict] | None:
            resp = _get("/library/sections")
            if not resp or not resp.get("body"):
                return None                 # failure, NOT "no libraries"
            try:
                root = ET.fromstring(resp["body"])
            except ET.ParseError:
                return None
            libs = []
            for child in root:
                try:
                    last_scanned = int(child.attrib.get("scannedAt", "0") or 0)
                except ValueError:
                    last_scanned = 0
                lib = {
                    "key": child.attrib.get("key", ""),
                    "title": child.attrib.get("title", ""),
                    "type": child.attrib.get("type", ""),
                    # None = unknown (count lookup failed) — never a fake 0
                    "count": child.attrib.get("count"),
                    # Real per-library data from the SAME /library/sections
                    # XML (no extra HTTP calls): storage locations, last
                    # scan time (ms epoch; 0 = never reported), scan policy.
                    #
                    # The folder rows are <Location path="..."/>, NOT
                    # <Directory>. Filtering on "Directory" made this list
                    # always empty — the Libraries page showed "no path
                    # reported by Plex" for every section, _mount_guard()
                    # never refused an add, and the scan guard had nothing to
                    # inspect. Verified against the live server 2026-10-22.
                    "paths": [loc.attrib.get("path", "")
                              for loc in child
                              if loc.tag == "Location" and loc.attrib.get("path")],
                    "last_scanned": last_scanned,
                    "scan_policy": child.attrib.get("scanPolicy", ""),
                    # Current agent/scanner/language — echoed back on any
                    # edit PUT, which expects the complete section config.
                    "agent": child.attrib.get("agent", ""),
                    "scanner": child.attrib.get("scanner", ""),
                    "language": child.attrib.get("language", ""),
                }
                cnt = _get(
                    f"/library/sections/{lib['key']}/all"
                    "?X-Plex-Container-Start=0&X-Plex-Container-Size=1")
                if cnt and cnt.get("body"):
                    try:
                        total = ET.fromstring(cnt["body"]).attrib.get("totalSize")
                        if total is not None:
                            lib["count"] = total
                    except ET.ParseError:
                        pass
                libs.append(lib)
            return libs

        # A failed fetch is never cached as "no libraries": keep serving the
        # last good list, and back off 10 s so a hung Plex isn't hammered.
        now = time.monotonic()
        if not refresh and now < PlexManager._libs_retry_at:
            return [dict(l) for l in PlexManager._libs_last_good]

        def _fetch_ok() -> list[dict]:
            v = _fetch()
            if v is None:
                raise _LookupFailed()
            return v
        try:
            if refresh:
                libs = _fetch_ok()
                PlexManager._cache.invalidate("libraries")
            else:
                libs = PlexManager._cache.get_or_set("libraries", 30.0, _fetch_ok)
        except _LookupFailed:
            PlexManager._libs_retry_at = now + 10.0
            return [dict(l) for l in PlexManager._libs_last_good]
        PlexManager._libs_last_good = list(libs)
        PlexManager._libs_retry_at = 0.0
        return list(libs)

    @staticmethod
    def _scan_guard(lib: dict | None) -> dict | None:
        """Refuse to scan a section that lives on a dead media mount.

        A scan against a mount whose listing fails reads the folders as EMPTY
        and removes those items. With Plex's auto-empty-trash on, that removal
        is permanent; even with it off it costs a re-add and new ratingKeys
        (watch history drops with the old record). Cheaper to wait for the
        mount than to re-import the library — so this guard is the same
        reasoning as _mount_guard, applied to scanning.
        """
        paths = [str(p) for p in ((lib or {}).get("paths") or []) if p]
        if not any(_on_media_mount(p) for p in paths):
            return None                     # local library — mount is irrelevant
        from .rclone import RcloneManager
        if RcloneManager.mount_healthy():
            return None
        return {"ok": False,
                "msg": ("Media mount is unhealthy — scan refused so Plex "
                        "cannot read the folders as empty and drop items. "
                        "Recover the mount (Restart Mount), then scan again.")}

    @staticmethod
    def scan_library(key: str, force: bool = False) -> dict:
        if not force:
            lib = next((l for l in PlexManager.libraries()
                        if str(l.get("key")) == str(key)), None)
            guarded = PlexManager._scan_guard(lib)
            if guarded:
                return guarded
        resp = _get(f"/library/sections/{key}/refresh")
        if resp is None or resp.get("status") == 0:
            return {"ok": False, "msg": "No token / unreachable"}
        if resp.get("status") in (200, 202):
            return {"ok": True, "msg": "Scan triggered"}
        return {"ok": False, "msg": f"HTTP {resp.get('status')}"}

    @staticmethod
    def scan_all(force: bool = False) -> dict:
        libs = PlexManager.libraries()
        ok = 0
        blocked = 0
        for lib in libs:
            res = PlexManager.scan_library(lib["key"], force=force)
            if res["ok"]:
                ok += 1
            elif "mount is unhealthy" in str(res.get("msg", "")):
                blocked += 1
        if blocked:
            return {"ok": False,
                    "msg": (f"Scanned {ok}/{len(libs)} libraries — {blocked} "
                            "skipped because the media mount is unhealthy")}
        return {"ok": ok == len(libs) and ok > 0,
                "msg": f"Scanned {ok}/{len(libs)} libraries"}

    # ── section management (add / edit / remove) ────────────────────────
    # All of these go through the OFFICIAL Plex HTTP API — the same channel
    # as scans — and never touch database files. Mutations are no-ops under
    # PLEXCTRL_SELFTEST, like every other lifecycle method.

    @staticmethod
    def agents_for_type(t: str) -> list[dict]:
        """Metadata agents Plex offers for a section type (recommended first)."""

        # Modern Plex agent identifiers per section type (stable since ~2020).
        # NOTE: `/library/agents` (the legacy discovery endpoint) returns 404 on
        # current Plex; `/system/agents` is the live listing. We prefer the
        # known identifier and only fall back to the listing if it is absent.
        _AGENT_ID = {
            "movie":  "tv.plex.agents.movie",
            "show":   "tv.plex.agents.series",
            "artist": "tv.plex.agents.music",
            "photo":  "tv.plex.agents.none",
        }

        def _fetch() -> list[dict]:
            spec = LIB_TYPES.get(t)
            if not spec:
                return []
            want = _AGENT_ID.get(t, "")
            resp = _get("/system/agents", timeout=6)
            if not resp or not resp.get("body"):
                return [{"id": want, "name": want}] if want else []
            try:
                root = ET.fromstring(resp["body"])
            except ET.ParseError:
                return [{"id": want, "name": want}] if want else []
            found = [{"id": a.attrib.get("identifier", ""),
                      "name": a.attrib.get("identifier", "")}
                     for a in root.iter("Agent")
                     if a.attrib.get("identifier") == want]
            return found or ([{"id": want, "name": want}] if want else [])

        return list(PlexManager._cache.get_or_set(f"agents:{t}", 600.0, _fetch))

    @staticmethod
    def _mount_guard(path: str) -> dict | None:
        """Refuse new library folders on the mount while it is unhealthy.

        Same spirit as start()/restart(): pointing a library at a dead mount
        produces an empty section and wasted metadata churn.
        """
        if _on_media_mount(path):
            from .rclone import RcloneManager
            if not RcloneManager.mount_healthy():
                return {"ok": False,
                        "msg": ("Media mount is unhealthy — refusing to add a "
                                "library folder under it. Recover the mount "
                                "first, then try again.")}
        return None

    @staticmethod
    def add_library(name: str, type_: str, path,
                    language: str = "en-US") -> dict:
        """*path* is one folder or a list of folders (all become locations)."""
        if SELFTEST:
            return {"ok": True, "msg": "[selftest] add_library suppressed"}
        name = str(name or "").strip()
        paths = path if isinstance(path, (list, tuple)) else [path]
        seen, plist = set(), []
        for p in (str(x or "").strip() for x in paths):
            if p and p.lower() not in seen:
                seen.add(p.lower())
                plist.append(p)
        path = plist[0] if plist else ""
        type_ = str(type_ or "").strip().lower()
        language = str(language or "").strip() or "en-US"
        if not name or not path:
            return {"ok": False, "msg": "Name and folder path are both required"}
        if type_ not in LIB_TYPES:
            return {"ok": False, "msg": f"Unknown library type '{type_}'"}
        for p in plist:
            guarded = PlexManager._mount_guard(p)
            if guarded:
                return guarded
        agents = PlexManager.agents_for_type(type_)
        agent = agents[0]["id"] if agents else ""
        if not agent:
            return {"ok": False,
                    "msg": "Plex did not report any metadata agent for this "
                           "type — create it in Plex Web instead"}
        q = urllib.parse.urlencode({
            "name": name, "type": type_, "agent": agent,
            "scanner": LIB_TYPES[type_][1], "language": language,
            "location": plist,              # repeated location= per folder
        }, doseq=True)
        resp = _request(f"/library/sections?{q}", method="POST")
        if not resp:
            return {"ok": False, "msg": "No response from Plex"}
        if resp.get("status") not in (200, 201):
            return {"ok": False,
                    "msg": f"Plex refused: {resp.get('error', resp['status'])}"}
        PlexManager._cache.invalidate("libraries")
        n = len(plist)
        return {"ok": True, "msg": f"Library '{name}' created"
                                    + (f" with {n} folders" if n > 1 else "")}

    @staticmethod
    def update_library(key: str, name: str | None = None,
                       add_paths: list[str] | None = None,
                       remove_paths: list[str] | None = None) -> dict:
        """Edit one section: rename and/or change its folders.

        The Plex API has no delta endpoints here — an edit PUT carries the
        COMPLETE replacement config (agent/scanner/language + full location
        list), so we fetch the section's current values and echo them back.
        """
        if SELFTEST:
            return {"ok": True, "msg": "[selftest] update_library suppressed"}
        key = str(key or "").strip()
        if not key:
            return {"ok": False, "msg": "Missing library key"}
        cur = next((l for l in PlexManager.libraries(refresh=True)
                    if l.get("key") == key), None)
        if cur is None:
            return {"ok": False, "msg": "Library no longer exists on the server"}

        locations = [p for p in cur.get("paths", []) if p]
        for p in (add_paths or []):
            p = str(p).strip()
            if not p:
                continue
            if p in locations:
                continue                      # idempotent re-add
            guarded = PlexManager._mount_guard(p)
            if guarded:
                return guarded
            locations.append(p)
        for p in (remove_paths or []):
            ps = str(p)
            if ps in locations:
                locations.remove(ps)
        if not locations:
            return {"ok": False,
                    "msg": "A library cannot have zero folders — remove the "
                           "whole library instead"}
        if len(set(locations)) != len(locations):
            return {"ok": False, "msg": "Duplicate folder paths in request"}

        params: dict[str, object] = {
            "agent": cur.get("agent", ""),
            "scanner": cur.get("scanner", ""),
            "language": cur.get("language", "") or "en-US",
        }
        new_name = str(name or "").strip()
        renamed = bool(new_name) and new_name != cur.get("title", "")
        if renamed:
            params["name"] = new_name
        qs = urllib.parse.urlencode(params)
        for loc in locations:
            qs += "&" + urllib.parse.urlencode({"location": loc})
        resp = _request(f"/library/sections/{urllib.parse.quote(key)}?{qs}",
                        method="PUT")
        if not resp:
            return {"ok": False, "msg": "No response from Plex"}
        if resp.get("status") != 200:
            return {"ok": False,
                    "msg": f"Plex refused: {resp.get('error', resp['status'])}"}
        PlexManager._cache.invalidate("libraries")
        parts = []
        if renamed:
            parts.append(f"renamed to '{new_name}'")
        if add_paths:
            parts.append(f"+{len(add_paths)} folder(s)")
        if remove_paths:
            parts.append(f"-{len(remove_paths)} folder(s)")
        return {"ok": True,
                "msg": f"Library updated ({', '.join(parts) or 'no changes'})"}

    # ── library-safety preferences ──────────────────────────────────────
    # A missing media file is a FILE problem; emptying the trash turns it
    # into a PERMANENT METADATA problem. Scans run against a network mount
    # can read a folder whose listing errored as empty, and with
    # autoEmptyTrash on, every one of those phantom removals is committed
    # for good. Turning it off costs nothing (a genuinely deleted file sits
    # in trash and is restored automatically if it reappears) and makes an
    # upstream blip harmless. See docs/DIST-README.md.

    # Preference ids read from /:/prefs. Anything not in this tuple is
    # ignored, so callers can never touch unrelated server settings.
    SAFETY_PREFS = ("autoEmptyTrash", "ScheduledLibraryUpdatesEnabled",
                    "FSEventLibraryUpdatesEnabled")

    @staticmethod
    def preferences() -> dict:
        """Current values of SAFETY_PREFS ("1"/"0"/None). Empty dict when the
        local API is unreachable or has no admin token."""
        resp = _get("/:/prefs", timeout=10)
        if not resp or resp.get("status") != 200 or not resp.get("body"):
            return {}
        out: dict[str, str | None] = {}
        try:
            for setting in ET.fromstring(resp["body"]).iter("Setting"):
                pid = setting.attrib.get("id")
                if pid in PlexManager.SAFETY_PREFS:
                    out[pid] = setting.attrib.get("value")
        except ET.ParseError:
            return {}
        return out

    @staticmethod
    def trash_risk() -> dict:
        """Report whether automatic trash emptying is exposing the library.

        {"known": bool, "auto_empty_trash": bool, "risky": bool}
        `known` is False whenever the state could not be read — callers must
        treat that as "do not claim it is safe", never as "safe"."""
        prefs = PlexManager.preferences()
        value = prefs.get("autoEmptyTrash")
        if value is None:
            return {"known": False, "auto_empty_trash": False, "risky": False}
        enabled = str(value).strip() == "1"
        return {"known": True, "auto_empty_trash": enabled, "risky": enabled}

    @staticmethod
    def protect_trash() -> dict:
        """Turn OFF `Empty trash automatically after every scan`.

        A deliberate user-facing safety action (the wizard and the Overview
        card both call it) and the ONLY preference this app ever writes. It
        is idempotent, reads the value back before reporting success, and
        never touches library content, media files, or any other setting."""
        if SELFTEST:
            return {"ok": True, "msg": "[selftest] protect_trash suppressed"}
        current = PlexManager.preferences()
        if not current:
            return {"ok": False,
                    "msg": "Could not read Plex preferences — is the local "
                           "API reachable and is Plex running?"}
        if "autoEmptyTrash" not in current:
            return {"ok": False,
                    "msg": "Plex did not report autoEmptyTrash — state unknown"}
        if str(current.get("autoEmptyTrash")) != "1":
            return {"ok": True, "msg": "Automatic trash emptying is already off"}
        resp = _request("/:/prefs?autoEmptyTrash=0", method="PUT")
        if not resp or resp.get("status") != 200:
            detail = (resp or {}).get("error") or (resp or {}).get("status")
            return {"ok": False, "msg": f"Plex refused the change: {detail}"}
        after = PlexManager.preferences().get("autoEmptyTrash")
        if str(after) != "0":
            return {"ok": False,
                    "msg": "Plex accepted the request but still reports "
                           f"autoEmptyTrash={after!r}"}
        return {"ok": True,
                "msg": "Automatic trash emptying turned off — removed items "
                       "now stay recoverable until you empty trash"}

    @staticmethod
    def remove_library(key: str) -> dict:
        if SELFTEST:
            return {"ok": True, "msg": "[selftest] remove_library suppressed"}
        key = str(key or "").strip()
        if not key:
            return {"ok": False, "msg": "Missing library key"}
        resp = _request(
            f"/library/sections/{urllib.parse.quote(key)}", method="DELETE")
        if not resp:
            return {"ok": False, "msg": "No response from Plex"}
        if resp.get("status") != 200:
            return {"ok": False,
                    "msg": f"Plex refused: {resp.get('error', resp['status'])}"}
        PlexManager._cache.invalidate("libraries")
        return {"ok": True, "msg": "Library removed (media files were NOT deleted)"}
