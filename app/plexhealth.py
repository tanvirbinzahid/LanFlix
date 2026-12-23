"""Plex health intelligence: how fast Plex really answers, what it is busy
with, why it crashed, and which server settings hurt a library that lives on
a network mount. Used by the engine (auto-heal) and the CLI (doctor, plex
tune / refresh). Pure helpers + small JSON/marker files; no threads here.

Why latency and not just "is it up": on 2026-12-07 Plex answered /identity in
2 ms while the home screen took 9 s — an hourly full rescan of a 25k-item
network library held the database the whole time. Up/down checks can't see
that, and restarting a busy Plex only throws its work away.
"""
from __future__ import annotations

import json
import os
import re
import time
import xml.etree.ElementTree as ET  # input is only the LOCAL Plex API (as in plexm.py); expat
#                                    doesn't resolve external entities

from .config import DATA_DIR

STOP_MARKER = DATA_DIR / "plex.user-stopped"
REFRESH_MARKER = DATA_DIR / "plex-refresh.json"
TUNE_STATE = DATA_DIR / "plex-tuning.json"   # {"set": what LANflix wrote, "user": what the user chose}

# Latency classes for a cheap database-backed request (/library/sections).
FAST_MS = 1500
STALLED_MS = 10000

# Activity types that mean "Plex is downloading/updating metadata (artwork)".
METADATA_TYPES = ("library.update.item.metadata", "library.refresh.items",
                  "provider.subscriptions.process")
SCAN_TYPES = ("library.update.section",)


# ── user-stop marker ─────────────────────────────────────────────────────
def mark_user_stop(stopped: bool) -> None:
    """A person stopped Plex on purpose: crash recovery must leave it down."""
    try:
        if stopped:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            STOP_MARKER.write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
        elif STOP_MARKER.exists():
            STOP_MARKER.unlink()
    except OSError:
        pass


def user_stopped() -> bool:
    return STOP_MARKER.exists()


# ── probes ───────────────────────────────────────────────────────────────
def probe() -> dict:
    """{'alive', 'identity_ms', 'db_ms', 'error'}: /identity needs no database
    (answers even while a scan holds it); /library/sections is a small
    database read, so its latency is what a person browsing feels."""
    from .plexm import _get
    res = {"alive": False, "identity_ms": None, "db_ms": None, "error": ""}
    t0 = time.monotonic()
    r = _get("/identity", timeout=5)
    if r and r.get("error") == "no token":
        res["alive"] = None                 # can't tell (no admin token) — never "down"
        res["error"] = "no token"
        return res
    if not r or r.get("status") != 200:
        res["error"] = (r or {}).get("error", "no response") if r else "no response"
        return res
    res["alive"] = True
    res["identity_ms"] = int((time.monotonic() - t0) * 1000)
    t0 = time.monotonic()
    r = _get("/library/sections", timeout=int(STALLED_MS / 1000) + 10)
    ms = int((time.monotonic() - t0) * 1000)
    if r and r.get("status") == 200:
        res["db_ms"] = ms
    elif r and r.get("status") in (401, 403):
        res["alive"] = None                 # token problem, not a slow server
        res["error"] = "unauthorized"
    else:
        res["db_ms"] = None
        res["error"] = (r or {}).get("error", "database request failed")
    return res


def classify(sample: dict) -> str:
    """unknown | down | stalled | busy | fast"""
    if sample.get("alive") is None:
        return "unknown"
    if not sample.get("alive"):
        return "down"
    ms = sample.get("db_ms")
    if ms is None or ms >= STALLED_MS:
        return "stalled"
    return "busy" if ms >= FAST_MS else "fast"


def parse_activities(xml_text: str) -> list[dict]:
    out = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out
    for a in root.iter("Activity"):
        ctx = a.find("Context")
        try:
            prog = int(a.attrib.get("progress", "-1"))
        except ValueError:
            prog = -1
        out.append({"uuid": a.attrib.get("uuid", ""), "type": a.attrib.get("type", ""),
                    "title": a.attrib.get("title", ""), "subtitle": a.attrib.get("subtitle", ""),
                    "progress": prog,
                    "section": ctx.attrib.get("librarySectionID") if ctx is not None else None})
    return out


def activities() -> list[dict] | None:
    """Running Plex background work; None when it can't be read."""
    from .plexm import _get
    r = _get("/activities", timeout=8)
    if not r or r.get("status") != 200 or not r.get("body"):
        return None
    return parse_activities(r["body"])


def summarize(acts: list[dict] | None) -> str:
    """'Scanning TV SERIES, Updating Metadata ×2' (what Plex is busy with)."""
    if not acts:
        return "nothing running"
    counts: dict[str, int] = {}
    for a in acts:
        counts[a["title"] or a["type"]] = counts.get(a["title"] or a["type"], 0) + 1
    return ", ".join(t if n == 1 else f"{t} ×{n}" for t, n in counts.items())


def metadata_active(acts: list[dict] | None) -> bool:
    return bool(acts) and any(a["type"] in METADATA_TYPES or a["title"] == "Updating Metadata"
                              for a in acts)


# ── can Plex still WRITE? ────────────────────────────────────────────────
# Starting playback creates a play queue and every few seconds saves progress:
# both are database WRITES. A big metadata refresh / scan can hold the write
# lock so long that Plex gives up after 10 s and logs this line; the client then
# shows "An error occurred loading items to play" (seen live 2026-12-06: play
# queue creation timed out at 40 s 3/3, 0.03 s once the refresh was cancelled).
# Reads stay fast meanwhile, so the latency probe can't see it.
_WRITE_BLOCKED = re.compile(rb"Waited over \d+ seconds for a busy database")


class LogTail:
    """New bytes of Plex's log since the previous call (rotation-safe). The
    first call only positions at the end: old lines are history, not news."""

    def __init__(self, path=None, max_bytes: int = 1 << 20):
        self.path, self.max_bytes = path, max_bytes
        self.pos: int | None = None
        self.ino = None

    def _path(self):
        if self.path:
            return self.path
        from .plexm import PLEX_LOG
        return PLEX_LOG

    def read_new(self) -> bytes:
        try:
            p = self._path()
            stt = os.stat(p)
            with open(p, "rb") as f:
                if self.pos is None:
                    self.pos, self.ino = stt.st_size, stt.st_ino
                    return b""
                if stt.st_ino != self.ino or stt.st_size < self.pos:   # rotated / truncated
                    self.pos, self.ino = 0, stt.st_ino
                start = max(self.pos, stt.st_size - self.max_bytes)
                f.seek(start)
                data = f.read(stt.st_size - start)
                self.pos = start + len(data)
                return data
        except OSError:
            return b""


def count_write_blocked(data: bytes) -> int:
    return len(_WRITE_BLOCKED.findall(data))


# A person starting or watching something: play queue, playback decision, progress report.
_PLAY_TRY = re.compile(rb"Request: \[[^\n]*?\)\] (?:POST /playQueues|(?:GET|POST) /:/timeline"
                       rb"|GET /video/:/transcode/universal/(?:decision|start))")


def count_play_attempts(data: bytes) -> int:
    return len(_PLAY_TRY.findall(data))


_LOG_TS = re.compile(rb"^(\w{3} \d\d, \d{4} \d\d:\d\d:\d\d)")


def recent_write_blocked(data: bytes, minutes: float = 15, now: float | None = None) -> int:
    """'busy database' lines from the last `minutes` (Plex logs local time)."""
    now = time.time() if now is None else now
    n = 0
    for ln in data.splitlines():
        if not _WRITE_BLOCKED.search(ln):
            continue
        m = _LOG_TS.match(ln)
        try:
            t = time.mktime(time.strptime(m.group(1).decode(), "%b %d, %Y %H:%M:%S")) if m else None
        except ValueError:
            t = None
        if t is not None and now - t <= minutes * 60:
            n += 1
    return n


def sessions() -> int | None:
    """How many people are playing something right now (None = unknown)."""
    from .plexm import _get
    r = _get("/status/sessions", timeout=8)
    if not r or r.get("status") != 200 or not r.get("body"):
        return None
    try:
        return int(ET.fromstring(r["body"]).attrib.get("size", "0"))
    except (ET.ParseError, ValueError):
        return None


def cancel_refresh() -> dict:
    """Stop running library refreshes/scans (Plex's own 'cancel' action;
    individual activities refuse DELETE with 400)."""
    from .plexm import _request
    r = _request("/library/sections/all/refresh", "DELETE", timeout=20)
    ok = bool(r) and r.get("status") in (200, 204)
    return {"ok": ok, "msg": "cancelled" if ok else f"cancel refused: {(r or {}).get('error', 'no answer')}"}


def background_work(acts: list[dict] | None) -> bool:
    return bool(acts) and any(a["type"] in METADATA_TYPES or a["type"] in SCAN_TYPES
                              or a["title"] == "Updating Metadata" for a in acts)


def in_heavy_hours(spec: str, hour: int) -> bool:
    """'1-7' = 01:00-06:59; '23-7' wraps midnight; 'any' = always."""
    if spec == "any":
        return True
    try:
        a, b = (int(x) for x in str(spec).split("-"))
    except ValueError:
        a, b = 1, 7
    return a <= hour < b if a < b else (hour >= a or hour < b)


# ── why did it die ───────────────────────────────────────────────────────
_CAUSE_RE = re.compile(r"(ERROR|CRITICAL|FATAL|Exception|readonly database|"
                       r"database disk image is malformed|Database corruption|"
                       r"No space left|Permission denied|Address already in use)", re.I)


def crash_cause(log_path=None, max_bytes: int = 65536) -> str:
    """Last error-looking line of Plex's own log (trimmed), or ''."""
    from .plexm import PLEX_LOG
    path = log_path or PLEX_LOG
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - max_bytes))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for ln in reversed(lines):
        if _CAUSE_RE.search(ln) and "EventSourceClient" not in ln and "QueryParser" not in ln:
            ln = re.sub(r"^\w{3} \d\d, \d{4} [\d:.]+ \[\d+\] ", "", ln.strip())
            return ln[:160]
    return ""


# ── plays refused because video conversion is off ───────────────────────
# With TranscoderCanOnlyRemuxVideo=1 Plex refuses anything that would need the
# video re-encoded. The commonest cause (seen 2026-12-08, "Baby (2015)" in Plex
# Web): picture subtitles (PGS/VobSub) chosen automatically - a browser can't
# overlay them, so Plex would have to burn them into the video. Storing
# "subtitles off" for that item makes the same play a cheap copy. Plex logs the
# decision only with debug logging (its default; see tuning_targets).
_REFUSED = re.compile(rb"Reached Decision id=(\d+) codes=\(General=2000,[^\n]*?"
                      rb"maximum simultaneous video transcodes")
IMAGE_SUBS = {"pgs", "hdmv_pgs_subtitle", "vobsub", "dvd_subtitle", "dvb_subtitle", "dvbsub"}


def refused_plays(data: bytes) -> list[str]:
    """ratingKeys of plays Plex refused for lack of video conversion (in order, unique)."""
    out: list[str] = []
    for m in _REFUSED.finditer(data):
        k = m.group(1).decode()
        if k not in out:
            out.append(k)
    return out


PLAYS_EVERYWHERE = ("h264",)        # browsers, phones, TVs all decode it


def parse_item(xml_text: str) -> dict:
    """Title, part id, the auto-selected subtitle and the video format of an item."""
    info = {"title": "", "part": None, "sub_codec": None, "vcodec": "", "height": "", "alts": []}
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return info
    v = root.find("Video")
    if v is None:
        return info
    t, y = v.attrib.get("title", ""), v.attrib.get("year", "")
    if v.attrib.get("grandparentTitle"):
        t = f"{v.attrib['grandparentTitle']} - {t}"
    info["title"] = f"{t} ({y})" if y else t
    # other copies (versions) of the item that every player takes as-is
    for m in v.findall("Media")[1:]:
        if m.attrib.get("videoCodec", "").lower() in PLAYS_EVERYWHERE:
            res = m.attrib.get("videoResolution", "")
            info["alts"].append(f"{res}p {m.attrib['videoCodec']}" if res.isdigit() else
                                f"{res or '?'} {m.attrib['videoCodec']}")
    part = v.find("Media/Part")
    if part is None:
        return info
    info["part"] = part.attrib.get("id")
    for s in part.iter("Stream"):
        st, codec = s.attrib.get("streamType"), s.attrib.get("codec", "")
        if st == "1" and not info["vcodec"]:
            info["vcodec"], info["height"] = codec, s.attrib.get("height", "")
        if st == "3" and s.attrib.get("selected") == "1":
            info["sub_codec"] = codec
    return info


def fix_refused_play(key: str) -> dict:
    """Turn off auto-selected picture subtitles for this item. Returns
    {'title', 'fixed', 'why'}: why = 'subs:<codec>' or 'video:<codec> <h>p'."""
    from .plexm import _get, _request
    r = _get(f"/library/metadata/{key}", timeout=10)
    if not r or r.get("status") != 200:
        return {"title": f"item {key}", "fixed": False, "why": "unknown"}
    i = parse_item(r.get("body", ""))
    if i["sub_codec"] in IMAGE_SUBS and i["part"]:
        p = _request(f"/library/parts/{i['part']}?subtitleStreamID=0&allParts=1", "PUT", timeout=15)
        return {"title": i["title"], "fixed": bool(p and p.get("status") == 200),
                "why": f"subs:{i['sub_codec']}"}
    r = {"title": i["title"], "fixed": False, "why": f"video:{i['vcodec']} {i['height']}p"}
    if i["alts"]:
        r["alts"] = i["alts"]
    return r


def refused_message(r: dict) -> str:
    if r["why"].startswith("subs:"):
        codec = r["why"][5:].upper()
        if r["fixed"]:
            return (f"{r['title']} was refused: its {codec} picture subtitles would need the video "
                    "converted (off on this phone). Switched its subtitles off - press play again; "
                    "pick a text subtitle (SRT) if you need one")
        return f"{r['title']} was refused ({codec} picture subtitles) and switching them off failed"
    msg = (f"{r['title']} was refused: the player can't take its video ({r['why'][6:]}) as-is and "
           "video conversion is off")
    if r.get("alts"):
        first = r["alts"][0]
        return (f"{msg} - it has another copy every player takes ({', '.join(r['alts'])}): in Plex "
                f"open the film, '...' → Play Version → {first.split()[0]}")
    return f"{msg} - play it in an app that supports it (Plex app instead of a browser), or another copy"


# ── tuning for libraries on a network mount ──────────────────────────────
def tuning_targets(scan_interval_s: int) -> dict[str, str]:
    """Plex settings that make a network-mounted library behave.

    ScheduledLibraryUpdateInterval  a full scan of a big remote library takes
        hours; hourly scans overlap and hold the database (pages took 9 s).
    FSEventLibrary*                 file-change notifications don't exist on
        an rclone mount; enabling them only adds partial scans.
    ButlerTaskDeepMediaAnalysis     reads WHOLE files over the network every
        night (downloads entire movies, churns the stream cache).
    ButlerTaskRefreshLibraries      another full rescan every night (default off).
    ScannerLowPriority              scans yield to playback/browsing.
    logDebug                        Plex's default; its playback decisions are
        only logged with it, and LANflix reads them to fix refused plays.
    """
    return {"ScheduledLibraryUpdateInterval": str(int(scan_interval_s)),
            "FSEventLibraryUpdatesEnabled": "0",
            "FSEventLibraryPartialScanEnabled": "0",
            "ButlerTaskDeepMediaAnalysis": "0",
            "ButlerTaskRefreshLibraries": "0",
            "ScannerLowPriority": "1",
            "logDebug": "1"}


def read_prefs(ids) -> dict[str, dict]:
    """{id: {'value', 'enum'}} for the given preference ids (others ignored)."""
    from .plexm import _get
    r = _get("/:/prefs", timeout=10)
    if not r or r.get("status") != 200 or not r.get("body"):
        return {}
    out = {}
    try:
        for s in ET.fromstring(r["body"]).iter("Setting"):
            pid = s.attrib.get("id")
            if pid in ids:
                enum = s.attrib.get("enumValues", "")
                out[pid] = {"value": s.attrib.get("value"),
                            "enum": [e.split(":", 1)[0] for e in enum.split("|")] if enum else []}
    except ET.ParseError:
        return {}
    return out


def tuning_plan(current: dict[str, dict], targets: dict[str, str]) -> dict[str, str]:
    """Only settings this Plex knows, whose value differs, and (for menus)
    whose target is one of the allowed values."""
    plan = {}
    for k, want in targets.items():
        cur = current.get(k)
        if cur is None or str(cur.get("value")) == want:
            continue
        if cur.get("enum") and want not in cur["enum"]:
            continue
        plan[k] = want
    return plan


def _tune_state() -> dict:
    try:
        d = json.loads(TUNE_STATE.read_text(encoding="utf-8"))
        return {"set": dict(d.get("set") or {}), "user": dict(d.get("user") or {})}
    except (OSError, ValueError, AttributeError):
        return {"set": {}, "user": {}}


def _save_tune_state(d: dict) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = TUNE_STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(d), encoding="utf-8")
        os.replace(tmp, TUNE_STATE)
    except OSError:
        pass


def user_owned(cur: dict[str, dict], targets: dict[str, str], state: dict) -> dict[str, str]:
    """Settings the user changed in Plex after LANflix tuned them: the value
    differs from what LANflix wrote. Those are the user's from then on - the
    watcher never writes them again (2026-12-15: it put the scan interval the
    user had set to 1 h back to 12 h). Returns the NEW ones {id: user value}."""
    new = {}
    for k in targets:
        now = (cur.get(k) or {}).get("value")
        wrote = state["set"].get(k)
        if now is None or k in state["user"]:
            continue
        if wrote is not None and str(now) != str(wrote):
            new[k] = str(now)
    return new


def apply_tuning(targets: dict[str, str], respect_user: bool = True) -> dict:
    """Write the differing tuning settings, read them back. Never touches
    anything outside tuning_targets(), and (respect_user) never a setting the
    user changed in Plex after LANflix tuned it. `lanflix plex tune --apply`
    passes respect_user=False: an explicit request takes the settings back."""
    import urllib.parse

    from .plexm import _request
    cur = read_prefs(set(targets))
    if not cur:
        return {"ok": False, "msg": "could not read Plex preferences", "changed": {}}
    state = _tune_state()
    kept = {}
    if respect_user:
        kept = user_owned(cur, targets, state)
        state["user"].update(kept)
        # Each setting is tuned AT MOST ONCE, ever (user, 2026-12-16: "why are these changes not
        # respected and undone every time"). After that it belongs to the user, whatever its value.
        targets = {k: v for k, v in targets.items() if k not in state["user"] and k not in state["set"]}
    else:
        for k in targets:
            state["user"].pop(k, None)
    for k, v in targets.items():                 # already at the tuned value: counts as tuned once
        if str((cur.get(k) or {}).get("value")) == v:
            state["set"][k] = v
    plan = tuning_plan(cur, targets)
    note = ("; kept your own Plex setting" + ("s " if len(kept) > 1 else " ")
            + ", ".join(f"{k}={v}" for k, v in kept.items())) if kept else ""
    if not plan:
        _save_tune_state(state)
        return {"ok": True, "msg": "already tuned" + note, "changed": {}, "kept": kept}
    r = _request("/:/prefs?" + urllib.parse.urlencode(plan), method="PUT")
    if not r or r.get("status") != 200:
        return {"ok": False, "msg": f"Plex refused: {(r or {}).get('error', '?')}", "changed": {}}
    after = read_prefs(set(plan))
    done = {k: f"{cur[k]['value']} -> {v}" for k, v in plan.items()
            if str((after.get(k) or {}).get("value")) == v}
    for k in done:
        state["set"][k] = plan[k]
    _save_tune_state(state)
    missed = sorted(set(plan) - set(done))
    return {"ok": not missed, "changed": done, "kept": kept,
            "msg": ("tuned: " + ", ".join(f"{k} {v}" for k, v in done.items())
                    + (f"; NOT applied: {', '.join(missed)}" if missed else "") + note)}


def libraries_on_mount() -> bool:
    from .plexm import PlexManager, _on_media_mount
    return any(_on_media_mount(p) for lb in PlexManager.libraries() for p in lb.get("paths", []))


# ── metadata refresh that survives restarts ──────────────────────────────
def refresh_marker() -> dict | None:
    try:
        return json.loads(REFRESH_MARKER.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_refresh_marker(m: dict | None) -> None:
    try:
        if m is None:
            if REFRESH_MARKER.exists():
                REFRESH_MARKER.unlink()
            return
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = REFRESH_MARKER.with_suffix(".tmp")
        tmp.write_text(json.dumps(m), encoding="utf-8")
        os.replace(tmp, REFRESH_MARKER)
    except OSError:
        pass


def issue_refresh(sections: list[str], force: bool) -> dict:
    from .plexm import _get
    ok = []
    for k in sections:
        r = _get(f"/library/sections/{k}/refresh" + ("?force=1" if force else ""), timeout=15)
        if r and r.get("status") in (200, 202):
            ok.append(k)
    return {"ok": len(ok) == len(sections) and bool(ok), "sections": ok,
            "msg": f"refresh{' (all metadata)' if force else ''} started for {len(ok)}/{len(sections)} libraries"}


def refresh_items(ids) -> int:
    """Re-fetch metadata for single items (matcher jobs stopped as hung)."""
    from .plexm import _request
    n = 0
    for i in ids:
        r = _request(f"/library/metadata/{int(i)}/refresh", method="PUT")
        n += bool(r and r.get("status") in (200, 202))
    return n


def parallel() -> int:
    """How many libraries the refresh works on at once (setting refresh_parallel)."""
    from .config import load
    v = str(load().get("refresh_parallel", "3"))
    return 10**6 if v == "all" else max(1, int(v) if v.isdigit() else 3)


def batch(m: dict) -> list[str]:
    """The libraries running now: the first refresh_parallel of marker["sections"]."""
    return [str(k) for k in m.get("sections", [])][:parallel()]


def start_metadata_refresh(sections: list[str], names: dict | None = None) -> dict:
    """Refresh all metadata (re-fetch artwork) a FEW LIBRARIES AT A TIME
    (refresh_parallel, default 3) and remember it, so the engine re-issues it
    if Plex restarts before it finishes.

    Not all at once because a pause (someone watching, busy database) cancels
    the work and Plex can't resume it: re-issuing all libraries restarted the
    first ones every time and the last ones were never reached (2026-12-15).
    Now a pause only repeats the running set; marker["sections"][:n] are
    running, the rest wait, finished ones move to marker["done"]."""
    names = names or {}
    ok, rest = [], []
    for k in (str(x) for x in sections):
        if len(ok) >= parallel():
            rest.append(k)
        elif issue_refresh([k], force=True)["sections"]:
            ok.append(k)                     # a library Plex refuses (gone) is dropped
    if not ok:
        return {"ok": False, "sections": [], "msg": "refresh could not be started for any library"}
    todo = ok + rest
    now = time.time()
    save_refresh_marker({"sections": todo, "done": [], "names": names, "requested": now, "issued": now,
                         "quiet_since": None, "resumes": 0})
    m = {"names": names}
    return {"ok": True, "sections": ok,
            "msg": (f"refresh (all metadata) started for {len(todo)} libraries, {len(ok)} at a time"
                    f" (now: {', '.join(library_name(m, k) for k in ok)})")}


def library_name(m: dict, key: str) -> str:
    return (m.get("names") or {}).get(str(key)) or f"library {key}"


def batch_names(m: dict, keys=None) -> str:
    return ", ".join(library_name(m, k) for k in (batch(m) if keys is None else keys))


# ── system pressure (Linux) ──────────────────────────────────────────────
def _psi(kind: str) -> dict:
    try:
        with open(f"/proc/pressure/{kind}") as f:
            out = {}
            for ln in f:
                parts = ln.split()
                vals = dict(p.split("=") for p in parts[1:] if "=" in p)
                out[parts[0]] = float(vals.get("avg60", 0))
            return out
    except (OSError, ValueError, IndexError):
        return {}


def pressure() -> dict:
    """{'cpu','memory','io': {'some','full'} avg60 %, 'mem_avail_mb', 'swap_total_mb',
    'swap_used_mb'} — empty on systems without /proc (Windows)."""
    if os.name == "nt" or not os.path.exists("/proc/meminfo"):
        return {}
    info = {}
    try:
        with open("/proc/meminfo") as f:
            for ln in f:
                k, v = ln.split(":", 1)
                info[k] = int(v.split()[0]) // 1024
    except (OSError, ValueError):
        pass
    return {"cpu": _psi("cpu"), "memory": _psi("memory"), "io": _psi("io"),
            "mem_total_mb": info.get("MemTotal"), "mem_avail_mb": info.get("MemAvailable"),
            "swap_total_mb": info.get("SwapTotal"),
            "swap_used_mb": (info.get("SwapTotal", 0) - info.get("SwapFree", 0)) if "SwapTotal" in info else None}


def pressure_problem(p: dict) -> str:
    """Plain-language problem, or '' when the box is fine."""
    if not p:
        return ""
    mem_full = (p.get("memory") or {}).get("full", 0)
    avail, total = p.get("mem_avail_mb"), p.get("mem_total_mb")
    if mem_full >= 10:
        return f"memory thrashing ({mem_full:.0f}% of the last minute stalled on memory)"
    if avail is not None and total and avail < max(150, total * 0.04):
        return f"memory almost full ({avail} MB available)"
    if total and total < 4096 and not p.get("swap_total_mb"):
        return "no swap on a low-memory machine (big library refreshes can get processes killed)"
    return ""
