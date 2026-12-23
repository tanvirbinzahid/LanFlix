"""Films Plex hid because a scan ran while the network was away (2026-12-20): stop scans in
an outage (engine._scan_shield) and bring hidden files back (app/restore.py). Plex is faked."""
import errno
import sqlite3
import time

import pytest

from app import engine as eng_mod
from app import plexhealth as ph
from app import (
    plexm,  # imported before a test pretends to be Linux (its paths are built at import)
    restore,
)

M = "/srv/media-mount"


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(restore, "STATE", tmp_path / "restore.json")
    monkeypatch.setattr(restore, "DATA_DIR", tmp_path)
    monkeypatch.setattr(eng_mod, "EVENTS_LOG", tmp_path / "events.log")
    monkeypatch.setattr(eng_mod, "load", lambda *a, **k: {"plex_restore": "on"})
    return tmp_path


def make_db(files, roots=((1, f"{M}/English Movies"), (1, f"{M}/English Movies (1080p)"),
                          (17, f"{M}/TV-WEB-Series/TV Series A-L"))):
    """files: [(section, path, hidden)]"""
    con = sqlite3.connect(":memory:", check_same_thread=False)
    con.text_factory = restore._text
    con.execute("create table section_locations (library_section_id integer, root_path text)")
    con.execute("create table media_items (id integer, library_section_id integer)")
    con.execute("create table media_parts (id integer, media_item_id integer, file text, deleted_at integer)")
    con.executemany("insert into section_locations values (?,?)", roots)
    for n, (sec, f, hid) in enumerate(files):
        con.execute("insert into media_items values (?,?)", (n, sec))
        con.execute("insert into media_parts values (?,?,cast(? as text),?)", (n, n, f, 1 if hid else None))
    return con


class FakePlex:
    """Un-hides what is on the 'server' when its folder is scanned, a few polls later."""

    def __init__(self, con, server, polls=2, cancel_first=0):
        self.con, self.server, self.polls = con, server, polls
        self.scans, self.left, self.path, self.cancel = [], 0, None, cancel_first

    def scan(self, section, path):
        self.scans.append((section, path))
        self.left, self.path = self.polls, path
        return True

    def scanning(self):
        if self.path is None:
            return False
        self.left -= 1
        if self.left > 0:
            return True
        if self.cancel:                               # cancelled before it changed anything
            self.cancel -= 1
        else:
            for (f,) in self.con.execute("select file from media_parts").fetchall():
                if f.startswith(self.path + "/") and f in self.server:
                    self.con.execute("update media_parts set deleted_at=null where file=?", (f,))
        self.path = None
        return False


def run(con, plex, server, **kw):
    ev, clock = [], [0.0]

    def sleep(s):
        clock[0] += s
    kw.setdefault("tried", {})
    r = restore.run(ev.append, M, con=con, scan=plex.scan, scanning=plex.scanning, sleep=sleep,
                    clock=lambda: clock[0], look=lambda f: f in server, **kw)
    return r, ev


def films(year, n, start=0):
    return [f"{M}/English Movies/({year})/Film {i} ({year})/film{i}.mkv" for i in range(start, start + n)]


def test_hidden_films_that_are_on_the_server_come_back(sandbox):
    a, b, shown = films(2019, 150), films(2020, 40), films(2021, 5)
    con = make_db([(1, f, True) for f in a + b] + [(1, f, False) for f in shown])
    server = set(a + b + shown)
    plex = FakePlex(con, server)
    r, ev = run(con, plex, server)
    assert plex.scans == [("1", f"{M}/English Movies/(2019)"), ("1", f"{M}/English Movies/(2020)")]  # biggest first
    assert r == {"hidden": 0, "back": 190, "restored": 190, "folders": 2}
    assert "190 files are marked missing" in ev[0] and "150 of 150" in ev[1] and "190 files are back" in ev[-1]
    assert restore.load_state()["restored"] == 190 and restore.load_state()["running"] == ""


def test_really_deleted_files_stay_hidden_and_are_not_asked_again_all_day(sandbox):
    con = make_db([(1, f, True) for f in films(2019, 30)])
    plex, tried = FakePlex(con, set()), {}
    r, ev = run(con, plex, set(), tried=tried)
    assert plex.scans == [] and ev == [] and r["hidden"] == 30 and r["back"] == 0
    assert list(tried) == [f"{M}/English Movies/(2019)"]
    asked = []
    restore.run(ev.append, M, con=con, scan=plex.scan, scanning=plex.scanning, tried=tried,
                sleep=lambda s: None, clock=lambda: 3600.0, look=lambda f: asked.append(f) or False)
    assert asked == []


def test_few_hidden_files_rescan_only_their_own_folders(sandbox):
    two = films(2014, 2)
    con = make_db([(1, f, True) for f in two] + [(1, f, False) for f in films(2014, 600, 10)])
    plex = FakePlex(con, set(two))
    run(con, plex, set(two))
    assert sorted(p for _, p in plex.scans) == [f.rsplit("/", 1)[0] for f in two]       # not all of (2014)


def test_dead_server_is_asked_once_and_tried_again_next_time(sandbox):
    con = make_db([(1, f, True) for y in range(2010, 2020) for f in films(y, 20)])
    asked, tried = [], {}
    restore.run(lambda m: None, M, con=con, scan=lambda *a: True, scanning=lambda: False, tried=tried,
                sleep=lambda s: None, look=lambda f: asked.append(f))                    # None = no answer
    assert len(asked) == 1 and tried == {}


def test_cancelled_folder_scan_is_repeated(sandbox):
    a = films(2019, 20)
    con = make_db([(1, f, True) for f in a])
    plex = FakePlex(con, set(a), cancel_first=2)                    # playback stopped it twice
    r, _ = run(con, plex, set(a))
    assert len(plex.scans) == 3 and r["restored"] == 20


def test_waits_while_the_network_or_mount_is_away(sandbox):
    a, waits = films(2019, 20), iter([True, True, True])
    con = make_db([(1, f, True) for f in a])
    plex = FakePlex(con, set(a))
    seen = []

    def hold():
        h = next(waits, False)
        if h:
            seen.append(len(plex.scans))
        return h
    r, _ = run(con, plex, set(a), hold=hold)
    assert seen == [0, 0, 0] and r["restored"] == 20                # no scan before the hold ended


def test_odd_file_names_and_folders_outside_the_library(sandbox):
    bad = (f"{M}/English Movies/(2022)/Rowdy ".encode() + b"720p\x96- x264/a.mkv")
    pct = f"{M}/English Movies/(2022)/100% Wolf_x/a.mkv"
    gone = f"{M}/Old Folder/x/a.mkv"                                # no longer a library folder
    con = make_db([(1, bad, True), (1, pct, True), (1, gone, True)])
    server = {bad.decode("utf-8", "surrogateescape"), pct}
    plex = FakePlex(con, server)
    # the fake un-hides by path; give it the raw bytes for the odd one
    orig = plex.scanning

    def scanning():
        p = plex.path
        r = orig() if not (p and "\udc96" in p) else False
        if p and "\udc96" in p:
            con.execute("update media_parts set deleted_at=null where file = cast(? as text)", (bad,))
            plex.path = None
        return r
    plex.scanning = scanning
    r, ev = run(con, plex, server)
    assert r["restored"] == 2 and r["hidden"] == 1 and len(plex.scans) == 2
    assert restore.count_hidden(con, bad.decode("utf-8", "surrogateescape").rsplit("/", 1)[0]) == 0
    "".join(ev).encode("utf-8")                                     # log lines are always writable


def test_like_escapes_wildcards(sandbox):
    con = make_db([(1, f"{M}/English Movies/(2019)/a_b/x.mkv", True), (1, f"{M}/English Movies/(2019)/aXb/x.mkv", True)])
    assert restore.count_hidden(con, f"{M}/English Movies/(2019)/a_b") == 1


# ── is the network there? ──
class _Sock:
    err = None

    def __init__(self, *a):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def connect(self, addr):
        if self.err:
            raise OSError(self.err, "x")


def test_has_route(monkeypatch):
    monkeypatch.setattr(restore.socket, "socket", _Sock)
    assert restore.has_route(["172.16.50.7"])
    monkeypatch.setattr(_Sock, "err", errno.ENETUNREACH)
    assert not restore.has_route(["172.16.50.7", "172.16.50.14"])
    monkeypatch.setattr(_Sock, "err", errno.EPERM)                  # not an outage: don't stop scans for it
    assert restore.has_route(["172.16.50.7"])


def test_source_ips_come_from_the_mount(monkeypatch):
    from app import rclone, remotes
    monkeypatch.setattr(restore, "_hosts", {"at": -1e18, "ips": []})
    monkeypatch.setattr(rclone, "current_remote", lambda: "DhakaFlixAll:")
    monkeypatch.setattr(remotes, "source_tree", lambda r: {"rows": [
        {"url": "http://172.16.50.7/DHAKA-FLIX-7/"}, {"url": "http://index.circleftp.net/FILE/"}, {"url": ""}]})
    assert restore.source_ips() == ["172.16.50.7"]
    monkeypatch.setattr(restore, "_hosts", {"at": -1e18, "ips": []})
    monkeypatch.setattr(remotes, "source_tree", lambda r: 1 / 0)
    assert restore.source_ips() == ["1.1.1.1"]                      # never without something to ask


# ── the watcher ──
SCAN = [{"uuid": "u", "type": "library.update.section", "title": "Scanning Movies", "subtitle": "", "progress": 5,
         "section": "1"}]


@pytest.fixture
def engine(sandbox, monkeypatch):
    monkeypatch.setattr(eng_mod.os, "name", "posix")
    ev = []
    e = eng_mod.Engine(heal=True, on_event=ev.append)
    calls = []
    monkeypatch.setattr(ph, "cancel_refresh", lambda: calls.append("cancel") or {"ok": True, "msg": "cancelled"})
    monkeypatch.setattr(ph, "activities", lambda: SCAN)

    class T:                                                        # threads run at once
        def __init__(self, target=None, **k):
            self.target = target

        def start(self):
            self.target()

        def is_alive(self):
            return False
    monkeypatch.setattr(eng_mod.threading, "Thread", T)
    return e, ev, calls


def test_outage_stops_scans_at_once_and_starts_them_again(engine):
    e, ev, calls = engine
    e._scan_shield(now=100.0, online=lambda: True)
    assert calls == [] and ev == []
    e._scan_shield(now=102.0, online=lambda: False)
    assert calls == ["cancel"] and "Network gone" in ev[-1]         # on the first step without a route
    e._scan_shield(now=104.0, online=lambda: False)
    assert calls == ["cancel"]                                      # checked every 5 s, not every step
    e._scan_shield(now=108.0, online=lambda: False)
    assert calls == ["cancel", "cancel"] and len(ev) == 1           # Plex started another: stopped too, said once
    e._restore["next"] = 1e9
    e._scan_shield(now=700.0, online=lambda: True)
    assert "Network back after 10 min" in ev[-1]
    assert e._hung["redo"]["sections"] == {"1"}                     # the library that was scanning follows ...
    assert e._restore["next"] == 700.0 + eng_mod.RESTORE_AFTER_S < e._hung["redo"]["at"]   # ... hidden films first


def test_outage_with_no_scan_running_cancels_nothing(engine, monkeypatch):
    e, ev, calls = engine
    monkeypatch.setattr(ph, "activities", lambda: [])
    e._scan_shield(now=1.0, online=lambda: False)
    e._scan_shield(now=60.0, online=lambda: True)
    assert calls == [] and e._hung["redo"] is None and "Network back after 59 s" in ev[-1]


def test_restore_waits_for_network_mount_actions_and_playback(engine):
    e, _, _ = engine
    assert e._restore_hold() is False
    e._shield["lost"] = 5.0
    assert e._restore_hold() is True
    e._shield["lost"] = None
    e._guard_cancel = time.monotonic()                              # a film was just started
    assert e._restore_hold() is True


def test_watcher_runs_the_restore_on_schedule(engine, monkeypatch, tmp_path):
    from app import artwork as art
    e, ev, _ = engine
    db = tmp_path / "x.db"
    db.write_text("")
    ran = []
    monkeypatch.setattr(art, "db_path", lambda: str(db))
    monkeypatch.setattr(plexm, "_plex_is_local", lambda: True)
    monkeypatch.setattr(restore, "run", lambda *a, **k: ran.append(1) or {})
    ok = {"plex": {"reachable": True}, "mount": {"healthy": True}}
    e._restore["next"] = 100.0
    e._restore_hidden(ok, now=50.0)
    assert ran == []
    e._restore_hidden({**ok, "mount": {"healthy": False}}, now=100.0)
    assert ran == []
    e._restore["next"] = 100.0
    e._restore_hidden(ok, now=101.0)
    e._restore_hidden(ok, now=102.0)
    assert ran == [1]                                               # once per RESTORE_EVERY_S
    monkeypatch.setattr(restore, "run", lambda *a, **k: 1 / 0)
    e._restore["next"] = 0.0
    e._restore_hidden(ok, now=5000.0)
    assert "Restore of hidden films stopped: ZeroDivisionError" in ev[-1]


def test_full_scan_waits_until_hidden_films_are_back(engine, monkeypatch):
    e, _, _ = engine
    issued = []
    monkeypatch.setattr(ph, "activities", lambda: [])
    monkeypatch.setattr(ph, "issue_refresh", lambda s, force: issued.append(s) or {"ok": True, "sections": s, "msg": ""})
    monkeypatch.setattr(ph, "refresh_marker", lambda: None)
    e._plan_redo(0.0, sections={"1"})

    class Alive:
        def is_alive(self):
            return True
    e._restore["thread"] = Alive()
    e._redo_stopped(eng_mod.REDO_AFTER_S + 1)
    assert issued == [] and e._hung["redo"]
    e._restore["thread"] = None
    e._redo_stopped(eng_mod.REDO_AFTER_S + 2)
    assert issued == [["1"]]


def test_mount_reset_stops_a_running_scan_first(engine, monkeypatch):
    from app import rclone
    e, _, calls = engine
    monkeypatch.setattr(rclone, "fuse_abort", lambda m: calls.append("abort") or True)
    monkeypatch.setattr(rclone, "current_mount", lambda: M)
    monkeypatch.setattr(rclone.RcloneManager, "restart", staticmethod(lambda timeout: calls.append("restart") or {"ok": True}))
    e._reset_mount("remount_hung")
    assert calls == ["cancel", "abort", "restart"]


def test_log_keeps_real_news_only(sandbox):
    def st(mount, plex=True):
        return {"health": {"state": mount}, "plex": {"reachable": plex}}
    ev = []
    e = eng_mod.Engine(heal=True, on_event=ev.append)
    for s in ("ok", "slow", "degraded", "slow", "degraded", "ok"):
        e._edges(st(s))
    assert [x[21:] for x in ev] == ["Mount health: ok -> slow", "Mount health: degraded -> ok"]
    seen = []
    d = eng_mod.Engine(heal=False, on_event=seen.append)            # a dashboard beside the watcher
    d._edges(st("ok"))
    d._edges(st("disconnected", plex=False))
    assert seen == []                                               # the watcher writes it, once
