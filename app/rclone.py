"""Rclone mount lifecycle and health.

All start/stop methods are no-ops (reported as such) when PLEXCTRL_SELFTEST
is set, so the test harness can never touch the real mount.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import links
from .config import DATA_DIR, ROOT, load
from .util import (CREATE_NO_WINDOW, TTLCache, count_dir_entries,
                   is_reparse_point, processes_cmdline, processes_named,
                   run_ps, terminate_pids, wait_gone)

# Last-resort rclone location, returned when detection finds nothing.
# This must be a path that is correct FOR THE INSTALL, never a hardcoded path
# to the author's machine (it used to be one, which meant a clean machine got
# a bogus absolute path reported as the rclone location). A dist bundles
# rclone beside the app, so that is the only sensible last resort. When even
# that is absent the value is simply a path that does not exist — the honest
# "not found" signal. Callers must use version() != "unknown" (or
# rclone_available) rather than assume this path exists; build_mount_args()
# returns this as argv[0] and is guarded by _spawn_and_wait().
_RCLONE_FALLBACK = str(ROOT / "rclone" / "rclone.exe")
_rclone_cache = TTLCache()


def detect_rclone() -> str:
    """Resolve the rclone executable (release-plan §3), first hit wins:
    settings override `rclone_exe` → bundled <ROOT>/rclone/rclone.exe →
    PATH → known install locations. A candidate only counts if
    `rclone version` answers — a present-but-corrupt exe is NOT FOUND,
    never half-trusted. Cached 1 h. Selftest keeps the fallback constant
    (hermetic: no exe probing in the sandbox)."""
    if SELFTEST:
        return _RCLONE_FALLBACK

    def _verify(path: str) -> bool:
        try:
            r = subprocess.run([path, "version"], capture_output=True, text=True,
                               timeout=15, creationflags=CREATE_NO_WINDOW)
        except Exception:
            return False
        return r.returncode == 0 and "rclone" in (r.stdout or "")[:64].lower()

    def _find() -> str:
        override = str(load().get("rclone_exe", "") or "")
        if override and _verify(override):
            return override
        bundled = ROOT / "rclone" / "rclone.exe"
        if bundled.exists() and _verify(str(bundled)):
            return str(bundled)
        on_path = shutil.which("rclone")
        if on_path and _verify(on_path):
            return on_path
        for cand in (Path(os.environ.get("LOCALAPPDATA", ""))
                     / "Microsoft/WinGet/Links/rclone.exe",
                     Path("C:/Program Files/rclone/rclone.exe"),
                     Path("C:/ProgramData/chocolatey/bin/rclone.exe")):
            if cand.exists() and _verify(str(cand)):
                return str(cand)
        return _RCLONE_FALLBACK

    return str(_rclone_cache.get_or_set("rclone_exe", 3600.0, _find))
# Classic pairing — kept as fallback constants; the ACTIVE mount link from
# mount-links.json wins at call time (see current_remote/current_mount).
REMOTE = "DhakaFlixAll:"
MOUNT = ROOT.parent / "media-mount"   # Plex's expected path (sibling of the app dir)
RCLONE_LOG = DATA_DIR / "rclone-mount.log"        # == ROOT on Windows
CACHE_DIR = DATA_DIR / ".rclone-cache"
MOUNT_STOP_MARKER = DATA_DIR / "mount.user-stopped"

SELFTEST = bool(os.environ.get("PLEXCTRL_SELFTEST"))


def current_remote() -> str:
    """Remote of the active mount link (e.g. 'DhakaFlixAll:')."""
    return links.active_remote()


def current_mount() -> Path:
    """Local folder of the active mount link."""
    return Path(links.active_target())


# `name:` / `name:/sub` — ≥2 chars before the colon, so drive paths (M:\…)
# never match. Target: absolute Windows path (drive or UNC).
_REMOTE_TOK_RE = re.compile(r"^[A-Za-z0-9_\- .]{2,}:")
_TARGET_TOK_RE = (re.compile(r"^(?:[A-Za-z]:[\\/].+|\\\\.+)$") if os.name == "nt"
                  else re.compile(r"^/.+"))


def _fuse_unmount(mount: Path) -> bool:
    """Lazy-unmount a FUSE mount (Linux). True if nothing is mounted after."""
    from .posix import is_mounted
    if not is_mounted(mount):
        return True
    fm = shutil.which("fusermount3") or shutil.which("fusermount")
    cmd = [fm, "-uz", str(mount)] if fm else ["umount", "-l", str(mount)]
    try:
        subprocess.run(cmd, capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return not is_mounted(mount)


def fuse_conn_id(mount, mountinfo: str = "/proc/self/mountinfo") -> str | None:
    """The kernel's FUSE connection id for *mount* (the minor device number,
    the folder name under /sys/fs/fuse/connections). Read from mountinfo, so
    it never touches the mount itself - a jammed mount would hang a stat()."""
    target = os.path.normpath(os.path.abspath(str(mount)))
    try:
        with open(mountinfo, encoding="utf-8", errors="replace") as f:
            for line in f:
                p = line.split()
                if len(p) < 5:
                    continue
                mp = p[4].replace("\\040", " ").replace("\\011", "\t").replace("\\134", "\\")
                if mp == target and " - fuse" in line:
                    major, _, minor = p[2].partition(":")
                    return minor if major == "0" else None
    except OSError:
        pass
    return None


def fuse_waiting(mount) -> int | None:
    """Requests the kernel sent to rclone that it has not answered yet.
    A handful while streaming; thousands = rclone is jammed (every read on
    the mount then hangs, even though cached folder listings still work)."""
    cid = fuse_conn_id(mount)
    if cid is None:
        return None
    try:
        with open(f"/sys/fs/fuse/connections/{cid}/waiting", encoding="ascii") as f:
            return int(f.read().strip() or 0)
    except (OSError, ValueError):
        return None


def fuse_abort(mount) -> bool:
    """Abort a jammed FUSE connection: every process waiting on it gets an
    error at once instead of hanging forever (needs root). The mount is dead
    afterwards - remount right after."""
    cid = fuse_conn_id(mount)
    if cid is None:
        return False
    try:
        with open(f"/sys/fs/fuse/connections/{cid}/abort", "w", encoding="ascii") as f:
            f.write("1")
        return True
    except OSError:
        return False


def _clear_stale_posix(mount: Path) -> str | None:
    """Linux: a mount point left by a crashed rclone answers every access
    with "Transport endpoint is not connected"; lazy-unmount it. The empty
    folder is KEPT (FUSE mounts onto an existing folder)."""
    if not _fuse_unmount(mount):
        return f"A dead mount at {mount} could not be removed (fusermount -uz failed)"
    try:
        if mount.is_dir() and any(mount.iterdir()):
            return (f"Mount folder {mount} already contains files — refusing to "
                    f"mount over it. Point the link at an empty or new folder.")
    except OSError as e:
        return f"Cannot read {mount}: {e}"
    return None


def parse_mount_cmdline(cmd: str) -> dict | None:
    """Extract {remote, target} from an `rclone mount REMOTE TARGET …`
    command line (our launcher always passes them positionally right after
    the verb). None when the line isn't a readable mount."""
    toks = (cmd or "").split()
    if "mount" not in toks:
        return None
    rest = toks[toks.index("mount") + 1:]
    if not rest or not _REMOTE_TOK_RE.match(rest[0]):
        return None
    remote = rest[0]
    target = rest[1] if len(rest) > 1 and _TARGET_TOK_RE.match(rest[1]) else ""
    if not target:
        return None
    return {"remote": remote, "target": target}


def rclone_version_tuple() -> tuple[int, int]:
    """(1, 76) from `rclone version`; (0, 0) when unknown."""
    import re
    m = re.search(r"v(\d+)\.(\d+)", RcloneManager.version() or "")
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def read_tuning_args(s: dict, version: tuple[int, int]) -> list[str]:
    """Parallel chunk downloads + disk read-ahead (mirrored in start-rclone-mount.ps1).

    --vfs-read-chunk-streams needs rclone 1.64+; an older rclone would refuse
    the whole mount over an unknown flag, so it is left out there.
    --vfs-read-ahead only means something with the full disk cache."""
    out: list[str] = []
    streams = str(s.get("read_streams", "4"))
    if streams in ("2", "4", "8") and version >= (1, 64):
        out += ["--vfs-read-chunk-streams", streams, "--vfs-read-chunk-size", "8M"]
    ahead = str(s.get("read_ahead", "256M"))
    if ahead != "0" and str(s.get("vfs_cache_mode", "minimal")) == "full":
        out += ["--vfs-read-ahead", ahead]
    return out


def build_mount_args(settings: dict | None = None) -> list[str]:
    """rclone mount arguments derived from settings.json + the active link.

    Mirrored by start-rclone-mount.ps1 so boot-time and GUI-time mounts use
    identical options.
    """
    s = settings or load()
    args = [
        detect_rclone(), "mount", current_remote(), str(current_mount()),
        "--vfs-cache-mode", str(s.get("vfs_cache_mode", "minimal")),
        "--dir-cache-time", str(s.get("dir_cache_time", "72h")),
        "--vfs-cache-max-size", str(s.get("vfs_cache_max_size", "10G")),
        "--vfs-cache-max-age", str(s.get("vfs_cache_max_age", "24h")),
        "--no-check-certificate",
        # A network blip must never look like a deleted file. These two cost
        # a fraction of a second per call and stop transient 5xx/timeout
        # responses from surfacing as "file not found" to Plex during a scan
        # (that is what let a flaky upstream empty library entries).
        "--low-level-retries", str(int(s.get("low_level_retries", 10) or 10)),
        "--retries", str(int(s.get("retries", 5) or 0)),
        "--timeout", str(s.get("io_timeout", "60s")),
        "--contimeout", str(s.get("conn_timeout", "15s")),
        "--log-level", "INFO",
        "--log-file", str(RCLONE_LOG),
        "--cache-dir", str(CACHE_DIR),
        "--buffer-size", str(s.get("buffer_size", "16M")),
    ]
    args.extend(read_tuning_args(s, rclone_version_tuple()))
    if os.name != "nt" and (s.get("allow_other") or os.environ.get("LANFLIX_ALLOW_OTHER")):
        args.append("--allow-other")      # let the 'plex' user read the FUSE mount
    bw = str(s.get("bwlimit", "off"))
    if bw != "off":
        args.extend(["--bwlimit", bw])
    return args


class RcloneManager:
    _start_lock = threading.Lock()
    _cache = TTLCache()
    # Set when the user explicitly stops the mount; blocks the startup heal
    # and start()'s retry loop from resurrecting it behind their back.
    _stop_intent = threading.Event()

    @staticmethod
    def stopped_by_user() -> bool:
        """The mount was stopped on purpose - by THIS process (the event) or
        by another one: `lanflix unmount`, the dashboard (a marker file the
        watcher sees too, so it doesn't mount straight back up)."""
        return RcloneManager._stop_intent.is_set() or MOUNT_STOP_MARKER.exists()
    # At most one health probe in flight: count_dir_entries abandons its
    # thread on timeout, and without this cap a wedged mount leaks one
    # thread + directory handle per poll until remount.
    _probe_lock = threading.Lock()

    # ── state ──
    @staticmethod
    def processes() -> list[dict]:
        """Cheap image-name listing for status display only."""
        return processes_named("rclone.exe")

    @staticmethod
    def mount_processes() -> list[dict]:
        """Only OUR rclone MOUNT instances — command lines naming a remote
        from the mount-link registry (ANY link, active or not — so stopping
        still finds the previous link's mount right after a switch) plus the
        classic default, AND carrying `mount`. A user's unrelated
        `rclone copy` never matches. Safe kill targets."""
        bases = {REMOTE.split(":", 1)[0]}
        try:
            for l in links.load_links().get("links", []):
                base = str(l.get("remote", "")).split(":", 1)[0].strip()
                if base:
                    bases.add(base)
        except Exception:
            pass
        out: list[dict] = []
        seen: set[int] = set()
        for base in sorted(bases):
            for p in processes_cmdline("rclone.exe", (base, "mount")):
                if p["pid"] not in seen:
                    seen.add(p["pid"])
                    out.append(p)
        return out

    @staticmethod
    def live_mounts() -> list[dict]:
        """What is ACTUALLY mounted right now: every rclone process whose
        command line is a readable `mount REMOTE TARGET`, with pid + the
        parsed pair. TTL-cached at mount_ttl (one CIM query per interval —
        never per poll). This is ground truth, independent of the registry:
        a mount that predates a registry edit still shows up here."""
        if SELFTEST:
            return []

        def _get() -> list[dict]:
            out: list[dict] = []
            for p in processes_cmdline("rclone.exe", ("mount",)):
                m = parse_mount_cmdline(p.get("cmd", ""))
                if m:
                    out.append({"pid": p["pid"], **m})
            return out

        ttl = float(load().get("mount_ttl", 10))
        return list(RcloneManager._cache.get_or_set("live_mounts", ttl, _get))

    @staticmethod
    def is_running() -> bool:
        return len(RcloneManager.processes()) > 0

    @staticmethod
    def mount_healthy() -> bool:
        """Fast reparse-point probe + entry enumeration guarded by timeout,
        memoized for mount_ttl seconds. Probes the ACTIVE link's folder."""
        if not RcloneManager.is_running():
            return False
        mount = current_mount()
        if not is_reparse_point(mount):
            return False
        ttl = float(load().get("mount_ttl", 10))

        if RcloneManager.jammed():
            return False                   # listing would only add to the pile

        def _probe() -> bool:
            # A previous probe still wedged inside scandir ⇒ not healthy.
            if not RcloneManager._probe_lock.acquire(blocking=False):
                return False
            try:
                return count_dir_entries(mount, timeout=3.0) > 0
            finally:
                RcloneManager._probe_lock.release()

        return bool(RcloneManager._cache.get_or_set("mount_healthy", ttl, _probe))

    @staticmethod
    def jammed() -> bool:
        """Linux: rclone is alive but has stopped answering (see fuse_waiting)."""
        if os.name == "nt":
            return False
        from .health import JAM_WAITING
        w = fuse_waiting(current_mount())
        return w is not None and w >= JAM_WAITING

    @staticmethod
    def _replace_jammed() -> bool:
        """A jammed mount found at start: release everything stuck on it and
        clear it away, so start() mounts fresh instead of stacking a second
        rclone onto the frozen one. True if it did something."""
        if not RcloneManager.mount_processes() or not RcloneManager.jammed():
            return False
        mount = current_mount()
        fuse_abort(mount)
        terminate_pids([p["pid"] for p in RcloneManager.mount_processes()])
        _fuse_unmount(mount)
        wait_gone(lambda: RcloneManager.mount_processes(), timeout=15.0)
        RcloneManager._cache.invalidate()
        return True

    # ── lifecycle ──
    @staticmethod
    def _clear_stale_mountpoint():
        """Remove a dead mount point left behind by a killed/crashed rclone.

        Only runs when none of our rclone processes are alive, so a live
        mount can never be touched.  os.rmdir deletes an empty directory or a
        junction link itself (never recursing into its target); a populated
        plain directory is renamed aside instead — no bytes are ever deleted.
        """
        mount = current_mount()
        if RcloneManager.mount_processes():
            return None
        if os.name != "nt":
            return _clear_stale_posix(mount)
        if not mount.exists():
            return None
        try:
            os.rmdir(str(mount))        # empty dir or dead junction only
            return None
        except OSError:
            pass
        # A populated PLAIN folder is real data, not a dead mount: never
        # rename or touch it (it could be any folder a link points at).
        return (f"Mount folder {mount} already contains files — refusing to "
                f"mount over it. Point the link at an empty or new folder.")

    @staticmethod
    def _spawn_and_wait(timeout: int) -> dict:
        try:
            from .links import protected_reason
            why = protected_reason(str(current_mount()))
            if why:
                return {"ok": False, "msg": f"Refusing to mount: {why}"}
            refused = RcloneManager._clear_stale_mountpoint()
            if refused:
                return {"ok": False, "msg": refused}
            # Only the PARENT may exist: WinFsp refuses to mount onto an
            # existing folder ("mountpoint path already exists"). Recreating
            # the mountpoint here made every in-app start/auto-heal fail.
            if os.name == "nt":
                os.makedirs(str(current_mount().parent), exist_ok=True)
                subprocess.Popen(build_mount_args(), creationflags=CREATE_NO_WINDOW)
            else:
                # FUSE needs the (empty) folder to EXIST; own session so the
                # mount outlives the CLI/daemon that started it.
                os.makedirs(str(current_mount()), exist_ok=True)
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                subprocess.Popen(build_mount_args(), stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
        except Exception as e:
            return {"ok": False, "msg": f"Start failed: {e}"}
        waited = 0
        while waited < timeout:
            time.sleep(3)
            waited += 3
            RcloneManager._cache.invalidate()
            if not RcloneManager.is_running():
                return {"ok": False, "msg": "rclone died during mount (see rclone-mount.log)"}
            if RcloneManager.mount_healthy():
                return {"ok": True, "msg": f"Mounted in {waited}s"}
        return {"ok": False, "msg": f"Not ready after {timeout}s"}

    @staticmethod
    def start(timeout: int = 60) -> dict:
        if SELFTEST:
            return {"ok": True, "msg": "[selftest] start suppressed"}
        with RcloneManager._start_lock:
            RcloneManager._stop_intent.clear()   # explicit start overrides stop intent
            try:
                MOUNT_STOP_MARKER.unlink()
            except OSError:
                pass
            RcloneManager._cache.invalidate()
            replaced = RcloneManager._replace_jammed()
            if not replaced and RcloneManager.mount_healthy():
                return {"ok": True, "msg": "Already mounted"}
            retries = max(1, int(load().get("mount_retries", 3)))
            last = {"ok": False, "msg": "untried"}
            for attempt in range(1, retries + 1):
                if RcloneManager._stop_intent.is_set():
                    return {"ok": False, "msg": "Cancelled — mount was stopped"}
                result = RcloneManager._spawn_and_wait(timeout)
                if result["ok"]:
                    if replaced:
                        result = {**result, "msg": "replaced a stuck mount; " + str(result.get("msg", ""))}
                    return result
                last = result
                if attempt < retries:
                    time.sleep(min(10, 2 * attempt))     # short backoff
            return {**last, "msg": last["msg"] + f" ({retries} attempts)"}

    @staticmethod
    def stop():
        if SELFTEST:
            return
        RcloneManager._stop_intent.set()
        try:
            MOUNT_STOP_MARKER.parent.mkdir(parents=True, exist_ok=True)
            MOUNT_STOP_MARKER.write_text(f"{time.time():.0f}\n")
        except OSError:
            pass
        pids = [p["pid"] for p in RcloneManager.mount_processes()]
        terminate_pids(pids)
        if os.name != "nt":                 # leave no dead FUSE mount behind
            _fuse_unmount(current_mount())
        # Wait for the processes to actually leave the table; a dying rclone
        # otherwise makes the next start short-circuit on "Already mounted".
        wait_gone(lambda: RcloneManager.mount_processes(), timeout=15.0)
        RcloneManager._cache.invalidate()

    @staticmethod
    def restart(timeout: int = 60) -> dict:
        if SELFTEST:
            return {"ok": True, "msg": "[selftest] restart suppressed"}
        RcloneManager.stop()
        if RcloneManager.mount_processes():
            RcloneManager._stop_intent.clear()     # a restart is not a stop: let healing retry
            try:
                MOUNT_STOP_MARKER.unlink()
            except OSError:
                pass
            return {"ok": False, "msg": "rclone did not stop — remount aborted"}
        return RcloneManager.start(timeout=timeout)

    # ── info ──
    @staticmethod
    def version() -> str:
        def _get() -> str:
            try:
                r = subprocess.run([detect_rclone(), "version"], capture_output=True,
                                   text=True, timeout=15,
                                   creationflags=CREATE_NO_WINDOW)
                first = (r.stdout or "").splitlines()
                return first[0].strip() if first else "unknown"
            except Exception:
                return "unknown"
        return str(RcloneManager._cache.get_or_set("version", 3600.0, _get))

    @staticmethod
    def cache_time() -> str:
        script = (
            "$p = Get-Process rclone -ErrorAction SilentlyContinue | Select-Object -First 1;"
            "if (-not $p) { Write-Output 'N/A'; return };"
            "$cmd = (Get-CimInstance Win32_Process -Filter \"ProcessId=$($p.Id)\" "
            "-ErrorAction SilentlyContinue).CommandLine;"
            "if ($cmd -match '--dir-cache-time\\s+(\\S+)') { Write-Output $matches[1] } "
            "else { Write-Output 'default' };"
        )

        def _get():
            if os.name != "nt":
                procs = processes_cmdline("rclone", ("mount",))
                if not procs:
                    return "N/A"
                m = re.search(r"--dir-cache-time\s+(\S+)", procs[0]["cmd"])
                return m.group(1) if m else "default"
            out = run_ps(script, timeout=5)
            return (out or "").strip() or "N/A"

        return str(RcloneManager._cache.get_or_set("cache_time", 60.0, _get))

    @staticmethod
    def list_remotes() -> list[str]:
        """Configured remote NAMES (e.g. ['DhakaFlixAll']) via `rclone
        listremotes`. Names only — the config file itself (credentials) is
        never read by this app. Cached 60 s."""
        if SELFTEST:
            return []

        def _get() -> list[str]:
            try:
                r = subprocess.run([detect_rclone(), "listremotes"], capture_output=True,
                                   text=True, timeout=15,
                                   creationflags=CREATE_NO_WINDOW)
                if r.returncode != 0:
                    return []
                return [ln.strip().rstrip(":")
                        for ln in (r.stdout or "").splitlines()
                        if ln.strip()]
            except Exception:
                return []

        return list(RcloneManager._cache.get_or_set("remotes", 60.0, _get))


# Keys safe to surface in the UI. `rclone config show` dumps EVERYTHING for a
# remote (including obscured passwords/tokens for some backends) — this
# whitelist is applied while parsing so credential values are never kept,
# never logged, never displayed. The app still never opens rclone.conf itself.
_REMOTE_INFO_KEYS = ("type", "url", "host", "vendor", "port", "user", "explicit_tls",
                     # union/combine members and an alias's target: remote
                     # references only (a value holding a password is dropped)
                     "upstreams", "remote")


def remote_info() -> list[dict]:
    """One {name, type?, url?, host?, vendor?} per configured remote — the
    SOURCES the user's mount links point at (e.g. an http remote's endpoint
    URL). Parsed from `rclone config show` through a strict non-secret
    whitelist; anything not whitelisted is dropped at parse time. Cached
    60 s. Selftest returns [] (hermetic)."""
    if SELFTEST:
        return []

    def _get() -> list[dict]:
        try:
            r = subprocess.run([detect_rclone(), "config", "show"],
                               capture_output=True, text=True, timeout=15,
                               creationflags=CREATE_NO_WINDOW)
        except Exception:
            return []
        if r.returncode != 0:
            return []
        out: list[dict] = []
        cur: dict | None = None
        for ln in (r.stdout or "").splitlines():
            ln = ln.strip()
            if ln.startswith("[") and ln.endswith("]"):
                cur = {"name": ln[1:-1]}
                out.append(cur)
                continue
            if cur is None or "=" not in ln:
                continue
            k, _, v = ln.partition("=")
            k = k.strip().lower()
            if k in _REMOTE_INFO_KEYS:
                v = v.strip()
                if k in ("upstreams", "remote") and re.search(r"pass|token|key=", v, re.I):
                    continue                  # inline connection string with a secret
                cur[k] = v
        return [d for d in out if d.get("type") or d.get("url")]

    return list(RcloneManager._cache.get_or_set("remote_info", 60.0, _get))
