"""Artwork filler (app/artwork.py): database read, online lookup and Plex faked."""
import sqlite3

import pytest

from app import artwork as art


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(art, "STATE", tmp_path / "artwork.json")
    monkeypatch.setattr(art, "STOP", tmp_path / "artwork.stop")
    monkeypatch.setattr(art, "DATA_DIR", tmp_path)
    monkeypatch.setattr(art, "pms_dir", lambda: "/pms")
    monkeypatch.setattr(art, "compress_enabled", lambda: False)
    return tmp_path


SECS = [("16", "Dhallywood", "movie"), ("17", "TV SERIES", "show")]


PARENTS = {5: 4, 6: 5}            # episode 6 -> season 5 -> show 4


def make_db(rows):
    con = sqlite3.connect(":memory:", check_same_thread=False)
    con.execute("create table metadata_items (id integer, library_section_id integer, metadata_type integer, "
                "guid text, hash text, user_thumb_url text, user_art_url text, parent_id integer)")
    con.executemany("insert into metadata_items values (?,?,?,?,?,?,?,?)", [(*r, PARENTS.get(r[0])) for r in rows])
    return con


ROWS = [  # id, section, type, guid, hash, thumb, art
    (1, 16, 1, "plex://movie/a", "abc", "metadata://posters/p1", "metadata://art/a1"),     # poster on disk
    (2, 16, 1, "plex://movie/b", "bcd", "metadata://posters/p2", "metadata://art/a2"),     # missing both
    (3, 16, 1, "local://3", "cde", "", ""),                                                # no guid, nothing
    (4, 17, 2, "plex://show/s", "def", "https://img/x.jpg", "metadata://art/a4"),          # web poster: fine
    (5, 17, 3, "plex://season/t", "efg", "metadata://posters/p5", ""),
    (6, 17, 4, "plex://episode/e", "fgh", "metadata://thumbs/t6", ""),
    (7, 99, 1, "plex://movie/z", "zzz", "", ""),                                           # other library
]
ON_DISK = {"/pms/Metadata/Movies/a/bc.bundle/Contents/_combined/posters/p1".replace("/", __import__("os").sep)}


def exists(p):
    return p.replace("/", __import__("os").sep) in ON_DISK


def test_image_file_and_missing_rules():
    f = art.image_file("metadata://posters/p1", 1, "abc", "/pms")
    assert f.replace("\\", "/").endswith("Metadata/Movies/a/bc.bundle/Contents/_combined/posters/p1")
    assert not art.is_missing("https://img/x.jpg", 1, "h", "/pms", exists=lambda p: False)
    assert art.is_missing("", 1, "h", "/pms") and art.is_missing("media://2/x.bundle/t.jpg", 1, "h", "/pms")
    # an episode's own frame is fine - unless its file is gone
    assert not art.is_missing("media://2/x.bundle/t.jpg", 4, "h", "/pms", exists=lambda p: p.replace("\\", "/")
                              == "/pms/Media/localhost/2/x.bundle/t.jpg")
    assert art.is_missing("media://2/x.bundle/t.jpg", 4, "h", "/pms", exists=lambda p: False)


def test_runs_every_phase_and_sets_only_what_is_missing(sandbox):
    puts, refreshes = [], []
    images = {"plex://movie/b": {"thumb": "https://t/b.jpg", "art": "https://a/b.jpg"},
              "plex://season/t": {"thumb": "https://t/t.jpg"}, "plex://episode/e": {"thumb": "https://t/e.jpg"},
              "plex://show/s": {"art": "https://a/s.jpg"}}
    writes = []
    rows = ROWS + [(8, 16, 1, "plex://movie/c", "ghi", "", "")]   # no file name: set through Plex
    images["plex://movie/c"] = {"thumb": "https://t/c.jpg"}
    s = art.Filler(art.new_state(SECS), log=lambda m: None, sleep=lambda t: None, workers=2,
                   db=make_db(rows), exists=exists, token="tok", pms="/pms", free=lambda: 1 << 40,
                   locate=lambda guid, tok: images.get(guid, {}),
                   fetch=lambda url: b"\xff\xd8\xff" + url.encode(),
                   write=lambda path, data: writes.append((path.replace("\\", "/"), data)) or True,
                   put=lambda rk, sec, mt, field, ep, url: puts.append((rk, field, url)) or True,
                   refresh=lambda rk: refreshes.append(rk) or True).run()
    assert s["done"]
    paths = [w[0] for w in writes]
    assert "/pms/Metadata/Movies/b/cd.bundle/Contents/_combined/posters/p2" in paths   # file written
    assert "/pms/Metadata/Movies/b/cd.bundle/Contents/_combined/art/a2" in paths
    assert "/pms/Metadata/TV Shows/d/ef.bundle/Contents/_combined/posters/p5" in paths      # the SHOW's folder
    assert "/pms/Metadata/TV Shows/d/ef.bundle/Contents/_combined/thumbs/t6" in paths
    poster = dict(writes)["/pms/Metadata/Movies/b/cd.bundle/Contents/_combined/posters/p2"]
    assert poster.endswith(b"https://t/b.jpg")                                # the original picture
    assert dict(writes)["/pms/Metadata/Movies/b/cd.bundle/Contents/_combined/art/a2"].endswith(b"https://a/b.jpg")
    assert puts == [(8, "thumb", "https://t/c.jpg")]       # only the one without a file name
    assert not any("/a/bc.bundle" in p for p in paths)     # on disk: untouched
    assert refreshes == [3]                                 # no plex:// guid: a normal Plex refresh
    assert paths.index("/pms/Metadata/TV Shows/d/ef.bundle/Contents/_combined/thumbs/t6") == len(paths) - 1


def test_continues_after_the_last_id(sandbox):
    puts = []
    s = art.new_state(SECS)
    s["last_id"] = 2                                        # movie posters up to id 2 were done
    art.Filler(s, log=lambda m: None, sleep=lambda t: None, db=make_db(ROWS), exists=exists, token="t",
               pms="/pms", free=lambda: 1 << 40, locate=lambda g, t: {"thumb": "https://x", "art": "https://y"},
               fetch=lambda url: b"x" * 2000, write=lambda path, data: puts.append(path.replace("\\", "/")) or True,
               put=lambda *a: True, refresh=lambda rk: True).run()
    assert not any(p.endswith("posters/p2") for p in puts) and any(p.endswith("art/a2") for p in puts)


def test_pauses_while_plex_is_busy_and_stops_on_request(sandbox):
    sleeps, busy = [], iter([True, True, False])
    art.Filler(art.new_state(SECS), log=lambda m: None, busy=lambda: next(busy, False), sleep=sleeps.append,
               db=make_db(ROWS), exists=exists, token="t", locate=lambda g, t: {}, pms="/pms",
               free=lambda: 1 << 40, put=lambda *a: True, refresh=lambda rk: True).run()
    assert sleeps[:2] == [art.BUSY_PAUSE_S, art.BUSY_PAUSE_S] and art.load_state()["busy_pauses"] == 2
    art.STOP.write_text("x")
    s = art.Filler(art.new_state(SECS), log=lambda m: None, sleep=lambda t: None, db=make_db(ROWS),
                   exists=exists, token="t", locate=lambda g, t: {}, put=lambda *a: True, pms="/pms",
                   free=lambda: 1 << 40, refresh=lambda rk: True).run()
    assert not s["done"] and s["checked"] == 0


def test_stops_before_the_artwork_disk_is_full(sandbox):
    s = art.Filler(art.new_state(SECS), log=lambda m: None, sleep=lambda t: None, db=make_db(ROWS),
                   exists=exists, token="t", locate=lambda g, t: {}, put=lambda *a: True, pms="/pms",
                   free=lambda: 1 << 30, refresh=lambda rk: True).run()
    assert not s["done"] and s["stopped"] == "disk full" and s["checked"] == 0


def test_write_file_is_atomic_and_creates_folders(tmp_path):
    f = tmp_path / "Metadata" / "Movies" / "b" / "cd.bundle" / "Contents" / "_combined" / "posters" / "p2"
    assert art.write_file(str(f), b"\xff\xd8\xffdata")
    assert f.read_bytes() == b"\xff\xd8\xffdata" and not (f.parent / "p2.part").exists()


def test_provider_images_reads_plex_choice(monkeypatch):
    import io
    import json

    class R(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    body = {"MediaContainer": {"Metadata": [{"thumb": "https://p/poster.jpg", "Image": [
        {"type": "background", "url": "https://p/bg.jpg"}]}]}}
    seen = {}

    def urlopen(req, timeout=20):
        seen["url"], seen["tok"] = req.full_url, req.headers.get("X-plex-token")
        return R(json.dumps(body).encode())
    monkeypatch.setattr(art.urllib.request, "urlopen", urlopen)
    assert art.provider_images("plex://movie/5f40d767", "tok") == {"thumb": "https://p/poster.jpg",
                                                                   "art": "https://p/bg.jpg"}
    assert seen["url"].endswith("/library/metadata/5f40d767") and seen["tok"] == "tok"
    assert art.provider_images("local://3", "tok") == {}


def test_prefer_ipv4_orders_addresses(monkeypatch):
    import socket
    fake = [(socket.AF_INET6, 1, 6, "", ("2606::1", 443, 0, 0)), (socket.AF_INET, 1, 6, "", ("1.2.3.4", 443))]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: list(fake))
    art.prefer_ipv4()
    assert socket.getaddrinfo("x", 443)[0][0] == socket.AF_INET
    f = socket.getaddrinfo
    art.prefer_ipv4()                                       # idempotent
    assert socket.getaddrinfo is f


def test_failed_items_get_another_pass(sandbox):
    calls = {}

    def fetch(url):
        calls[url] = calls.get(url, 0) + 1
        return None if calls[url] == 1 else b"\xff\xd8\xff" + b"x" * 2000   # 1st try times out
    written = set()
    s = art.Filler(art.new_state(SECS), log=lambda m: None, sleep=lambda t: None, db=make_db(ROWS),
                   exists=lambda p: exists(p) or p.replace("\\", "/") in written, token="t", pms="/pms",
                   free=lambda: 1 << 40, locate=lambda g, t: {"thumb": "https://t/" + g, "art": "https://a/" + g},
                   fetch=fetch, write=lambda p, d: written.add(p.replace("\\", "/")) or True,
                   put=lambda *a: True, refresh=lambda rk: True).run()
    assert s["done"] and s["pass"] == 2 and s["why"] == {"download": s["failed"]}
    assert "/pms/Metadata/Movies/b/cd.bundle/Contents/_combined/posters/p2" in written
    assert all(n == 2 for n in calls.values())             # each picture: failed once, then fetched


def test_failure_reasons_are_counted(sandbox):
    f = art.Filler(art.new_state(SECS), log=lambda m: None, token="t", pms="/pms",
                   locate=lambda g, t: {"error": "lookup"})
    assert f.fix({"id": 2, "section": "16", "guid": "plex://movie/b", "hash": "bcd",
                  "url": "metadata://posters/p2"}, 0) == "failed"
    assert f.s["why"] == {"lookup": 1} and "lookup 1" in art.summary(f.s)


def _jpeg(w, h, noise=True):
    import io
    import os as _os

    from PIL import Image
    im = Image.frombytes("RGB", (w, h), _os.urandom(w * h * 3)) if noise else Image.new("RGB", (w, h), "red")
    b = io.BytesIO()
    im.save(b, "JPEG", quality=95)
    return b.getvalue()


def test_shrink_makes_big_pictures_plex_sized():
    pytest.importorskip("PIL")
    import io

    from PIL import Image
    big = _jpeg(2000, 3000)
    out = art.shrink(big, (1000, 1500))
    assert len(out) < len(big) and Image.open(io.BytesIO(out)).size == (1000, 1500)
    small = _jpeg(300, 450)
    assert art.shrink(small, (1000, 1500)) == small                 # under the threshold: untouched
    assert art.shrink(b"x" * 400_000, (1000, 1500)) == b"x" * 400_000   # not a picture: untouched
    assert art.shrink(big, None) == big


def test_shrink_existing_replaces_big_files_and_remembers_where_it_was(tmp_path):
    pytest.importorskip("PIL")
    f = art.image_file("metadata://posters/p2", 1, "bcd", str(tmp_path))
    __import__("os").makedirs(__import__("os").path.dirname(f))
    big = _jpeg(2000, 3000)
    open(f, "wb").write(big)
    con = make_db(ROWS)
    seen = {}
    tot = art.shrink_existing(con, str(tmp_path), log=lambda m: None, workers=1,
                              on_progress=lambda done, t: seen.update(done))
    assert tot["shrunk"] == 1 and tot["saved"] > 0 and len(open(f, "rb").read()) < len(big)
    assert seen["thumb/1"] == 2 and seen["art/1"] == 2               # last id per kind (rows with metadata://)


def test_full_disk_shrinks_first_then_continues(sandbox):
    free = iter([1 << 30, 1 << 40])
    calls = []
    s = art.Filler(art.new_state(SECS), log=lambda m: None, sleep=lambda t: None, db=make_db(ROWS), compress=False,
                   exists=exists, token="t", locate=lambda g, t: {}, put=lambda *a: True, pms="/pms",
                   free=lambda: next(free, 1 << 40), refresh=lambda rk: True,
                   shrink_all=lambda *a, **k: calls.append(1) or {"files": 5, "shrunk": 3, "saved": 9}).run()
    assert calls == [1] and s["done"] and s["shrunk"] and "stopped" not in s


def test_compress_on_shrinks_existing_first_and_new_downloads(sandbox):
    calls, writes = [], []
    s = art.Filler(art.new_state(SECS), log=lambda m: None, sleep=lambda t: None, db=make_db(ROWS), compress=True,
                   exists=exists, token="t", pms="/pms", free=lambda: 1 << 40, refresh=lambda rk: True,
                   locate=lambda g, t: {"thumb": "https://x", "art": "https://y"}, fetch=lambda u: b"big",
                   write=lambda p, d: writes.append(d) or True, put=lambda *a: True,
                   shrink_fn=lambda data, box: b"small", shrink_all=lambda *a, **k: calls.append(1) or {}).run()
    assert calls == [1] and s["done"] and writes and set(writes) == {b"small"}


def test_compress_off_keeps_originals_and_skips_the_shrink_pass(sandbox):
    calls, writes = [], []
    art.Filler(art.new_state(SECS), log=lambda m: None, sleep=lambda t: None, db=make_db(ROWS), compress=False,
               exists=exists, token="t", pms="/pms", free=lambda: 1 << 40, refresh=lambda rk: True,
               locate=lambda g, t: {"thumb": "https://x"}, fetch=lambda u: b"big",
               write=lambda p, d: writes.append(d) or True, put=lambda *a: True,
               shrink_all=lambda *a, **k: calls.append(1) or {}).run()
    assert not calls and set(writes) == {b"big"}


def test_start_continues_a_saved_run_without_plex_and_reshrink_resets(sandbox, monkeypatch):
    monkeypatch.setattr(art, "spawn", lambda: 7)
    assert not art.start(None)["ok"]                           # nothing saved: needs the libraries
    st = art.new_state(SECS)
    st.update(shrunk=True, shrink_at={"thumb/1": 5}, stopped="disk full")
    art.save_state(st)
    assert art.resumable() and art.start(None, reshrink=True)["ok"]
    s = art.load_state()
    assert "shrunk" not in s and "shrink_at" not in s and s["sections"] == [list(x) for x in SECS]


def test_lower_quality_is_smaller():
    pytest.importorskip("PIL")
    big = _jpeg(2000, 3000)
    assert len(art.shrink(big, (1000, 1500), q=70)) < len(art.shrink(big, (1000, 1500), q=85))


def test_small_size_setting(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "load", lambda *a, **k: {"artwork_size": "small", "artwork_quality": "70"})
    assert art.sizes()[("thumb", 1)] == (680, 1020) and art.shrink_above() == 140_000
    monkeypatch.setattr(cfg, "load", lambda *a, **k: {"artwork_size": "full", "artwork_quality": "70"})
    assert art.sizes()[("thumb", 1)] == (1000, 1500) and art.shrink_above() == art.SHRINK_ABOVE
    monkeypatch.setattr(cfg, "load", lambda *a, **k: {"artwork_size": "full", "artwork_quality": "40"})
    assert art.shrink_above() == 140_000


def _clean_fixture(tmp_path):
    import os
    con = sqlite3.connect(":memory:")
    con.execute("create table metadata_items (id integer, metadata_type integer, hash text, user_thumb_url text, "
                "user_art_url text, user_clear_logo_url text, user_square_art_url text)")
    con.execute("insert into metadata_items values (1, 1, 'abc', 'metadata://posters/keep', 'metadata://art/bg', "
                "'metadata://clearLogos/logo', 'metadata://squareArt/sq')")
    pms = str(tmp_path)
    live = os.path.join(pms, "Metadata", "Movies", "a", "bc.bundle", "Contents", "_combined")
    gone = os.path.join(pms, "Metadata", "Movies", "z", "zz.bundle", "Contents", "_combined", "posters")
    files = {}
    for rel in ("posters/keep", "posters/old1", "art/bg", "art/old2", "clearLogos/logo", "clearLogos/x",
                "squareArt/y"):
        f = os.path.join(live, *rel.split("/"))
        os.makedirs(os.path.dirname(f), exist_ok=True)
        open(f, "wb").write(b"x" * 100)
        files[rel] = f
    os.makedirs(gone)
    open(os.path.join(gone, "p"), "wb").write(b"y" * 50)
    return con, pms, files, os.path.dirname(os.path.dirname(os.path.dirname(gone)))


def test_clean_counts_then_removes_only_garbage(tmp_path):
    import os
    con, pms, files, orphan = _clean_fixture(tmp_path)
    later = __import__("time").time() + 2 * 86400
    t = art.clean_unused(con, pms, delete=False, log=lambda m: None, now=later)
    assert t["unused_files"] == 2 and t["orphan_folders"] == 1 and t["bytes"] == 250
    assert all(os.path.exists(f) for f in files.values()) and os.path.isdir(orphan)      # dry run
    art.clean_unused(con, pms, delete=True, log=lambda m: None, now=later)
    assert not os.path.exists(files["posters/old1"]) and not os.path.exists(files["art/old2"])
    assert not os.path.isdir(orphan)
    for keep in ("posters/keep", "art/bg", "clearLogos/logo", "clearLogos/x", "squareArt/y"):
        assert os.path.exists(files[keep]), keep                    # in use, or a kind it never touches


def test_clean_leaves_new_files_alone(tmp_path):
    con, pms, files, orphan = _clean_fixture(tmp_path)
    t = art.clean_unused(con, pms, delete=True, log=lambda m: None)          # all just written
    assert t["unused_files"] == 0 and t["orphan_folders"] == 0


def test_logo_keeps_transparency():
    pytest.importorskip("PIL")
    import io
    import os as _os

    from PIL import Image
    im = Image.frombytes("RGBA", (1600, 620), _os.urandom(1600 * 620 * 4))
    b = io.BytesIO()
    im.save(b, "PNG")
    out = art.shrink(b.getvalue(), (800, 310), above=1000, keep_png=True)
    o = Image.open(io.BytesIO(out))
    assert o.format == "PNG" and o.mode == "RGBA" and o.size == (800, 310)


def test_daily_pass_compresses_only_what_is_new(sandbox, monkeypatch):
    monkeypatch.setattr(art, "spawn", lambda: 7)
    monkeypatch.setattr(art, "shrink_sig", lambda: "full/70")
    st = art.new_state(SECS)
    st.update(done=True, shrunk=True, shrink_at={"thumb/1": 960494}, shrink_sig="full/70")
    art.save_state(st)
    assert art.start(SECS)["ok"]
    s = art.load_state()
    assert not s["done"] and s["shrink_at"] == {"thumb/1": 960494} and "shrunk" not in s   # goes on from there
    st.update(shrink_sig="full/85")                                  # the quality setting was changed
    art.save_state(st)
    art.start(SECS)
    assert "shrink_at" not in art.load_state()                       # everything again
    art.save_state({**st, "shrink_sig": "full/70"})
    art.start(SECS, reshrink=True)                                   # asked for by hand
    assert "shrink_at" not in art.load_state()


def test_finished_shrink_remembers_its_settings(sandbox, monkeypatch):
    monkeypatch.setattr(art, "shrink_sig", lambda: "small/70")
    s = art.Filler(art.new_state(SECS), log=lambda m: None, sleep=lambda t: None, db=make_db(ROWS), compress=True,
                   exists=exists, token="t", pms="/pms", free=lambda: 1 << 40, refresh=lambda rk: True,
                   locate=lambda g, t: {}, put=lambda *a: True, shrink_all=lambda *a, **k: {}).run()
    assert s["shrink_sig"] == "small/70"


def test_compressed_pictures_are_not_re_encoded(tmp_path, monkeypatch):
    pytest.importorskip("PIL")
    f = art.image_file("metadata://posters/p2", 1, "bcd", str(tmp_path))
    __import__("os").makedirs(__import__("os").path.dirname(f))
    once = art.shrink(_jpeg(2000, 3000), (1000, 1500), q=70)
    assert len(once) > art.SHRINK_ABOVE                              # still "big": the old rule re-encoded it daily
    open(f, "wb").write(once)
    monkeypatch.setattr(art, "quality", lambda: 70)
    tot = art.shrink_existing(make_db(ROWS), str(tmp_path), log=lambda m: None, workers=1)
    assert tot["shrunk"] == 0 and open(f, "rb").read() == once


def _put(pms, rel, data=b"x" * 100):
    import os
    f = os.path.join(pms, "Metadata", "TV Shows", *rel.split("/"))
    os.makedirs(os.path.dirname(f), exist_ok=True)
    open(f, "wb").write(data)
    return f


def test_season_and_episode_pictures_move_to_the_show(tmp_path, monkeypatch):
    """2026-12-25: 56,000 pictures were 'already there' for LANflix and 404 for Plex."""
    import os
    pms = str(tmp_path)
    rows = ROWS + [(8, 17, 3, "plex://season/u", "hij", "metadata://posters/p8", ""),
                   (9, 17, 3, "plex://season/v", "ijk", "metadata://posters/p9", ""),
                   (10, 17, 3, "plex://season/w", "jkl", "metadata://posters/p10", "")]
    monkeypatch.setitem(PARENTS, 8, 4)
    monkeypatch.setitem(PARENTS, 9, 4)
    monkeypatch.setitem(PARENTS, 10, 999)                                    # its show is unknown
    con = make_db(rows)
    season = _put(pms, "e/fg.bundle/Contents/_combined/posters/p5", b"season")
    episode = _put(pms, "f/gh.bundle/Contents/_combined/thumbs/t6", b"episode")
    _put(pms, "h/ij.bundle/Contents/_combined/posters/p8", b"ours")
    theirs = _put(pms, "d/ef.bundle/Contents/_combined/posters/p8", b"plex")  # the show has this one
    _put(pms, "i/jk.bundle/Contents/_combined/posters/p9.part", b"half")
    upload = _put(pms, "i/jk.bundle/Uploads/posters/mine", b"mine")
    orphan = _put(pms, "j/kl.bundle/Contents/_combined/posters/p10", b"?")
    todo, _, _ = art.candidates(con, 2, ["17"], 0, pms=pms)
    assert [x["id"] for x in todo] == [5, 9, 10] and todo[0]["hash"] == "def"   # as Plex sees it: missing
    t = art.relocate_children(con, pms, log=lambda m: None, workers=2)
    show = os.path.join(pms, "Metadata", "TV Shows", "d", "ef.bundle", "Contents", "_combined")
    assert open(os.path.join(show, "posters", "p5"), "rb").read() == b"season"
    assert open(os.path.join(show, "thumbs", "t6"), "rb").read() == b"episode"
    assert open(theirs, "rb").read() == b"plex"                              # kept as it was
    assert (t["moved"], t["copies"], t["failed"]) == (2, 1, 0)
    tv = os.path.join(pms, "Metadata", "TV Shows")
    for gone in (season, episode):
        assert not os.path.exists(gone)
    assert not any(os.path.exists(os.path.join(tv, *x)) for x in (("e", "fg.bundle"), ("f", "gh.bundle"), ("h", "ij.bundle")))
    assert os.path.exists(upload) and not os.path.exists(os.path.join(tv, "i", "jk.bundle", "Contents"))
    assert os.path.exists(orphan)                                             # no show known: left alone
    assert [x["id"] for x in art.candidates(con, 2, ["17"], 0, pms=pms)[0]] == [9, 10]
    again = art.relocate_children(con, pms, log=lambda m: None)
    assert again == {"moved": 0, "copies": 0, "folders": 0, "failed": 0}


def test_run_moves_pictures_first_and_compresses_the_shows_copies(sandbox):
    calls = []
    st = art.new_state(SECS)
    st["shrink_at"] = {"thumb/1": 7, "thumb/3": 8, "thumb/4": 9}
    s = art.Filler(st, log=lambda m: None, sleep=lambda t: None, db=make_db(ROWS), compress=True, exists=exists,
                   token="t", pms="/pms", free=lambda: 1 << 40, refresh=lambda rk: True, put=lambda *a: True,
                   locate=lambda g, t: calls.append("lookup") or {},
                   relocate=lambda *a, **k: calls.append("move") or {"moved": 3, "copies": 1},
                   shrink_all=lambda *a, **k: calls.append(("shrink", dict(k["start"]))) or {}).run()
    assert s["done"] and s["relocate_tot"]["moved"] == 3
    assert calls[:2] == ["move", ("shrink", {"thumb/1": 7})] and calls.count("move") == 1


def test_a_failed_move_does_not_stop_the_download(sandbox):
    def broken(*a, **k):
        raise OSError("card is gone")
    s = art.Filler(art.new_state(SECS), log=lambda m: None, sleep=lambda t: None, db=make_db(ROWS), exists=exists,
                   token="t", pms="/pms", free=lambda: 1 << 40, refresh=lambda rk: True, put=lambda *a: True,
                   locate=lambda g, t: {}, relocate=broken).run()
    assert s["done"]
