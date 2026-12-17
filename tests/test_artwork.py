"""Artwork filler (app/artwork.py) with Plex faked."""
import pytest

from app import artwork as art


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(art, "STATE", tmp_path / "artwork.json")
    monkeypatch.setattr(art, "STOP", tmp_path / "artwork.stop")
    monkeypatch.setattr(art, "DATA_DIR", tmp_path)
    return tmp_path


SECS = [("16", "Dhallywood", "movie"), ("17", "TV SERIES", "show")]


def fake_library(n_movies=5, n_shows=3):
    lib = {("16", 1): [{"ratingKey": f"m{i}", "thumb": f"/t/m{i}", "art": f"/a/m{i}"} for i in range(n_movies)],
           ("17", 2): [{"ratingKey": f"s{i}", "thumb": f"/t/s{i}", "art": f"/a/s{i}"} for i in range(n_shows)],
           ("17", 3): [], ("17", 4): []}

    def fetch(sec, ptype, start, size=art.PAGE):
        return lib.get((sec, ptype), [])[start:start + 2]          # pages of 2
    return fetch


def test_runs_every_phase_in_order_and_finishes(sandbox):
    seen = []

    def fix(item, sec, phase, fb):
        seen.append((art.PHASE_NAMES[phase], item["ratingKey"]))
        return "had" if item["ratingKey"].endswith("0") else "fixed"
    s = art.Filler(art.new_state(SECS), log=lambda m: None, fetch_page=fake_library(), fix=fix,
                   sleep=lambda t: None, workers=2).run()
    assert s["done"] and s["checked"] == 16 and s["had"] == 4 and s["fixed"] == 12
    order = [p for p, _ in seen]
    assert order.index("show posters") > order.index("movie posters")
    assert order.index("movie backgrounds") > order.index("show posters")
    assert art.load_state()["done"] and art.load_state()["pid"] is None


def test_continues_where_it_stopped(sandbox):
    calls = []
    s = art.new_state(SECS)
    s.update(phase=0, sec=0, offset=4)                 # 4 of 5 movie posters were done before
    art.Filler(s, log=lambda m: None, fetch_page=fake_library(),
               fix=lambda it, sec, ph, fb: calls.append((ph, it["ratingKey"])) or "fixed",
               sleep=lambda t: None).run()
    assert calls[0] == (0, "m4") and (0, "m0") not in calls


def test_pauses_while_the_database_is_busy(sandbox):
    sleeps, busy = [], iter([True, True, False])
    art.Filler(art.new_state(SECS), log=lambda m: None, fetch_page=fake_library(1, 0),
               fix=lambda *a: "had", busy=lambda: next(busy, False), sleep=sleeps.append).run()
    assert sleeps[:2] == [art.BUSY_PAUSE_S, art.BUSY_PAUSE_S] and art.load_state()["busy_pauses"] == 2


def test_stop_request_ends_the_run_and_keeps_the_place(sandbox):
    n = {"i": 0}

    def fix(item, sec, ph, fb):
        n["i"] += 1
        if n["i"] == 2:
            art.STOP.write_text("x")
        return "fixed"
    s = art.Filler(art.new_state(SECS), log=lambda m: None, fetch_page=fake_library(), fix=fix,
                   sleep=lambda t: None, workers=1).run()
    assert not s["done"] and s["offset"] == 2 and art.load_state()["offset"] == 2


def test_fix_item_sets_the_first_online_image_and_unlocks(monkeypatch):
    calls = []
    monkeypatch.setattr(art, "image_ok", lambda p, timeout=20: False)
    monkeypatch.setattr(art, "online_images", lambda rk, listing: ["https://image.tmdb.org/a.jpg"])

    def req(path, method="GET", timeout=15):
        calls.append((method, path))
        return {"status": 200}
    import app.plexm as plexm
    monkeypatch.setattr(plexm, "_request", req)
    assert art.fix_item({"ratingKey": "793015", "thumb": "/x"}, "1", 0, lambda: True) == "fixed"
    assert calls[0][1].startswith("/library/metadata/793015/poster?url=https%3A%2F%2Fimage.tmdb.org")
    assert calls[1] == ("PUT", "/library/sections/1/all?type=1&id=793015&thumb.locked=0")


def test_fix_item_without_online_image_falls_back_to_a_plex_refresh(monkeypatch):
    monkeypatch.setattr(art, "image_ok", lambda p, timeout=20: False)
    monkeypatch.setattr(art, "online_images", lambda rk, listing: [])
    monkeypatch.setattr(art, "plex_refresh", lambda rk: True)
    assert art.fix_item({"ratingKey": "1", "thumb": "/x"}, "1", 0, lambda: True) == "fallback"
    assert art.fix_item({"ratingKey": "1", "thumb": "/x"}, "1", 0, lambda: False) == "failed"
    assert art.fix_item({"ratingKey": "1", "art": "/x"}, "1", 3, lambda: True) == "failed"   # art: no refresh
    monkeypatch.setattr(art, "image_ok", lambda p, timeout=20: True)
    assert art.fix_item({"ratingKey": "1", "thumb": "/x"}, "1", 0, lambda: True) == "had"
