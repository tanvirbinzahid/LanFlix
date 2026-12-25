"""Settings persistence.

Single source of truth for both the GUI and start-rclone-mount.ps1 (which
reads the same JSON).  Writes are atomic (tmp file + os.replace) and always
go through save() — nothing else in the codebase touches settings.json.
"""
from __future__ import annotations

import json
import os
import re
import threading
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # install folder (holds app/)

# Where settings.json / mount-links.json / logs live. Windows: next to the app
# (unchanged). Linux: $LANFLIX_HOME, else $XDG_CONFIG_HOME/lanflix
# (~/.config/lanflix), so a git checkout or /opt install stays read-only.
if os.name == "nt":
    DATA_DIR = ROOT
else:
    DATA_DIR = Path(os.environ.get("LANFLIX_HOME")
                    or Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
                    / "lanflix")

# Self-tests redirect settings.json to a temp copy.  The redirect is honored
# ONLY when a selftest flag is also set, so a stray PLEXCTRL_SETTINGS left in
# the environment can never silently divert production reads/writes.
_SANDBOX = bool(os.environ.get("PLEXCTRL_SELFTEST")
                or os.environ.get("PLEXCTRL_NO_AUTOSTART"))
SETTINGS_FILE = (
    Path(os.environ["PLEXCTRL_SETTINGS"])
    if _SANDBOX and os.environ.get("PLEXCTRL_SETTINGS")
    else DATA_DIR / "settings.json"
)

DEFAULTS: dict = {
    # Polling / mount health
    "poll_interval": 2.5,
    "mount_ttl": 10,
    "mount_retries": 3,          # now actually used by RcloneManager.start()
    # rclone mount options (shared with start-rclone-mount.ps1)
    "dir_cache_time": "72h",     # legacy default; only used when settings.json is lost
    "vfs_cache_mode": "minimal",
    "vfs_cache_max_size": "10G",
    "vfs_cache_max_age": "24h",
    "bwlimit": "off",
    "buffer_size": "16M",
    # Parallel downloads per open file (rclone --vfs-read-chunk-streams, 8M
    # chunks): a slow or per-connection-capped server is read N chunks at a
    # time. "0" = rclone's classic single growing stream.
    "read_streams": "4",
    # Extra read-ahead on disk while a file is read (--vfs-read-ahead; only
    # with vfs_cache_mode full).
    "read_ahead": "256M",
    # Play-aware prefetch (lanflix watch): while Plex plays something, read this
    # much playing time ahead of the viewer into the cache; also warms the next
    # episode. Needs vfs_cache_mode full.
    "prefetch_ahead": "5m",
    # How hard rclone retries a failed request before reporting an error to
    # Plex. Higher = a blip is absorbed instead of surfacing as "file gone".
    "low_level_retries": 10,
    "retries": 5,
    # A source server that stops answering must not hang a read for long:
    # rclone's defaults (5 min idle x 10 low-level retries) let one stalled
    # read block for ~50 min while Plex queued more behind it - on 2026-12-11
    # the mount held 93,092 unanswered requests and every film froze.
    "io_timeout": "60s",          # no data for this long = retry/fail the read
    "conn_timeout": "15s",        # connecting to a source server
    # Behavior
    "close_to_tray": True,       # closing the window hides to tray instead of quitting
    "notifications": True,       # toast alerts on mount flap / action results
    "notify_mount": True,        # mount/rclone/cache events
    "notify_plex": True,         # Plex up/down events
    "auto_heal": True,           # auto-restart a crashed rclone mount (verified, rate-limited)
    # Turn off Plex's "Empty trash automatically after every scan" whenever the
    # app starts and sees it enabled. On a network mount a scan can read a
    # folder whose listing errored as empty; with auto-empty-trash on, every
    # phantom removal is committed permanently. Off costs nothing — a really
    # deleted file sits in trash and returns if it reappears. Set False to
    # leave the owner's Plex preferences alone.
    "plex_trash_guard": True,
    # Restart Plex when the process is alive but its local API has stopped
    # answering (seen 2026-10-22: ~17 h wedged, process "Responding", HTTP
    # refused, so the dashboard and every client reported Plex offline).
    "plex_watchdog": True,
    # Linux/Android headless watcher: keep Plex settings friendly to a library on
    # a network mount (scan every plex_scan_interval, no file-change scans, no
    # nightly deep analysis that downloads whole files). See plexhealth.py.
    "plex_tuning": True,
    "plex_scan_interval": "12h",
    # When a paused metadata/artwork refresh may run again (local hours, nobody
    # watching). A big refresh holds Plex's database for writes, and starting
    # playback is a write ("An error occurred loading items to play").
    # "any" = as soon as nobody is watching.
    "plex_heavy_hours": "1-7",
    # "on" = the artwork/metadata refresh keeps running while someone watches and
    # is paused only when Plex's database actually gets stuck ('busy database');
    # "off" = pause it whenever anyone watches (safest for playback, slowest).
    "refresh_while_watching": "on",
    # how many libraries the artwork/metadata refresh works on at once ("all" = every one)
    "refresh_parallel": "3",
    # films Plex marked missing although their files are on the mount (a scan ran while the
    # network was away): rescan their folders to bring them back (app/restore.py)
    "plex_restore": "on",
    # a library whose scan was missed or cut off is scanned by the watcher (Plex counts its
    # interval from its own start, so a daily restart left one chance a day; engine._scan_keeper)
    "plex_rescan": "on",
    # missing posters/backgrounds: "daily" = the watcher keeps the download running until
    # done and checks for new gaps once a day (app/artwork.py); "off" = only by hand
    "artwork_auto": "daily",
    # store posters/backgrounds at the size Plex shows them (JPEG q85) instead of the
    # multi-MB originals: ~3-5x less disk, mostly matters on a phone/SD card
    "artwork_compress": "on",
    "artwork_quality": "70",     # JPEG quality for compressed artwork (measured: q70 ~32% smaller than q85)
    # "full": posters 1000x1500 / backgrounds 1920x1080 / stills 1280x720;
    # "small": 680x1020 / 1280x720 / 960x540 (measured on the card: about half the space of full at q70)
    "artwork_size": "full",
    # Scheduled restart (see schedule.py): "off", "daily 06:00",
    # "weekly sun,wed 04:30" (several times: "daily 06:00,18:00").
    "restart_schedule": "off",
    "restart_what": "all",            # all = mount then Plex | plex | mount
    "restart_wait": "120",            # minutes to wait for viewers, then skip; "0" = don't wait
    # Linux only: mount with --allow-other so the 'plex' user can read it
    # (needs user_allow_other in /etc/fuse.conf). Ignored on Windows.
    "allow_other": False,
    # False = Plex is served by ANOTHER machine (e.g. moved to a Linux box or
    # phone): this install never starts, stops or restarts a local Plex, so a
    # second copy with the same server identity can't come up behind it.
    "plex_local": True,
    "first_run_done": False,     # welcome/setup screen shown until completeSetup() sets this
    # Detection overrides. These three are READ at call time by
    # rclone.detect_rclone() / plexm.detect_plex_exe() / plexm.plex_base_url()
    # via load().get(...), but were previously absent from DEFAULTS — and save()
    # drops any key not in DEFAULTS, so nothing could ever persist them. An
    # empty string means "keep auto-detecting", which is the behaviour of every
    # existing settings.json (they omit these keys entirely).
    "rclone_exe": "",            # explicit path to rclone.exe ("" = auto-detect)
    "plex_exe": "",              # explicit path to Plex Media Server.exe ("" = auto-detect)
    "plex_base_url": "",         # Plex API base ("" = http://127.0.0.1:32400)
    # Quick links on the Library page (user-managed shortcuts, edited in the GUI)
    "links": [
        {"name": "Plex Web", "url": "http://192.168.68.102:32400/web", "icon": "▶"},
        {"name": "Media Folder", "url": "M:\\PLEX\\media-mount", "icon": "📁"},
    ],
}

if os.name != "nt":                  # Linux defaults: no Windows paths
    DEFAULTS["links"] = [
        {"name": "Plex Web", "url": "http://127.0.0.1:32400/web", "icon": "▶"},
        {"name": "Media Folder", "url": str(Path.home() / "media-mount"), "icon": "📁"},
    ]

# Enumerated mount-option values — mirrors SettingsPage.qml's option lists.
# save() rejects anything else, so a hand-edited or corrupt settings.json can
# never smuggle extra rclone argv tokens through a saved value (the boot PS1
# re-splits values onto a raw command line).
_VALUE_ENUMS: dict[str, set[str]] = {
    "dir_cache_time": {"1h", "6h", "12h", "24h", "48h", "72h", "168h"},
    "vfs_cache_mode": {"off", "minimal", "writes", "full"},
    "buffer_size": {"8M", "16M", "32M", "64M", "128M", "256M"},
    "read_streams": {"0", "2", "4", "8"},
    "read_ahead": {"0", "64M", "128M", "256M", "512M", "1G"},
    "prefetch_ahead": {"off", "2m", "5m", "10m", "20m"},
    "bwlimit": {"off", "1M", "5M", "10M", "25M", "50M", "100M"},
    "plex_scan_interval": {"6h", "12h", "24h"},
    "io_timeout": {"30s", "60s", "2m", "5m"},
    "conn_timeout": {"10s", "15s", "30s", "60s"},
    "plex_heavy_hours": {"0-6", "1-7", "2-8", "3-9", "23-7", "any"},
    "refresh_while_watching": {"on", "off"},
    "refresh_parallel": {"1", "2", "3", "4", "all"},
    "plex_restore": {"on", "off"},
    "plex_rescan": {"on", "off"},
    "artwork_auto": {"daily", "off"},
    "artwork_compress": {"on", "off"},
    "artwork_quality": {"40", "50", "60", "65", "70", "75", "80", "85", "90"},
    "artwork_size": {"full", "small"},
    "restart_what": {"all", "plex", "mount"},
    "restart_wait": {"0", "30", "60", "120", "240"},
}
_RANGES: dict[str, tuple[float, float]] = {   # key -> (lo, hi) inclusive
    "poll_interval": (0.5, 10),
    "mount_ttl": (5, 60),
    "mount_retries": (1, 10),
    "low_level_retries": (1, 50),
    "retries": (0, 25),
}
_BOOL_KEYS = ("close_to_tray", "notifications", "notify_mount",
              "notify_plex", "auto_heal", "plex_trash_guard",
              "plex_watchdog", "first_run_done", "allow_other", "plex_local",
              "plex_tuning")

# Quick links: [{name, url, icon}] — urls may be http(s), a file:// url, a
# drive path (M:\...) or a UNC path (\\server\share). Everything else is
# rejected so a hand-edited settings.json can't smuggle exotic schemes.
_MAX_LINKS = 24
_LINK_URL_RE = re.compile(
    r"^(https?://\S+|file:///\S+|[a-zA-Z]:[\\/].+|\\\\.+)$")
if os.name != "nt":                  # Linux: absolute POSIX folders too
    _LINK_URL_RE = re.compile(r"^(https?://\S+|file:///\S+|/\S.*)$")


def _valid_links(value) -> bool:
    if not isinstance(value, list) or len(value) > _MAX_LINKS:
        return False
    for item in value:
        if not isinstance(item, dict):
            return False
        name = str(item.get("name", "")).strip()
        url = str(item.get("url", "")).strip()
        icon = str(item.get("icon", "🔗")).strip()
        if not 1 <= len(name) <= 60 or not 1 <= len(url) <= 500:
            return False
        if not _LINK_URL_RE.match(url):
            return False
        if len(icon) > 8:
            return False
    return True


# Cache size / age take any value in a sane range (not just the menu entries),
# e.g. "20G", "500M", "7d", "36h". Strict regexes keep them single plain rclone
# tokens, so the argv-safety guarantee above still holds.
_SIZE_RE = re.compile(r"^([1-9][0-9]{0,5})([MGT])$")
_AGE_RE = re.compile(r"^([1-9][0-9]{0,5})([mhdw])$")
_SIZE_MB = {"M": 1, "G": 1024, "T": 1024 * 1024}
_AGE_MIN = {"m": 1, "h": 60, "d": 1440, "w": 10080}
CACHE_SIZE_RANGE = ("100M", "10T")
CACHE_AGE_RANGE = ("5m", "365d")


def normalize_cache_size(value) -> str | None:
    """'20g' / '20GB' / ' 20 G ' -> '20G'; None when invalid or out of range."""
    v = str(value or "").strip().replace(" ", "").upper().removesuffix("B")
    m = _SIZE_RE.match(v)
    if not m:
        return None
    mb = int(m.group(1)) * _SIZE_MB[m.group(2)]
    return v if 100 <= mb <= 10 * 1024 * 1024 else None


def normalize_cache_age(value) -> str | None:
    """'7d' / '7 days' / '36H' -> '7d' / '36h'; None when invalid or out of range."""
    v = str(value or "").strip().lower().replace(" ", "")
    for long_, short in (("minutes", "m"), ("minute", "m"), ("min", "m"), ("hours", "h"),
                         ("hour", "h"), ("days", "d"), ("day", "d"), ("weeks", "w"), ("week", "w")):
        if v.endswith(long_):
            v = v[: -len(long_)] + short
            break
    m = _AGE_RE.match(v)
    if not m:
        return None
    mins = int(m.group(1)) * _AGE_MIN[m.group(2)]
    return v if 5 <= mins <= 365 * 1440 else None


def _valid_value(key, value) -> bool:
    if key == "links":
        return _valid_links(value)
    if key == "restart_schedule":
        from .schedule import normalize
        return isinstance(value, str) and normalize(value) == value
    if key == "vfs_cache_max_size":
        return normalize_cache_size(value) == str(value)
    if key == "vfs_cache_max_age":
        return normalize_cache_age(value) == str(value)
    if key in _VALUE_ENUMS:
        return str(value) in _VALUE_ENUMS[key]
    if key in _RANGES:
        lo, hi = _RANGES[key]
        try:
            num = float(value)
        except (TypeError, ValueError):
            return False
        return lo <= num <= hi
    if key in _BOOL_KEYS:
        return isinstance(value, bool)
    return True

_lock = threading.RLock()    # reentrant: save() reads via load() while held
_cache: dict | None = None


# ── caching presets ──────────────────────────────────────────────────────
# Every value comes from the SAME enumerations save() enforces, so applying a
# preset can never produce a config the validator (or the boot PS1) would
# reject.  bwlimit is deliberately NOT part of any preset — bandwidth caps are
# an ISP-business decision, orthogonal to caching strategy.
CACHE_PRESETS: dict[str, dict] = {
    "low_storage": {
        "label": "Low Storage",
        "blurb": "Minimal local caching.",
        "best_for": "Limited disk space · stable remote",
        "values": {
            "vfs_cache_mode": "minimal",
            "vfs_cache_max_size": "1G",
            "vfs_cache_max_age": "6h",
            "dir_cache_time": "6h",
            "buffer_size": "16M",
        },
    },
    "balanced": {
        "label": "Balanced",
        "blurb": "Moderate caching — the default for most users.",
        "best_for": "Everyday streaming · moderate disk use",
        "values": {
            "vfs_cache_mode": "minimal",
            "vfs_cache_max_size": "10G",
            "vfs_cache_max_age": "24h",
            "dir_cache_time": "24h",
            "buffer_size": "64M",
        },
    },
    "streaming": {
        "label": "Streaming Optimized",
        "blurb": "Aggressive full-file caching.",
        "best_for": "Large video files · seeking · unstable remote",
        "values": {
            "vfs_cache_mode": "full",
            "vfs_cache_max_size": "50G",
            "vfs_cache_max_age": "72h",
            "dir_cache_time": "168h",
            "buffer_size": "256M",
        },
    },
}

_PRESET_KEYS = ("vfs_cache_mode", "vfs_cache_max_size", "vfs_cache_max_age",
                "dir_cache_time", "buffer_size")


def preset_values(key: str) -> dict | None:
    """The raw rclone values a preset maps onto (None if unknown key)."""
    p = CACHE_PRESETS.get(key)
    return dict(p["values"]) if p else None


def match_preset(settings: dict | None = None) -> str | None:
    """Return the preset key whose values exactly match *settings*, else None
    (a customized config reports None — shown as 'Custom' in the UI)."""
    s = settings if settings is not None else load()
    for key, preset in CACHE_PRESETS.items():
        if all(str(s.get(k)) == str(v) for k, v in preset["values"].items()):
            return key
    return None


def parse_size(text: str) -> int | None:
    """'5G'/'300M'/'750K'/'1T' → bytes; None if unparseable (honest omission)."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([KMGT]?)\s*", str(text or ""))
    if not m:
        return None
    mult = {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4}[m.group(2).upper()]
    try:
        return int(float(m.group(1)) * mult)
    except ValueError:
        return None


_last_read_ok = True


def load(refresh: bool = False) -> dict:
    """Return current settings (defaults merged with on-disk overrides)."""
    global _cache
    with _lock:
        if _cache is not None and not refresh:
            return dict(_cache)
        data = dict(DEFAULTS)
        ok = True
        try:
            if SETTINGS_FILE.exists():
                disk = json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig"))
                if isinstance(disk, dict):
                    data.update(disk)
        except (ValueError, OSError):   # JSONDecodeError/UnicodeDecodeError
            ok = False  # fall back to defaults; never crash over settings
        # Do NOT cache a failed read: a transient lock (AV scan) would pin the
        # defaults for the whole session.
        _cache = data if ok else None
        global _last_read_ok
        _last_read_ok = ok
        return dict(data)


def save(update: dict) -> dict:
    """Merge *update* into settings and persist atomically. Returns new state.

    Values are validated against the same option sets the UI offers; invalid
    or hostile values are dropped rather than written.
    """
    global _cache
    with _lock:
        current = load()
        if not _last_read_ok:
            # The file exists but could not be read: writing now would replace
            # the user's real settings with defaults. Refuse; retry later.
            return dict(current)
        for k, v in update.items():
            if k not in DEFAULTS or not _valid_value(k, v):
                continue
            current[k] = bool(v) if k in _BOOL_KEYS else v
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)   # fresh Linux install
        tmp_fd, tmp_name = tempfile.mkstemp(
            dir=str(SETTINGS_FILE.parent), suffix=".tmp", prefix="settings-")
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
                json.dump(current, f, indent=2)
                f.flush()
                os.fsync(f.fileno())     # survive power loss between write and rename
            os.replace(tmp_name, SETTINGS_FILE)
        except BaseException:            # any failure must not strand a .tmp file
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        _cache = current
        return dict(current)


def get(key: str):
    return load().get(key, DEFAULTS.get(key))
