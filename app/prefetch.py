"""Play-aware prefetch: keep the rclone disk cache ahead of whoever is watching.

Plex reads a remote file only as fast as the player asks for it, so a slow or
bursty source turns straight into buffering (seen 2026-12-08: 0.2-1 MB/s from
the phone while a 720p film needs ~0.3-0.8 MB/s with peaks). With the VFS cache
in "full" mode, anything read through the mount stays on disk, so this module
reads AHEAD of the playback position while a video plays (or is paused):

  play request   a new session appears in /status/sessions -> start reading
                 from the viewer's position right away
  steady state   keep `prefetch_ahead` of playing time (from the file's bitrate)
                 cached in front of the viewer; follows seeks both ways
  next episode   near the end of an episode, warm the first minutes of the next
  too slow       if the source can't keep up with the bitrate, say so once, in
                 plain words (with the measured rates)

rclone itself pulls each read with `read_streams` parallel chunks
(--vfs-read-chunk-streams), so one sequential reader here is enough.
Pure planning helpers are separate from I/O so they can be unit-tested.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import xml.etree.ElementTree as ET  # local Plex API only (as in plexm.py)

from .config import DATA_DIR, load

STATE_FILE = DATA_DIR / "prefetch.json"
TICK_S = 3.0                    # re-plan this often (seeks are picked up within a tick)
READ_CHUNK = 4 << 20            # one read() through the mount
PLAYER_GAP = 8 << 20            # start just past what the player itself is reading
MIN_AHEAD = 32 << 20
NEXT_EP_AT = 0.80               # warm the next episode after 80 % of this one
NEXT_EP_BYTES = 48 << 20
SLOW_WINDOW_S = 45.0            # judge "too slow" over this much reading
REFUSED_AGAIN_S = 600.0         # handle a refused item at most every 10 min
AHEAD_SECONDS = {"off": 0, "2m": 120, "5m": 300, "10m": 600, "20m": 1200}


# ── parsing / planning (pure) ────────────────────────────────────────────
def parse_sessions(xml_text: str) -> list[dict]:
    """Video sessions from /status/sessions."""
    out = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out
    for v in root.iter("Video"):
        media = v.find("Media")
        part = media.find("Part") if media is not None else None
        player = v.find("Player")
        if part is None or not part.attrib.get("file"):
            continue

        def num(el, k, d=0):
            try:
                return int(float((el.attrib if el is not None else {}).get(k, d)))
            except ValueError:
                return d
        out.append({
            "key": v.attrib.get("ratingKey", ""),
            "title": v.attrib.get("title", ""),
            "show": v.attrib.get("grandparentTitle", ""),
            "type": v.attrib.get("type", ""),
            "season_key": v.attrib.get("parentRatingKey", ""),
            "index": num(v, "index", -1),
            "offset_ms": num(v, "viewOffset"),
            "duration_ms": num(v, "duration") or num(media, "duration"),
            "bitrate_kbps": num(media, "bitrate"),
            "file": part.attrib.get("file", ""),
            "size": num(part, "size"),
            "state": (player.attrib.get("state", "") if player is not None else ""),
            "player": (player.attrib.get("title") or player.attrib.get("product", "")
                       if player is not None else ""),
        })
    return out


def label(s: dict) -> str:
    if s.get("type") == "episode" and s.get("show"):
        return f"{s['show']} - {s['title']}"
    return s.get("title") or s.get("file", "").rsplit("/", 1)[-1]


def byte_rate(s: dict) -> float:
    """Bytes per second this video needs."""
    if s.get("bitrate_kbps"):
        return s["bitrate_kbps"] * 1000 / 8
    if s.get("size") and s.get("duration_ms"):
        return s["size"] / (s["duration_ms"] / 1000)
    return 1_000_000 / 8 * 4                       # unknown: assume ~4 Mbit/s


def position(s: dict) -> int:
    """Byte the viewer is at (proportional; good enough for constant-ish bitrates)."""
    if not s.get("size") or not s.get("duration_ms"):
        return 0
    frac = min(max(s["offset_ms"] / s["duration_ms"], 0.0), 1.0)
    return int(s["size"] * frac)


def plan(s: dict, next_off: int | None, ahead_s: int, cap: int) -> tuple[int, int]:
    """(start, end) byte range to read now. Restarts after a seek: a cursor
    behind the viewer, or far beyond the window (the viewer jumped back)."""
    pos = position(s)
    want = max(MIN_AHEAD, int(byte_rate(s) * ahead_s))
    want = min(want, cap)
    end = min(s.get("size") or pos + want, pos + want)
    start = pos + PLAYER_GAP
    if next_off is not None and pos + PLAYER_GAP <= next_off <= end + PLAYER_GAP:
        start = next_off                              # continue where we left off
    return min(start, end), end


def to_mount_path(plex_file: str, mount: str) -> str | None:
    """Plex's path for the file -> a path under OUR mount (None if not on it)."""
    pf, m = plex_file.replace("\\", "/"), str(mount).replace("\\", "/").rstrip("/")
    if pf.lower().startswith(m.lower() + "/"):
        return str(mount).rstrip("/\\") + plex_file[len(m):]
    return None


# ── the worker ───────────────────────────────────────────────────────────
class Prefetcher:
    def __init__(self, event=None):
        self.event = event or (lambda m: None)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.files: dict[str, dict] = {}       # plex file -> {next, t0, bytes, slow_said, ...}
        self.warmed: set[str] = set()
        self._log = None                       # own Plex-log reader for refused plays
        self._refused: dict[str, float] = {}   # ratingKey -> when handled

    # lifecycle
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="prefetch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                self.tick()
            except Exception as e:                    # never kill the watcher
                self.event(f"Prefetch error (continuing): {e}")
                self._stop.wait(30)
            self._stop.wait(max(0.2, TICK_S - (time.monotonic() - t0)))

    # one round
    def settings(self) -> tuple[int, int, str] | None:
        s = load()
        ahead = AHEAD_SECONDS.get(str(s.get("prefetch_ahead", "5m")), 300)
        if not ahead or str(s.get("vfs_cache_mode")) != "full":
            return None
        from .config import parse_size
        from .rclone import current_mount
        cache = parse_size(str(s.get("vfs_cache_max_size", "10G"))) or (10 << 30)
        return ahead, max(MIN_AHEAD, min(1 << 30, cache // 4)), str(current_mount())

    def fetch_sessions(self) -> list[dict] | None:
        from .plexm import _get
        r = _get("/status/sessions", timeout=6)
        if not r or r.get("status") != 200 or not r.get("body"):
            return None
        return parse_sessions(r["body"])

    def fix_refused(self) -> None:
        """A play refused because it would need video conversion: fix what can be
        fixed (picture subtitles -> off) within seconds, explain the rest."""
        from . import plexhealth as ph
        if self._log is None:
            self._log = ph.LogTail()
        now = time.monotonic()
        for key in ph.refused_plays(self._log.read_new()):
            if now - self._refused.get(key, -1e18) < REFUSED_AGAIN_S:
                continue
            self._refused[key] = now
            self.event(ph.refused_message(ph.fix_refused_play(key)))

    def tick(self) -> None:
        try:
            self.fix_refused()
        except Exception as e:                        # never block the prefetch
            self.event(f"Refused-play check failed (continuing): {e}")
        cfg = self.settings()
        sess = self.fetch_sessions() if cfg else None
        if not cfg or sess is None:
            self._write_state([])
            return
        ahead_s, cap, mount = cfg
        live = []
        for s in sess:
            path = to_mount_path(s["file"], mount)
            if not path or s["state"] not in ("playing", "paused", "buffering"):
                continue
            live.append(s["file"])
            st = self.files.get(s["file"])
            if st is None:
                st = self.files[s["file"]] = {"next": None, "win_t": time.monotonic(), "win_b": 0,
                                              "slow_said": False, "label": label(s)}
                self.event(f"Playing {label(s)} on {s['player'] or 'a player'}: reading "
                           f"{ahead_s // 60} min ahead into the cache "
                           f"(~{int(byte_rate(s) * ahead_s) >> 20} MB at "
                           f"{byte_rate(s) * 8 / 1e6:.1f} Mbit/s)")
            start, end = plan(s, st["next"], ahead_s, cap)
            got = self._read(path, start, end, budget_s=TICK_S * 0.8)
            st["next"] = start + got
            st["pos"], st["end"], st["rate"] = position(s), end, byte_rate(s)
            self._judge_speed(s, st, got)
            if (s["type"] == "episode" and s["duration_ms"]
                    and s["offset_ms"] / s["duration_ms"] >= NEXT_EP_AT):
                self._warm_next(s, mount)
        for f in list(self.files):
            if f not in live:
                del self.files[f]
        self._write_state(live)

    def _judge_speed(self, s: dict, st: dict, got: int) -> None:
        """Source slower than the video, while we are NOT already far enough ahead."""
        st["win_b"] += got
        dt = time.monotonic() - st["win_t"]
        if dt < SLOW_WINDOW_S:
            return
        speed, need = st["win_b"] / dt, byte_rate(s)
        lead = (st["next"] or 0) - position(s)
        st["speed"] = speed
        if (speed < need * 1.05 and lead < need * 60 and not st["slow_said"]
                and s["state"] == "playing"):
            st["slow_said"] = True
            self.event(f"Source too slow for {label(s)}: it needs {need / 1e6:.2f} MB/s, the "
                       f"server gives {speed / 1e6:.2f} MB/s - expect buffering. A lower-quality "
                       "copy, or pausing a minute to let the cache fill, helps")
        st["win_t"], st["win_b"] = time.monotonic(), 0

    def _warm_next(self, s: dict, mount: str) -> None:
        nxt = self._next_episode(s)
        if not nxt or nxt["file"] in self.warmed:
            return
        path = to_mount_path(nxt["file"], mount)
        if not path:
            return
        self.warmed.add(nxt["file"])
        got = self._read(path, 0, NEXT_EP_BYTES, budget_s=60)
        self.event(f"Warmed up the next episode ({label(nxt)}): first {got >> 20} MB cached")

    def _next_episode(self, s: dict) -> dict | None:
        from .plexm import _get
        if not s.get("season_key") or s.get("index", -1) < 0:
            return None
        r = _get(f"/library/metadata/{s['season_key']}/children", timeout=8)
        if not r or r.get("status") != 200 or not r.get("body"):
            return None
        try:
            root = ET.fromstring(r["body"])
        except ET.ParseError:
            return None
        for v in root.iter("Video"):
            try:
                idx = int(v.attrib.get("index", "-1"))
            except ValueError:
                continue
            part = v.find("Media/Part")
            if idx == s["index"] + 1 and part is not None and part.attrib.get("file"):
                return {"file": part.attrib["file"], "title": v.attrib.get("title", ""),
                        "show": s.get("show", ""), "type": "episode"}
        return None

    @staticmethod
    def _read(path: str, start: int, end: int, budget_s: float) -> int:
        """Read [start, end) through the mount (fills rclone's cache); stop at the
        time budget so a seek is noticed on the next tick. Returns bytes read.

        On Linux the read runs in a separate `dd`, never in this process: an
        open file on the FUSE mount is inherited by every child the watcher
        forks, and closing it there makes the kernel ask rclone to FLUSH it.
        When rclone can't answer for that file (its download failing), the
        child hangs before exec - live 2026-12-09: the watcher's Plex restart
        froze on exactly that for 10 hours and Plex stayed down."""
        if end <= start:
            return 0
        if os.name != "nt" and shutil.which("dd"):
            return _read_dd(path, start, end, budget_s)
        got, t0 = 0, time.monotonic()
        try:
            with open(path, "rb", buffering=0) as f:
                f.seek(start)
                while start + got < end and time.monotonic() - t0 < budget_s:
                    b = f.read(min(READ_CHUNK, end - start - got))
                    if not b:
                        break
                    got += len(b)
        except OSError:
            pass
        return got

    def _write_state(self, live: list[str]) -> None:
        rows = []
        for f in live:
            st = self.files.get(f, {})
            rows.append({"title": st.get("label", f), "pos": st.get("pos", 0), "cached_to": st.get("next"),
                         "target": st.get("end"), "need_bps": int(st.get("rate", 0)),
                         "speed_bps": int(st.get("speed", 0)) if st.get("speed") else None,
                         "slow": st.get("slow_said", False)})
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            STATE_FILE.write_text(json.dumps({"t": time.time(), "streams": rows}), encoding="utf-8")
        except OSError:
            pass


_STUCK: dict[str, subprocess.Popen] = {}       # path -> a dd that didn't stop in time
_DD_BYTES = re.compile(rb"^(\d+) bytes", re.M)


def _read_dd(path: str, start: int, end: int, budget_s: float) -> int:
    """`dd` the range to /dev/null, stopped (SIGINT: dd reports and exits) at the
    budget. A dd stuck inside the mount is left alone and that file is skipped
    until it ends - never a pile of stuck readers."""
    p = _STUCK.get(path)
    if p is not None:
        if p.poll() is None:
            return 0
        del _STUCK[path]
    for k, q in list(_STUCK.items()):           # reap finished ones
        if q.poll() is not None:
            del _STUCK[k]
    try:
        p = subprocess.Popen(["dd", f"if={path}", "of=/dev/null", "bs=1M", "iflag=skip_bytes,count_bytes",
                              f"skip={start}", f"count={end - start}"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             start_new_session=True)
    except OSError:
        return 0
    try:
        _, err = p.communicate(timeout=budget_s)
    except subprocess.TimeoutExpired:
        p.send_signal(signal.SIGINT)
        try:
            _, err = p.communicate(timeout=3)
        except subprocess.TimeoutExpired:            # blocked inside FUSE
            p.kill()
            _STUCK[path] = p
            return 0
    m = _DD_BYTES.search(err or b"")
    return int(m.group(1)) if m else 0


def read_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"t": 0, "streams": []}
