"""Overdue library scans (engine._scan_keeper). 2026-12-25: a restart every morning reset Plex's
own 12 h timer, and the TV library, cut off once, had no new episodes for 43 h. Plex is faked."""
import types

import pytest

from app import engine as eng_mod
from app import plexhealth as ph
from app import plexm, scancut

H = 3600.0
WALL = 1_798_200_000.0
M = "/srv/media-mount"
UP = {"plex": {"reachable": True}, "mount": {"healthy": True}}


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = types.SimpleNamespace(
        scans=[], events=[], acts=[], watching=0, settings={"plex_rescan": "on"},
        prefs={"ScheduledLibraryUpdatesEnabled": {"value": "1"}, "ScheduledLibraryUpdateInterval": {"value": "43200"}},
        libs=[{"key": "1", "title": "Movies", "last_scanned": WALL - 22 * H, "paths": [f"{M}/English Movies"]},
              {"key": "17", "title": "TV SERIES", "last_scanned": WALL - 43 * H, "paths": [f"{M}/TV-WEB-Series"]},
              {"key": "18", "title": "Documentaries", "last_scanned": WALL - 3 * H, "paths": [f"{M}/Documentary"]},
              {"key": "30", "title": "Phone", "last_scanned": WALL - 90 * H, "paths": ["/mnt/phone/Movies"]},
              {"key": "31", "title": "Brand new", "last_scanned": 0, "paths": [f"{M}/New"]}])
    monkeypatch.setattr(eng_mod, "EVENTS_LOG", tmp_path / "events.log")
    monkeypatch.setattr(eng_mod, "load", lambda *a, **k: w.settings)
    monkeypatch.setattr(eng_mod, "os", types.SimpleNamespace(name="posix", path=eng_mod.os.path))
    monkeypatch.setattr(ph, "activities", lambda: w.acts)
    monkeypatch.setattr(ph, "sessions", lambda: w.watching)
    monkeypatch.setattr(ph, "read_prefs", lambda ids: w.prefs)
    monkeypatch.setattr(plexm, "_on_media_mount", lambda p: p.startswith(M))
    monkeypatch.setattr(plexm.PlexManager, "libraries", staticmethod(lambda refresh=False: w.libs))
    monkeypatch.setattr(plexm.PlexManager, "scan_library",
                        staticmethod(lambda key, force=False: w.scans.append(key) or {"ok": True, "msg": ""}))
    w.e = eng_mod.Engine(on_event=w.events.append)
    w.e._rescan["next"] = 0.0
    return w


def test_most_overdue_library_first_one_at_a_time(world):
    e = world.e
    e._scan_keeper(UP, now=1000.0, wall=WALL)
    assert world.scans == ["17"] and "TV SERIES: last scan finished 43 h ago" in world.events[0]
    world.acts = [{"type": "library.update.section", "section": "17"}]
    e._scan_keeper(UP, now=1000.0 + eng_mod.RESCAN_NEXT_S, wall=WALL)
    assert world.scans == ["17"]                                    # still scanning: wait
    world.acts = []
    world.libs[1]["last_scanned"] = WALL                            # TV finished
    e._scan_keeper(UP, now=9000.0, wall=WALL)
    assert world.scans == ["17", "1"]
    world.libs[0]["last_scanned"] = WALL
    e._scan_keeper(UP, now=20000.0, wall=WALL)
    assert world.scans == ["17", "1"]       # the rest is fresh, not on the mount, or was never scanned


def test_a_scan_cut_off_again_is_retried_after_an_hour(world):
    world.libs = [world.libs[1]]
    world.e._scan_keeper(UP, now=1000.0, wall=WALL)
    world.e._scan_keeper(UP, now=1000.0 + eng_mod.RESCAN_RETRY_S / 2, wall=WALL)
    assert world.scans == ["17"]
    world.e._scan_keeper(UP, now=1000.0 + 2 * eng_mod.RESCAN_RETRY_S, wall=WALL)
    assert world.scans == ["17", "17"]


def test_scan_cut_by_a_mount_reset_is_not_taken_for_finished(world, monkeypatch):
    """2026-12-25 18:30: the reset cut the TV scan off, Plex stamped it finished 35 s later."""
    world.libs = [world.libs[1]]
    monkeypatch.setattr(scancut.time, "time", lambda: WALL)
    world.e._plan_redo(0.0, sections={"17"})
    world.libs[0]["last_scanned"] = WALL + 35
    e = eng_mod.Engine(on_event=world.events.append)                # the watcher was restarted meanwhile
    e._rescan["next"] = 0.0
    e._scan_keeper(UP, now=1000.0, wall=WALL + 900)
    assert world.scans == ["17"] and "its last scan was cut off" in world.events[-1]
    e._scan_keeper(UP, now=1000.0 + 2 * eng_mod.RESCAN_RETRY_S, wall=WALL + 2 * H)
    assert world.scans == ["17", "17"]                              # no real scan since: again
    world.libs[0]["last_scanned"] = WALL + 3 * H                    # now it finished
    e._scan_keeper(UP, now=50000.0, wall=WALL + 4 * H)
    assert world.scans == ["17", "17"] and scancut.load() == {}


def test_a_broken_note_is_ignored(world):
    scancut.STATE.write_text("[1, 2", encoding="utf-8")
    world.e._scan_keeper(UP, now=1000.0, wall=WALL)
    assert world.scans == ["17"]


def test_waits_for_viewers_but_not_for_ever(world):
    world.watching = 1
    world.libs = [world.libs[0]]                                    # 22 h: less than two intervals
    world.e._scan_keeper(UP, now=1000.0, wall=WALL)
    assert world.scans == []
    world.e._scan_keeper(UP, now=9000.0, wall=WALL + 3 * H)         # 25 h
    assert world.scans == ["1"]


@pytest.mark.parametrize("why", ["setting", "plex_off", "interval_unknown", "outage", "redo", "restore", "down",
                                 "mount", "plex_silent"])
def test_stays_out_of_the_way(world, why):
    st, e = {"plex": {"reachable": True}, "mount": {"healthy": True}}, world.e
    if why == "setting":
        world.settings = {"plex_rescan": "off"}
    elif why == "plex_off":                                         # switched off in Plex by its owner
        world.prefs["ScheduledLibraryUpdatesEnabled"] = {"value": "0"}
    elif why == "interval_unknown":
        world.prefs = {}
    elif why == "outage":
        e._shield["lost"] = 5.0
    elif why == "redo":
        e._hung["redo"] = {"sections": {"17"}}
    elif why == "restore":
        e._restore["thread"] = types.SimpleNamespace(is_alive=lambda: True)
    elif why == "down":
        st["plex"]["reachable"] = False
    elif why == "mount":
        st["mount"]["healthy"] = False
    else:
        world.acts = None
    e._scan_keeper(st, now=1000.0, wall=WALL)
    assert world.scans == []
