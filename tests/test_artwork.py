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
    return tmp_path


SECS = [("16", "Dhallywood", "movie"), ("17", "TV SERIES", "show")]


def make_db(rows):
    con = sqlite3.connect(":memory:", check_same_thread=False)
    con.execute("create table metadata_items (id integer, library_section_id integer, metadata_type integer, "
                "guid text, hash text, user_thumb_url text, user_art_url text)")
    con.executemany("insert into metadata_items values (?,?,?,?,?,?,?)", rows)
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
    assert not art.is_missing("media://2/x.bundle/t.jpg", 4, "h", "/pms")      # episode frames: left alone


def test_runs_every_phase_and_sets_only_what_is_missing(sandbox):
    puts, refreshes = [], []
    images = {"plex://movie/b": {"thumb": "https://t/b.jpg", "art": "https://a/b.jpg"},
              "plex://season/t": {"thumb": "https://t/t.jpg"}, "plex://episode/e": {"thumb": "https://t/e.jpg"},
              "plex://show/s": {"art": "https://a/s.jpg"}}
    s = art.Filler(art.new_state(SECS), log=lambda m: None, sleep=lambda t: None, workers=2,
                   db=make_db(ROWS), exists=exists, token="tok",
                   locate=lambda guid, tok: images.get(guid, {}),
                   put=lambda rk, sec, mt, field, ep, url: puts.append((rk, field, url)) or True,
                   refresh=lambda rk: refreshes.append(rk) or True).run()
    assert s["done"]
    assert (2, "thumb", "https://t/b.jpg") in puts and (2, "art", "https://a/b.jpg") in puts
    assert (5, "thumb", "https://t/t.jpg") in puts and (6, "thumb", "https://t/e.jpg") in puts
    assert (4, "art", "https://a/s.jpg") in puts
    assert not any(p[0] in (1, 7) for p in puts)           # on disk / other library: untouched
    assert refreshes == [3]                                 # no plex:// guid: a normal Plex refresh
    order = [p[0] for p in puts]
    assert order.index(6) == len(order) - 1                 # episode stills come last


def test_continues_after_the_last_id(sandbox):
    puts = []
    s = art.new_state(SECS)
    s["last_id"] = 2                                        # movie posters up to id 2 were done
    art.Filler(s, log=lambda m: None, sleep=lambda t: None, db=make_db(ROWS), exists=exists, token="t",
               locate=lambda g, t: {"thumb": "https://x", "art": "https://y"},
               put=lambda rk, sec, mt, f, ep, url: puts.append((rk, f)) or True, refresh=lambda rk: True).run()
    assert (2, "thumb") not in puts and (2, "art") in puts


def test_pauses_while_plex_is_busy_and_stops_on_request(sandbox):
    sleeps, busy = [], iter([True, True, False])
    art.Filler(art.new_state(SECS), log=lambda m: None, busy=lambda: next(busy, False), sleep=sleeps.append,
               db=make_db(ROWS), exists=exists, token="t", locate=lambda g, t: {},
               put=lambda *a: True, refresh=lambda rk: True).run()
    assert sleeps[:2] == [art.BUSY_PAUSE_S, art.BUSY_PAUSE_S] and art.load_state()["busy_pauses"] == 2
    art.STOP.write_text("x")
    s = art.Filler(art.new_state(SECS), log=lambda m: None, sleep=lambda t: None, db=make_db(ROWS),
                   exists=exists, token="t", locate=lambda g, t: {}, put=lambda *a: True,
                   refresh=lambda rk: True).run()
    assert not s["done"] and s["checked"] == 0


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
