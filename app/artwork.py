"""Artwork filler: download the posters / backgrounds Plex has lost.

2026-12-18: Plex still listed a poster for ~60 % of the library, but the image
files were gone (they had lived on a failing SD card). A full "refresh all
metadata" re-runs Plex's matcher for every item (a separate process that also
reads the video over the network): measured 0.13 posters/s on the phone,
~33 h for the library. Each item's image list (/library/metadata/<id>/posters)
already holds the online addresses (TMDB, Plex, IMDb), and telling Plex
"use this one" (PUT .../poster?url=...) downloads just that picture: 1.26/s.

So, per item: is the image there? (a header-only request) -> if not, take the
first online address from the item's list and set it, then unlock the field
(setting a picture by URL locks it; Plex should stay free to update it).
Items without an online address get a normal Plex refresh (slow, a few at a
time). Order: posters of movies, shows, seasons; then backgrounds; then
episode thumbnails. Progress is saved after every page, so a restart (or the
watcher relaunching it) continues where it stopped. It pauses while Plex
reports a busy database, the one thing that breaks playback.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET  # input is only the LOCAL Plex API (as in plexm.py)
from concurrent.futures import ThreadPoolExecutor

from .config import DATA_DIR

STATE = DATA_DIR / "artwork.json"
STOP = DATA_DIR / "artwork.stop"
PAGE = 200
WORKERS = int(os.environ.get("LANFLIX_ART_WORKERS", "6") or 6)
FALLBACK_MAX = 2                  # normal Plex refreshes in flight (each starts a matcher)
BUSY_PAUSE_S = 120.0

# (field, Plex type, image list endpoint, set endpoint) in the order they are done
PHASES = (("thumb", 1, "posters", "poster"),      # movie posters
          ("thumb", 2, "posters", "poster"),      # show posters
          ("thumb", 3, "posters", "poster"),      # season posters
          ("art", 1, "arts", "art"),              # movie backgrounds
          ("art", 2, "arts", "art"),              # show backgrounds
          ("thumb", 4, "posters", "poster"))      # episode thumbnails
PHASE_NAMES = ("movie posters", "show posters", "season posters", "movie backgrounds",
               "show backgrounds", "episode thumbnails")
SECTION_TYPES = {1: "movie", 2: "show", 3: "show", 4: "show"}


# ── state ────────────────────────────────────────────────────────────────
def load_state() -> dict | None:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_state(s: dict | None) -> None:
    try:
        if s is None:
            STATE.unlink(missing_ok=True)
            return
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(s), encoding="utf-8")
        os.replace(tmp, STATE)
    except OSError:
        pass


def new_state(sections: list[tuple[str, str, str]]) -> dict:
    """sections: [(key, title, type)] - movie and show libraries."""
    return {"sections": [list(x) for x in sections], "phase": 0, "sec": 0, "offset": 0,
            "checked": 0, "had": 0, "fixed": 0, "fallback": 0, "failed": 0, "busy_pauses": 0,
            "started": time.time(), "updated": time.time(), "done": False, "pid": None,
            "per_phase": {}}


# ── Plex access ──────────────────────────────────────────────────────────
def _url(path: str) -> str:
    from .plexm import _read_token, plex_base_url
    sep = "&" if "?" in path else "?"
    return f"{plex_base_url()}{path}{sep}X-Plex-Token={urllib.parse.quote(_read_token() or '')}"


def image_ok(path: str | None, timeout: float = 20) -> bool:
    """Does Plex have this image file? Reads only the status line, not the picture."""
    if not path:
        return False
    try:
        with urllib.request.urlopen(urllib.request.Request(_url(path)), timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def _xml(path: str, timeout: int = 60):
    from .plexm import _get
    r = _get(path, timeout=timeout)
    if not r or r.get("status") != 200 or not r.get("body"):
        return None
    try:
        return ET.fromstring(r["body"])
    except ET.ParseError:
        return None


def page(section: str, ptype: int, start: int, size: int = PAGE) -> list[dict] | None:
    root = _xml(f"/library/sections/{section}/all?type={ptype}"
                f"&X-Plex-Container-Start={start}&X-Plex-Container-Size={size}")
    if root is None:
        return None
    return [dict(v.attrib) for v in root]


def online_images(rk: str, listing: str) -> list[str]:
    root = _xml(f"/library/metadata/{rk}/{listing}", timeout=30)
    if root is None:
        return []
    return [x.attrib.get("key", "") for x in root if x.attrib.get("key", "").startswith("http")]


def set_image(rk: str, section: str, ptype: int, field: str, endpoint: str, url: str) -> bool:
    from .plexm import _request
    r = _request(f"/library/metadata/{rk}/{endpoint}?url=" + urllib.parse.quote(url, safe=""),
                 method="PUT", timeout=60)
    if (r or {}).get("status") != 200:
        return False
    # setting a picture by URL locks the field; unlock so Plex may still update it
    _request(f"/library/sections/{section}/all?type={ptype}&id={rk}&{field}.locked=0", method="PUT")
    return True


def plex_refresh(rk: str) -> bool:
    from .plexm import _request
    r = _request(f"/library/metadata/{rk}/refresh", method="PUT")
    return (r or {}).get("status") == 200


# ── one item ─────────────────────────────────────────────────────────────
def fix_item(item: dict, section: str, phase: int, fallback_ok) -> str:
    """'had' | 'fixed' | 'fallback' | 'failed'"""
    field, ptype, listing, endpoint = PHASES[phase]
    rk = item.get("ratingKey")
    if not rk:
        return "failed"
    if image_ok(item.get(field)):
        return "had"
    urls = online_images(rk, listing)
    for u in urls[:2]:
        if set_image(rk, section, ptype, field, endpoint, u):
            return "fixed"
    if field == "thumb" and ptype in (1, 2) and fallback_ok() and plex_refresh(rk):
        return "fallback"
    return "failed"


# ── the run ──────────────────────────────────────────────────────────────
class Filler:
    """Runs the phases page by page; call run() in its own process or thread."""

    def __init__(self, state: dict, log=print, busy=None, workers: int = WORKERS,
                 sleep=time.sleep, fetch_page=page, fix=fix_item):
        self.s, self.log, self.workers, self.sleep = state, log, workers, sleep
        self.busy = busy or (lambda: False)
        self.fetch_page, self.fix = fetch_page, fix
        self._fb_lock = threading.Lock()
        self._fb_times: list[float] = []

    def _fallback_ok(self) -> bool:
        with self._fb_lock:
            now = time.time()
            self._fb_times = [t for t in self._fb_times if now - t < 30]
            if len(self._fb_times) >= FALLBACK_MAX:   # at most 2 matcher starts per 30 s
                return False
            self._fb_times.append(now)
            return True

    def stopped(self) -> bool:
        return STOP.exists()

    def run(self) -> dict:
        s = self.s
        s["pid"] = os.getpid()
        save_state(s)
        while not s["done"]:
            if self.stopped():
                self.log("artwork: stopped on request")
                break
            if self.busy():
                s["busy_pauses"] += 1
                save_state(s)
                self.sleep(BUSY_PAUSE_S)
                continue
            if s["phase"] >= len(PHASES):
                s["done"] = True
                break
            field, ptype, _, _ = PHASES[s["phase"]]
            secs = [x for x in s["sections"] if x[2] == SECTION_TYPES[ptype]]
            if s["sec"] >= len(secs):
                self._next_phase()
                continue
            key = secs[s["sec"]][0]
            items = self.fetch_page(key, ptype, s["offset"])
            if items is None:                     # Plex not answering: try again shortly
                self.sleep(30)
                continue
            if not items:
                s["sec"] += 1
                s["offset"] = 0
                save_state(s)
                continue
            with ThreadPoolExecutor(self.workers) as ex:
                res = list(ex.map(lambda it: self.fix(it, key, s["phase"], self._fallback_ok), items))
            pp = s["per_phase"].setdefault(PHASE_NAMES[s["phase"]], {"had": 0, "fixed": 0, "fallback": 0,
                                                                      "failed": 0})
            for r in res:
                s[r] += 1
                pp[r] += 1
            s["checked"] += len(items)
            s["offset"] += len(items)
            s["updated"] = time.time()
            save_state(s)
        s["pid"] = None
        save_state(s)
        return s

    def _next_phase(self) -> None:
        s = self.s
        self.log(f"artwork: {PHASE_NAMES[s['phase']]} done {s['per_phase'].get(PHASE_NAMES[s['phase']])}")
        s["phase"] += 1
        s["sec"] = 0
        s["offset"] = 0
        save_state(s)


def alive(pid) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False


LOG = DATA_DIR / "artwork.log"


def spawn() -> int:
    """Start `lanflix plex artwork --run` detached; returns its pid."""
    import subprocess
    import sys

    from .services import _launcher
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    log = open(LOG, "ab")
    p = subprocess.Popen([sys.executable, str(_launcher()), "plex", "artwork", "--run"], stdout=log,
                         stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
    return p.pid


def start(sections: list[tuple[str, str, str]]) -> dict:
    """Begin (or continue) the download in the background."""
    STOP.unlink(missing_ok=True)
    s = load_state()
    if s and not s.get("done") and alive(s.get("pid")):
        return {"ok": True, "msg": "already running - " + summary(s)}
    if not s or s.get("done"):
        s = new_state(sections)
        save_state(s)
    pid = spawn()
    return {"ok": True, "msg": f"artwork download started (pid {pid}) - lanflix plex artwork shows progress"}


def stop() -> dict:
    s = load_state()
    if not s or s.get("done"):
        return {"ok": True, "msg": "no artwork download running"}
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STOP.write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
    return {"ok": True, "msg": "artwork download stops after the current page (up to a few minutes); "
                               "--start continues it"}


def summary(s: dict | None) -> str:
    if not s:
        return "artwork: no run (lanflix plex artwork --start)"
    ph = PHASE_NAMES[s["phase"]] if s["phase"] < len(PHASES) else "finished"
    el = max(1.0, time.time() - float(s.get("started", time.time())))
    rate = (s["fixed"] + s["had"]) / el
    return (f"artwork: {'done' if s['done'] else ph} - checked {s['checked']:,}, already there "
            f"{s['had']:,}, downloaded {s['fixed']:,}, Plex refresh {s['fallback']:,}, failed "
            f"{s['failed']:,} ({rate:.1f} items/s)")
