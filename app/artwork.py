"""Artwork filler: download the posters / backgrounds / episode stills Plex has lost.

2026-12-18: Plex still listed a poster for most of the library, but the image
files were gone (they had lived on a failing SD card). A full "refresh all
metadata" re-runs Plex's matcher for every item (a separate process that also
reads the video over the network): 0.13 posters/s on the phone, ~33 h.

Asking Plex itself is no good either: a request for a missing poster makes
Plex look for a poster file in the movie's folder ON THE NETWORK MOUNT (60 s
each; with a source down the lookups hung and froze every Plex request).

So this never asks Plex what is missing and never touches the mount:
  1. find   - Plex's database (read-only) says which file each picture is;
              a missing file on the artwork disk = missing picture
  2. locate - Plex's online metadata service (metadata.provider.plex.tv)
              gives Plex's own chosen picture for the item's plex:// guid
  3. write  - download it and write it to exactly that file: Plex serves it at
              once, with no Plex request and no database write (playback never
              waits on this). Pictures are the originals, as Plex itself keeps them
              (~37 GB for this library). Resizing through images.plex.tv was tried:
              it redirects and took 4-5 s per picture against 1.3 s for the
              original, which made the whole run take days.
     set    - items whose database entry has no file name (no picture at all,
              or a video frame) are set through Plex instead: PUT
              /library/metadata/<id>/poster?url=..., then unlocked again.
Items without a plex:// guid get a normal Plex refresh, a few at a time.

Shrink (2026-12-18): originals averaged ~715 KB (posters up to 2000x3000,
4K backgrounds) and filled the 116 GB card. Each picture is now stored at
most at the size Plex shows it - posters 1000x1500, backgrounds 1920x1080,
episode stills 1280x720, JPEG quality 70 (setting artwork_quality; measured on
real posters: original 924 KB, q85 292 KB, q70 198 KB; Pillow, skipped if missing).
When the card runs low the worker first shrinks what is already there
(shrink_existing), then carries on.

IPv4 first: on the phone IPv6 is routed nowhere, and every connection waited
for the IPv6 attempt to time out (16 pictures: 37 s, 0.26 MB/s; IPv4 first:
6 s, 1.5 MB/s). The worker process prefers IPv4 addresses (prefer_ipv4()).
Order: movie, show, season posters; movie and show backgrounds; episode stills.
Progress (last id per phase) is saved, so a restart continues where it was.
It pauses while Plex reports a busy database or answers slowly.

Whose folder (2026-12-25): Plex keeps the pictures of seasons and episodes in the
SHOW's folder. Until then this wrote them to a folder of their own per season and
episode: "already there" for us, 404 for Plex (86 % of 65,600 pictures; each 404 also
sends Plex looking on the network mount), and 262,000 needless folders at 128 KB
each on the exFAT card (34 GB). relocate_children() moves them over at the start of a run.
"""
from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .config import DATA_DIR

STATE = DATA_DIR / "artwork.json"
STOP = DATA_DIR / "artwork.stop"
LOG = DATA_DIR / "artwork.log"
BATCH = 200
WORKERS = int(os.environ.get("LANFLIX_ART_WORKERS", "16") or 16)   # downloads at once (internet, not Plex)
MIN_FREE = 3 << 30                # stop when the artwork disk has less free space than this
MAX_SIZE = {("thumb", 1): (1000, 1500), ("thumb", 2): (1000, 1500), ("thumb", 3): (1000, 1500),
            ("art", 1): (1920, 1080), ("art", 2): (1920, 1080), ("thumb", 4): (1280, 720)}
MAX_SIZE_SMALL = {("thumb", 1): (680, 1020), ("thumb", 2): (680, 1020), ("thumb", 3): (680, 1020),
                  ("art", 1): (1280, 720), ("art", 2): (1280, 720), ("thumb", 4): (960, 540)}
# also compressed in place (they are in use: 24,785 square arts, 17,180 clear logos on the phone)
EXTRA_KINDS = (("square", "user_square_art_url", (1, 2), (1080, 1080), (720, 720), False),
               ("logo", "user_clear_logo_url", (1, 2), (800, 310), (600, 232), True))   # logos keep PNG alpha
URL_COLS = ("user_thumb_url", "user_art_url", "user_banner_url", "user_music_url", "user_clear_logo_url",
            "user_square_art_url")
MIN_GAIN = 0.9                    # rewrite a picture on disk only if it gets at least 10 % smaller
SHRINK_ABOVE = 250_000            # bytes; smaller files are left exactly as downloaded
JPEG_QUALITY = 70                 # default; the artwork_quality setting wins (quality())
POSTER_SIZE: tuple[int, int] | None = None     # e.g. (1000, 1500) to shrink posters (slow, see above)
PLEX_PUTS = 3                     # picture downloads Plex does at once
FALLBACK_MAX = 2                  # normal Plex refreshes per 30 s (each starts a matcher)
BUSY_PAUSE_S = 120.0
PASSES = 3                        # whole run again for what failed (timeouts under load), at most
TRANSIENT = ("download", "lookup", "write", "plex refused")   # worth another pass; the rest won't change
PROVIDER = "https://metadata.provider.plex.tv/library/metadata/"

# (field, metadata_type, provider key, Plex endpoint)
PHASES = (("thumb", 1, "thumb", "poster"),     # movie posters
          ("thumb", 2, "thumb", "poster"),     # show posters
          ("thumb", 3, "thumb", "poster"),     # season posters
          ("art", 1, "art", "art"),            # movie backgrounds
          ("art", 2, "art", "art"),            # show backgrounds
          ("thumb", 4, "thumb", "poster"))     # episode stills
PHASE_NAMES = ("movie posters", "show posters", "season posters", "movie backgrounds",
               "show backgrounds", "episode stills")
PLEX_TYPE = {1: "movie", 2: "show", 3: "show", 4: "show"}      # library kind per metadata type


def pms_dir() -> str:
    from .plexm import PLEX_DATA
    return str(PLEX_DATA)


def prefer_ipv4() -> None:
    """IPv4 addresses before IPv6 for this process (the worker is its own process)."""
    if getattr(socket.getaddrinfo, "_ipv4_first", False):
        return
    orig = socket.getaddrinfo

    def gai(*a, **k):
        return sorted(orig(*a, **k), key=lambda x: x[0] != socket.AF_INET)
    gai._ipv4_first = True          # type: ignore[attr-defined]
    socket.getaddrinfo = gai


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
    """sections: [(key, title, type)] - movie and show libraries, in the order to do them."""
    return {"sections": [list(x) for x in sections], "phase": 0, "last_id": 0,
            "checked": 0, "had": 0, "fixed": 0, "fallback": 0, "failed": 0, "busy_pauses": 0,
            "started": time.time(), "updated": time.time(), "done": False, "pid": None,
            "per_phase": {}}


# ── 1. find: database + artwork disk ─────────────────────────────────────
def db_path() -> str:
    return os.path.join(pms_dir(), "Plug-in Support", "Databases", "com.plexapp.plugins.library.db")


def open_db() -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db_path()}?mode=ro", uri=True, timeout=30)


# The folder a picture lives in: the item's own for movies and shows, the SHOW's for seasons
# and episodes. Use with OWNER_JOIN; metadata_items is `i`.
OWNER_JOIN = (" left join metadata_items p on p.id = i.parent_id and i.metadata_type in (3, 4)"
              " left join metadata_items g on g.id = p.parent_id and i.metadata_type = 4")
OWNER_HASH = "case i.metadata_type when 3 then p.hash when 4 then g.hash else i.hash end"


def image_file(url: str, mtype: int, h: str, pms: str) -> str | None:
    """Where Plex keeps a 'metadata://posters/<name>' picture of this item.
    `h` is the hash of the folder's owner: the show's for seasons and episodes (OWNER_HASH)."""
    if not url.startswith("metadata://") or not h:
        return None
    kind_name = url[len("metadata://"):]
    folder = "Movies" if mtype == 1 else "TV Shows"
    return os.path.join(pms, "Metadata", folder, h[0], h[1:] + ".bundle", "Contents", "_combined", kind_name)


def is_missing(url: str | None, mtype: int, h: str, pms: str, exists=os.path.exists) -> bool:
    url = url or ""
    if url.startswith(("http://", "https://")):
        return False                          # served from the web, nothing stored here
    if url.startswith("metadata://"):
        f = image_file(url, mtype, h, pms)
        return not (f and exists(f))
    if url.startswith("media://"):            # a frame from the video: the agent's poster is better
        if mtype in (1, 2, 3):
            return True                       # for an episode it is fine, as long as the file exists
        return not exists(os.path.join(pms, "Media", "localhost", *url[len("media://"):].split("/")))
    return True                               # no picture at all


def candidates(con, phase: int, sections: list[str], after_id: int, limit: int = BATCH,
               pms: str | None = None, exists=os.path.exists) -> tuple[list[dict], int, int]:
    """Next items of this phase with id > after_id: (missing ones, how many looked at, last id)."""
    field, mtype, _, _ = PHASES[phase]
    col = "user_thumb_url" if field == "thumb" else "user_art_url"
    pms = pms or pms_dir()
    q = (f"select i.id, i.library_section_id, i.guid, {OWNER_HASH}, i.{col} from metadata_items i{OWNER_JOIN} "
         f"where i.metadata_type=? and i.id>? and i.library_section_id in ({','.join('?' * len(sections))}) "
         "order by i.id limit ?")
    rows = con.execute(q, (mtype, after_id, *[int(s) for s in sections], limit)).fetchall()
    out = [{"id": r[0], "section": str(r[1]), "guid": r[2] or "", "hash": r[3] or "", "url": r[4] or ""}
           for r in rows if is_missing(r[4], mtype, r[3] or "", pms, exists)]
    return out, len(rows), (rows[-1][0] if rows else after_id)


# ── 2. locate: Plex's online metadata service ────────────────────────────
def online_token() -> str:
    try:
        with open(os.path.join(pms_dir(), "Preferences.xml"), encoding="utf-8") as f:
            m = re.search(r'PlexOnlineToken="([^"]+)"', f.read())
        return m.group(1) if m else ""
    except OSError:
        return ""


def provider_images(guid: str, token: str, timeout: float = 20) -> dict:
    """{'thumb': url, 'art': url} that Plex itself would choose for a plex:// guid."""
    if not guid.startswith("plex://") or not token:
        return {}
    gid = guid.rsplit("/", 1)[-1]
    req = urllib.request.Request(PROVIDER + urllib.parse.quote(gid),
                                 headers={"X-Plex-Token": token, "Accept": "application/json"})
    md = None
    for attempt in range(2):                         # one retry: timeouts happen under load
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                md = (json.loads(r.read()).get("MediaContainer", {}).get("Metadata") or [{}])[0]
            break
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return {}
            time.sleep(2 + 3 * attempt)
        except Exception:
            time.sleep(2 + 3 * attempt)
    if md is None:
        return {"error": "lookup"}
    out = {k: md.get(k) for k in ("thumb", "art") if str(md.get(k) or "").startswith("http")}
    for img in md.get("Image") or []:               # fall back to the image list
        t, u = img.get("type"), img.get("url") or ""
        if u.startswith("http"):
            if t in ("coverPoster", "snapshot") and "thumb" not in out:
                out["thumb"] = u
            elif t == "background" and "art" not in out:
                out["art"] = u
    return out


# ── 3. write / set ───────────────────────────────────────────────────────
def resized(url: str, size: tuple[int, int]) -> str:
    return (f"https://images.plex.tv/photo?width={size[0]}&height={size[1]}&minSize=1&upscale=0&url="
            + urllib.parse.quote(url, safe=""))


def download(url: str, timeout: float = 30) -> bytes | None:
    for _ in range(2):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "LANflix"}),
                                        timeout=timeout) as r:
                data = r.read()
            if len(data) > 1000 and data[:3] in (b"\xff\xd8\xff", b"\x89PN", b"RIF", b"GIF"):
                return data
        except Exception:
            time.sleep(2)
    return None


def write_file(path: str, data: bytes) -> bool:
    """Atomically, with the owner of the item's folder (Plex's user) where ownership exists."""
    try:
        d = os.path.dirname(path)
        made = []
        p = d
        while not os.path.isdir(p):
            made.append(p)
            p = os.path.dirname(p)
        os.makedirs(d, exist_ok=True)
        tmp = path + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        try:                                   # exFAT has no owners: this simply does nothing there
            st = os.stat(p)
            for x in made + [path]:
                os.chown(x, st.st_uid, st.st_gid)
        except (OSError, AttributeError):
            pass
        return True
    except OSError:
        return False



def sizes() -> dict:
    """Pixel limits per picture kind for the artwork_size setting."""
    try:
        from .config import load
        return MAX_SIZE_SMALL if str(load().get("artwork_size", "full")) == "small" else MAX_SIZE
    except Exception:
        return MAX_SIZE


def shrink_sig() -> str:
    """The compression settings; pictures done with the same ones need no second pass."""
    return f"{'small' if sizes() is MAX_SIZE_SMALL else 'full'}/{quality()}"


def shrink_above() -> int:
    """Files bigger than this get compressed: lower when the target is smaller."""
    try:
        from .config import load
        c = load()
        small = str(c.get("artwork_size", "full")) == "small" or int(c.get("artwork_quality", JPEG_QUALITY)) < 60
        return 140_000 if small else SHRINK_ABOVE
    except Exception:
        return SHRINK_ABOVE


def quality() -> int:
    try:
        from .config import load
        return int(load().get("artwork_quality", JPEG_QUALITY))
    except Exception:
        return JPEG_QUALITY


def shrink(data: bytes, box: tuple[int, int] | None, above: int | None = None, q: int | None = None,
           keep_png: bool = False) -> bytes:
    """The picture at most `box` pixels as JPEG (as PNG with keep_png and transparency);
    the original if that is not smaller (or Pillow is missing, or it can't read it)."""
    if above is None:
        above = shrink_above()
    if not box or len(data) <= above:
        return data
    try:
        import io

        from PIL import Image
        im = Image.open(io.BytesIO(data))
        if im.format == "JPEG":
            im.draft("RGB", box)                  # decode at reduced size: much faster
        im.thumbnail(box, Image.LANCZOS)
        out = io.BytesIO()
        alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
        if keep_png and alpha:
            im.save(out, "PNG", optimize=True)
            b = out.getvalue()
            return b if len(b) < len(data) else data
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        im.save(out, "JPEG", quality=q or quality(), optimize=True)
        b = out.getvalue()
        return b if len(b) < len(data) else data
    except Exception:
        return data


def shrink_existing(con, pms: str, log=print, stop=lambda: False, workers: int = 4,
                    above: int | None = None, start: dict | None = None, on_progress=None) -> dict:
    """Shrink big pictures already on the artwork disk, in place. Returns totals.
    `start`/`on_progress` carry {"<kind>/<type>": last id} so a restart continues."""
    q = quality()
    above = shrink_above() if above is None else above
    small = sizes() is MAX_SIZE_SMALL
    kinds = [(f"{field}/{mtype}", "user_thumb_url" if field == "thumb" else "user_art_url", mtype, box, False)
             for (field, mtype), box in sizes().items()]
    have = {r[1] for r in con.execute("pragma table_info(metadata_items)")}   # older Plex: fewer columns
    kinds += [(f"{k}/{mt}", col, mt, sm if small else full, png)
              for k, col, mts, full, sm, png in EXTRA_KINDS for mt in mts if col in have]
    done = dict(start or {})
    tot = {"files": 0, "shrunk": 0, "saved": 0}
    lock = threading.Lock()

    def one(f: str, box, png: bool) -> None:
        try:
            size = os.path.getsize(f)
        except OSError:
            return
        if size <= above:
            return
        try:
            with open(f, "rb") as fh:
                data = fh.read()
        except OSError:
            return
        b = shrink(data, box, above, q, keep_png=png)
        if len(b) < size * MIN_GAIN and write_file(f, b):
            with lock:
                tot["shrunk"] += 1
                tot["saved"] += size - len(b)

    for key, col, mtype, box, png in kinds:
        last = int(done.get(key, 0))
        while not stop():
            rows = con.execute(f"select i.id, {OWNER_HASH}, i.{col} from metadata_items i{OWNER_JOIN} where "
                               f"i.metadata_type=? and i.id>? and i.{col} like 'metadata://%' order by i.id limit 500",
                               (mtype, last)).fetchall()
            if not rows:
                break
            files = [f for f in (image_file(r[2], mtype, r[1] or "", pms) for r in rows) if f]
            with ThreadPoolExecutor(workers) as ex:
                list(ex.map(lambda f: one(f, box, png), files))
            tot["files"] += len(files)
            last = rows[-1][0]
            done[key] = last
            if on_progress:
                on_progress(done, tot)
        log(f"artwork: shrink {key} done - {tot['shrunk']:,} files smaller so far, "
            f"{tot['saved'] / 1e9:.1f} GB freed")
    return tot


def relocate_children(con, pms: str, log=print, stop=lambda: False, workers: int = 4) -> dict:
    """Season and episode pictures saved in a folder of their own -> the show's folder, where
    Plex looks. A rename on the same disk: nothing is downloaded or rewritten. A picture the show
    already has is kept there and the extra copy dropped. Then the emptied folders go (rmdir only:
    a folder with anything else in it, like a poster someone uploaded, stays)."""
    base = os.path.join(pms, "Metadata", "TV Shows")
    tot = {"moved": 0, "copies": 0, "folders": 0, "failed": 0}
    if not os.path.isdir(base):
        return tot
    have = {a + b[:-7] for a in os.listdir(base) if os.path.isdir(os.path.join(base, a))
            for b in os.listdir(os.path.join(base, a)) if b.endswith(".bundle")}
    rows = con.execute(f"select i.hash, {OWNER_HASH} from metadata_items i{OWNER_JOIN} "
                       "where i.metadata_type in (3, 4) order by i.metadata_type, i.id desc").fetchall()
    owners = {h for (h,) in con.execute("select hash from metadata_items where metadata_type = 2")}
    todo = [(own, show) for own, show in rows if own and show and own in have and own not in owners]
    if not todo:
        return tot
    log(f"artwork: {len(todo):,} seasons/episodes have their pictures in the wrong folder - moving them to the show's")
    lock = threading.Lock()

    def combined(h: str) -> str:
        return os.path.join(base, h[0], h[1:] + ".bundle", "Contents", "_combined")

    def count(key: str) -> None:
        with lock:
            tot[key] += 1

    def move(pair) -> None:
        if stop():
            return
        src, dst = combined(pair[0]), combined(pair[1])
        for sub in ("posters", "thumbs", "art"):
            try:
                names = os.listdir(os.path.join(src, sub))
            except OSError:
                continue
            for n in names:
                a, b = os.path.join(src, sub, n), os.path.join(dst, sub, n)
                try:
                    if n.endswith(".part"):                    # an interrupted write
                        os.remove(a)
                    elif os.path.exists(b) and os.path.getsize(b) > 0:
                        os.remove(a)
                        count("copies")
                    else:
                        os.makedirs(os.path.dirname(b), exist_ok=True)
                        os.replace(a, b)
                        count("moved")
                except OSError:
                    count("failed")

    def tidy(pair) -> None:
        if stop():
            return
        top = combined(pair[0])
        for d in [os.path.join(top, x) for x in ("posters", "thumbs", "art")] + [
                top, os.path.dirname(top), os.path.dirname(os.path.dirname(top))]:
            try:
                os.rmdir(d)                                    # refuses a folder that isn't empty
                count("folders")
            except OSError:
                pass

    for fn, what in ((move, "pictures"), (tidy, "empty folders")):       # first what people see
        for n in range(0, len(todo), 5000):
            with ThreadPoolExecutor(workers) as ex:
                list(ex.map(fn, todo[n:n + 5000]))
            if stop():
                return tot
            log(f"artwork: {what} {min(n + 5000, len(todo)):,} of {len(todo):,} - {tot['moved']:,} moved, "
                f"{tot['copies']:,} were there already, {tot['folders']:,} folders removed, {tot['failed']} failed")
    return tot


def clean_unused(con, pms: str, delete: bool = False, log=print, stop=lambda: False,
                 min_age_s: float = 86400, now: float | None = None) -> dict:
    """Garbage on the artwork disk: folders of items that are no longer in Plex, and old
    posters/backgrounds that NO item points to any more (earlier choices, replaced files,
    interrupted .part writes). Square art, clear logos and theme music are never touched.
    Only files older than min_age_s (Plex may be writing a new one). delete=False: count only."""
    import shutil
    now = time.time() if now is None else now
    have = {r[1] for r in con.execute("pragma table_info(metadata_items)")}
    cols = [c for c in URL_COLS if c in have]
    refs: set[str] = set()
    for c in cols:
        for (u,) in con.execute(f"select {c} from metadata_items where {c} like 'metadata://%'"):
            refs.add(u[len("metadata://"):])
    hashes = {h for (h,) in con.execute("select hash from metadata_items where hash is not null and hash != ''")}
    tot = {"orphan_folders": 0, "unused_files": 0, "bytes": 0, "bundles": 0}

    def old(path: str) -> bool:
        try:
            return now - os.path.getmtime(path) > min_age_s
        except OSError:
            return False

    for kind in ("Movies", "TV Shows"):
        base = os.path.join(pms, "Metadata", kind)
        if not os.path.isdir(base):
            continue
        for a in sorted(os.listdir(base)):
            if stop():
                return tot
            for b in os.listdir(os.path.join(base, a)):
                if not b.endswith(".bundle"):
                    continue
                tot["bundles"] += 1
                bp = os.path.join(base, a, b)
                if a + b[:-7] not in hashes:
                    files = [os.path.join(r, f) for r, _, fs in os.walk(bp) for f in fs]
                    if all(old(f) for f in files):
                        tot["orphan_folders"] += 1
                        tot["bytes"] += sum(os.path.getsize(f) for f in files)
                        if delete:
                            shutil.rmtree(bp, ignore_errors=True)
                    continue
                for sub in ("posters", "art"):
                    d = os.path.join(bp, "Contents", "_combined", sub)
                    if not os.path.isdir(d):
                        continue
                    for f in os.listdir(d):
                        fp = os.path.join(d, f)
                        if f"{sub}/{f}" in refs or not os.path.isfile(fp) or not old(fp):
                            continue
                        tot["unused_files"] += 1
                        tot["bytes"] += os.path.getsize(fp)
                        if delete:
                            try:
                                os.remove(fp)
                            except OSError:
                                pass
        log(f"artwork: clean {kind} - {tot['orphan_folders']:,} folders of removed items, "
            f"{tot['unused_files']:,} unused pictures, {tot['bytes'] / 1e9:.1f} GB "
            f"{'removed' if delete else 'removable'}")
    return tot


def set_image(rk, section: str, mtype: int, field: str, endpoint: str, url: str) -> bool:
    from .plexm import _request
    r = _request(f"/library/metadata/{rk}/{endpoint}?url=" + urllib.parse.quote(url, safe=""),
                 method="PUT", timeout=60)
    if (r or {}).get("status") != 200:
        return False
    _request(f"/library/sections/{section}/all?type={mtype}&id={rk}&{field}.locked=0", method="PUT")
    return True


def plex_refresh(rk) -> bool:
    from .plexm import _request
    r = _request(f"/library/metadata/{rk}/refresh", method="PUT")
    return (r or {}).get("status") == 200


def plex_slow(timeout: float = 10) -> bool:
    from .plexm import _get
    t0 = time.time()
    r = _get("/identity", timeout=int(timeout))
    return not r or r.get("status") != 200 or time.time() - t0 > timeout * 0.8


# ── the run ──────────────────────────────────────────────────────────────
class Filler:
    def __init__(self, state: dict, log=print, busy=None, workers: int = WORKERS, sleep=time.sleep,
                 db=None, locate=None, put=None, refresh=None, exists=os.path.exists, token=None,
                 fetch=None, write=None, free=None, pms=None, shrink_fn=None, shrink_all=None,
                 compress: bool | None = None, relocate=None):
        self.s, self.log, self.workers, self.sleep = state, log, workers, sleep
        self.busy = busy or (lambda: False)
        self.db = db
        self.locate = locate or provider_images
        self.put = put or set_image
        self.refresh = refresh or plex_refresh
        self.exists = exists
        self.token = token
        self.fetch = fetch or download
        self.write = write or write_file
        self.pms = pms
        self.compress = compress_enabled() if compress is None else compress
        self.shrink = shrink_fn or (shrink if self.compress else (lambda data, box: data))
        self.shrink_all = shrink_all or shrink_existing
        self.relocate = relocate or relocate_children
        self.free = free or (lambda: _free_bytes(os.path.join(self.pms or pms_dir(), "Metadata")))
        self._puts = threading.Semaphore(PLEX_PUTS)
        self._fb_lock = threading.Lock()
        self._fb_times: list[float] = []

    def _fallback_ok(self) -> bool:
        with self._fb_lock:
            now = time.time()
            self._fb_times = [t for t in self._fb_times if now - t < 30]
            if len(self._fb_times) >= FALLBACK_MAX:
                return False
            self._fb_times.append(now)
            return True

    def fix(self, it: dict, phase: int) -> str:
        r = self._fix(it, phase)
        if r.startswith("failed"):
            reason = r[7:] or "?"
            with self._fb_lock:
                why = self.s.setdefault("why", {})
                why[reason] = why.get(reason, 0) + 1
                if reason in TRANSIENT:
                    self.s["pass_failed"] = self.s.get("pass_failed", 0) + 1
            return "failed"
        return r

    def _fix(self, it: dict, phase: int) -> str:
        field, mtype, key, endpoint = PHASES[phase]
        found = self.locate(it["guid"], self.token or "")
        url = found.get(key)
        target = image_file(it.get("url", ""), mtype, it.get("hash", ""), self.pms or pms_dir())
        if url and target:                       # the database names the file: just write it
            shrink = POSTER_SIZE and field == "thumb" and mtype in (1, 2, 3)
            data = self.fetch(resized(url, POSTER_SIZE) if shrink else url)
            if not data:
                return "failed:download"
            data = self.shrink(data, sizes().get((field, mtype)))
            return "fixed" if self.write(target, data) else "failed:write"
        if url:
            with self._puts:
                if self.put(it["id"], it["section"], mtype, field, endpoint, url):
                    return "fixed"
            return "failed:plex refused"
        if found.get("error"):
            return "failed:lookup"
        if field == "thumb" and mtype in (1, 2) and self._fallback_ok() and self.refresh(it["id"]):
            return "fallback"
        return "failed:no picture online" if it["guid"].startswith("plex://") else "failed:not matched"

    def run(self) -> dict:
        s = self.s
        prefer_ipv4()
        s["pid"] = os.getpid()
        s.pop("stopped", None)
        save_state(s)
        if self.token is None:
            self.token = online_token()
        con = self.db or open_db()
        try:
            while not s["done"]:
                if STOP.exists():
                    self.log("artwork: stopped on request")
                    break
                if self.busy():
                    s["busy_pauses"] += 1
                    save_state(s)
                    self.sleep(BUSY_PAUSE_S)
                    continue
                if not s.get("relocated"):          # before looking for gaps: these only need moving
                    try:
                        t = self.relocate(con, self.pms or pms_dir(), log=self.log, stop=STOP.exists)
                    except (OSError, sqlite3.Error) as e:
                        self.log(f"artwork: could not check the picture folders ({e}) - next run")
                        t = {}
                    if STOP.exists():
                        continue
                    s["relocated"] = True
                    s["relocate_tot"] = t
                    if t.get("moved") or t.get("copies"):      # the shows' own copies were never compressed
                        for k in ("thumb/3", "thumb/4"):
                            (s.get("shrink_at") or {}).pop(k, None)
                    save_state(s)
                    continue
                low = self.free() < MIN_FREE
                if (low or self.compress) and not s.get("shrunk"):
                    self.log("artwork: disk nearly full - shrinking the pictures already there first" if low
                             else "artwork: compressing the pictures already there first")

                    def prog(done, tot):
                        s["shrink_at"], s["shrink_tot"] = done, tot
                        save_state(s)
                    tot = self.shrink_all(con, self.pms or pms_dir(), log=self.log, stop=STOP.exists,
                                          start=s.get("shrink_at"), on_progress=prog)
                    if STOP.exists():
                        continue
                    s["shrunk"] = True
                    s["shrink_sig"] = shrink_sig()
                    s["shrink_tot"] = tot
                    save_state(s)
                    continue
                if low:
                    self.log(f"artwork: stopped - less than {MIN_FREE >> 30} GB free on the artwork disk")
                    s["stopped"] = "disk full"
                    break
                if s["phase"] >= len(PHASES):
                    if s.get("pass_failed", 0) and s.get("pass", 1) < PASSES:
                        # again from the start: only what is still missing gets work
                        self.log(f"artwork: pass {s.get('pass', 1)} done, {s['pass_failed']} failed - "
                                 "one more pass for those")
                        s.update({"pass": s.get("pass", 1) + 1, "phase": 0, "last_id": 0, "pass_failed": 0})
                        save_state(s)
                        continue
                    s["done"] = True
                    break
                mtype = PHASES[s["phase"]][1]
                secs = [x[0] for x in s["sections"] if x[2] == PLEX_TYPE[mtype]]
                try:
                    todo, looked, last = candidates(con, s["phase"], secs, s["last_id"], exists=self.exists) \
                        if secs else ([], 0, s["last_id"])
                except sqlite3.Error as e:            # Plex writing: try again shortly
                    self.log(f"artwork: database busy ({e}) - retrying")
                    self.sleep(10)
                    continue
                if not looked:
                    self._next_phase()
                    continue
                with ThreadPoolExecutor(self.workers) as ex:
                    res = list(ex.map(lambda it: self.fix(it, s["phase"]), todo))
                pp = s["per_phase"].setdefault(PHASE_NAMES[s["phase"]],
                                               {"had": 0, "fixed": 0, "fallback": 0, "failed": 0})
                had = looked - len(todo)
                s["had"] += had
                pp["had"] += had
                for r in res:
                    s[r] += 1
                    pp[r] += 1
                s["checked"] += looked
                s["last_id"] = last
                s["updated"] = time.time()
                save_state(s)
        finally:
            if self.db is None:
                con.close()
        s["pid"] = None
        save_state(s)
        return s

    def _next_phase(self) -> None:
        s = self.s
        self.log(f"artwork: {PHASE_NAMES[s['phase']]} done {s['per_phase'].get(PHASE_NAMES[s['phase']])}")
        s["phase"] += 1
        s["last_id"] = 0
        save_state(s)


def compress_enabled() -> bool:
    try:
        from .config import load
        return str(load().get("artwork_compress", "on")) != "off"
    except Exception:
        return True


def _free_bytes(path: str) -> int:
    try:
        import shutil
        return shutil.disk_usage(path).free
    except OSError:
        return 1 << 62


# ── control ──────────────────────────────────────────────────────────────
def alive(pid) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False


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


def resumable() -> bool:
    s = load_state()
    return bool(s and not s.get("done") and "last_id" in s)


def start(sections: list[tuple[str, str, str]] | None, reshrink: bool = False) -> dict:
    """Begin (or continue) the download in the background. sections=None: continue the
    saved run (no need to ask Plex). reshrink: compress what is on disk again first."""
    STOP.unlink(missing_ok=True)
    s = load_state()
    if s and not s.get("done") and alive(s.get("pid")):
        return {"ok": True, "msg": "already running - " + summary(s)}
    if not s or s.get("done") or "last_id" not in s:
        if sections is None:
            return {"ok": False, "msg": "no saved run to continue"}
        old, s = s or {}, new_state(sections)
        # The daily pass compresses only what was added since the last one. Until 2026-12-24 it
        # re-encoded everything: 33 min at full CPU for 21 MB, a little quality lost each time.
        if old.get("shrink_at") and old.get("shrink_sig", shrink_sig()) == shrink_sig():
            s["shrink_at"] = old["shrink_at"]
    if reshrink:
        for k in ("shrunk", "shrink_at", "shrink_tot"):
            s.pop(k, None)
    save_state(s)
    pid = spawn()
    return {"ok": True, "msg": f"artwork download started (pid {pid}) - lanflix plex artwork shows progress"}


def stop() -> dict:
    s = load_state()
    if not s or s.get("done"):
        return {"ok": True, "msg": "no artwork download running"}
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STOP.write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
    return {"ok": True, "msg": "artwork download stops after the current batch; --start continues it"}


def summary(s: dict | None) -> str:
    if not s:
        return "artwork: no run (lanflix plex artwork --start)"
    ph = PHASE_NAMES[s["phase"]] if s["phase"] < len(PHASES) else "finished"
    why = ", ".join(f"{k} {v}" for k, v in sorted((s.get("why") or {}).items(), key=lambda x: -x[1]))
    sh = s.get("shrink_tot") or {}
    if sh and not s.get("shrunk"):
        ph = f"shrinking existing pictures ({sh.get('shrunk', 0):,} so far, {sh.get('saved', 0) / 1e9:.1f} GB freed)"
    return (f"artwork: {'done' if s['done'] else ph} (pass {s.get('pass', 1)}) - checked {s['checked']:,}, "
            f"already there {s['had']:,}, downloaded {s['fixed']:,}, Plex refresh {s['fallback']:,}, "
            f"failed {s['failed']:,}" + (f" ({why})" if why else ""))
