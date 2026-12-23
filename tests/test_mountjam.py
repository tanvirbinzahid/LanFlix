"""Mount-jam detection, storage-error reporting, cancel retry, dashboard layout
(2026-12-11: rclone held 93,092 unanswered requests while the listing probe
said "healthy"; the SD card logged 6,196 F2FS errors nobody saw)."""
import os
import time

import pytest

from app import health


def test_classify_jammed_beats_a_good_listing():
    # the listing answers from rclone's memory - the waiting counter is the truth
    assert health.classify(True, False, True, 19, 3.0, fuse_waiting=93092) == health.JAMMED
    assert health.classify(True, False, True, 19, 3.0, fuse_waiting=40) == health.OK
    assert health.classify(True, False, True, 19, 3.0, fuse_waiting=None) == health.OK
    assert health.explain(health.JAMMED)["title"] == "MOUNT STUCK"


@pytest.mark.skipif(os.name == "nt", reason="Linux mountinfo paths")
def test_fuse_conn_id_from_mountinfo(tmp_path):
    from app.rclone import fuse_conn_id
    mi = tmp_path / "mountinfo"
    mi.write_text(
        "36 25 0:72 / /srv/media-mount rw,nosuid,nodev - fuse.rclone DhakaFlixAll: rw,user_id=0\n"
        "37 25 179:33 / /var/lib/plex rw - f2fs /dev/block/dm-9 rw\n"
        "38 25 0:80 / /srv/my\\040films rw - fuse.rclone X: rw\n", encoding="utf-8")
    assert fuse_conn_id("/srv/media-mount", str(mi)) == "72"
    assert fuse_conn_id("/srv/my films", str(mi)) == "80"
    assert fuse_conn_id("/var/lib/plex", str(mi)) is None          # not FUSE
    assert fuse_conn_id("/nowhere", str(mi)) is None


def test_parse_fs_errors_counts_per_device():
    from app.posix import parse_fs_errors
    log = "\n".join([
        "[432338.859023] F2FS-fs (dm-9): inconsistent node block, nid:269084",
        "[432340.152969] F2FS-fs (dm-9): inconsistent node block, nid:269150",
        "[432341.000000] EXT4-fs error (device sda1): ext4_find_entry:1455: reading directory",
        "[432342.000000] Buffer I/O error on dev mmcblk1p2, logical block 0",
        "[432343.000000] wlan0: connected",
        "[    6.535136] F2FS-fs (dm-41): Mounted with checkpoint version = 62ec9c34",
        "[    6.400896] F2FS-fs (dm-41): Using encoding defined by superblock: utf8-12.1.0 with flags 0x2",
        "[    6.401755] F2FS-fs (dm-41): Reduce reserved blocks for root = 26124",
        "[    7.000000] EXT4-fs (sda1): mounted filesystem with ordered data mode",
    ])
    r = parse_fs_errors(log)
    assert r["count"] == 2 and r["dev"] == "dm-9" and "inconsistent node block" in r["sample"]
    assert parse_fs_errors("\n".join(log.splitlines()[-4:])) == {"count": 0}   # mount notices only
    assert parse_fs_errors("[1.0] all good\n") == {"count": 0}


def test_folder_report_ignores_other_computers_paths(tmp_path):
    from app.util import library_folder_report
    here = tmp_path / "films"
    here.mkdir()
    other = "E:\\Movies" if os.name != "nt" else "/srv/media-mount/Movies"
    gone = str(tmp_path / "gone")
    rep = library_folder_report([{"title": "Movies", "paths": [str(here), other]},
                                 {"title": "TV", "paths": [gone]}])
    assert rep["Movies"] == {"missing": [], "foreign": [other], "unknown": False}
    assert rep["TV"]["missing"] == [gone]


def test_folder_report_times_out_as_unknown(monkeypatch, tmp_path):
    from app import util
    monkeypatch.setattr(util.os.path, "isdir", lambda p: time.sleep(2) or True)
    p = str(tmp_path) if os.name != "nt" else "C:\\x"
    rep = util.library_folder_report([{"title": "M", "paths": [p]}], timeout=0.2)
    assert rep["M"]["unknown"] is True and rep["M"]["missing"] == []   # never "missing" on a timeout


class _FakeEngine:
    pass


def _engine(monkeypatch):
    from app import engine as eng
    e = eng.Engine(heal=True)
    events = []
    monkeypatch.setattr(e, "event", events.append)
    return e, events


def test_jam_is_reset_after_grace_not_before(monkeypatch):
    from app import engine as eng
    from app import rclone
    e, events = _engine(monkeypatch)
    calls = []
    monkeypatch.setattr(e, "run_action", lambda name, fn, done=None: calls.append(name) or True)
    monkeypatch.setattr(eng, "load", lambda: {"auto_heal": True})
    rclone.RcloneManager._stop_intent.clear()
    st = {"health": {"state": "jammed", "fuse_waiting": 93092}}
    t = [1000.0]
    monkeypatch.setattr(eng.time, "monotonic", lambda: t[0])
    e._auto_heal(st)
    assert calls == []                                  # not on the first sight
    t[0] += eng.JAM_HEAL_S + 1
    e._auto_heal(st)
    assert calls == ["remount_jam"] and "93,092" in events[-1]
    t[0] += 1
    e._auto_heal({"health": {"state": "ok"}})           # recovered: the clock resets
    assert e._jam_since is None


def test_failed_cancel_is_retried_and_not_recorded_as_paused(monkeypatch):
    from app import engine as eng
    from app import plexhealth as ph
    e, events = _engine(monkeypatch)
    marker = {"sections": ["1"], "paused": False}
    saved = []
    monkeypatch.setattr(ph, "refresh_marker", lambda: dict(marker))
    monkeypatch.setattr(ph, "save_refresh_marker", lambda m: saved.append(m))
    monkeypatch.setattr(ph, "metadata_active", lambda acts: True)
    monkeypatch.setattr(ph, "background_work", lambda acts: True)
    monkeypatch.setattr(ph, "summarize", lambda acts: "Updating Metadata x3")
    answers = [{"ok": False, "msg": "cancel refused: Connection error: timed out"},
               {"ok": False, "msg": "cancel refused: Connection error: timed out"},
               {"ok": True, "msg": "cancelled"}]
    monkeypatch.setattr(ph, "cancel_refresh", lambda: answers.pop(0))
    monkeypatch.setattr(eng, "_refresh_while_watching", lambda: False)
    res = {"blocked": 0, "sessions": 1}
    now = 5000.0
    e._write_guard(res, [{}], now)
    # not recorded as paused - only that a cancel was tried (it may still land late)
    assert not any(s.get("paused") for s in saved) and saved[-1].get("cancel_tried")
    assert "retrying every minute" in events[-1]
    e._write_guard(res, [{}], now + 1)                  # inside the retry gap: nothing
    assert len(answers) == 2
    e._write_guard(res, [{}], now + eng.CANCEL_RETRY_S + 1)
    assert not any(s.get("paused") for s in saved) and len(events) == 1   # 2nd failure not repeated
    e._write_guard(res, [{}], now + 2 * eng.CANCEL_RETRY_S + 2)
    assert saved and saved[-1]["paused"] is True
    assert any("after 3 tries" in x for x in events)


def test_storage_warning_once_then_hourly_when_growing(monkeypatch):
    from app import engine as eng
    e, events = _engine(monkeypatch)
    fs = {"count": 206, "dev": "dm-9", "mount": "/var/lib/plexmediaserver", "sample": "F2FS-fs (dm-9): x"}
    e._storage_check(fs, 100.0)
    assert len(events) == 1 and "206" in events[0] and "/var/lib/plexmediaserver" in events[0]
    e._storage_check({**fs, "count": 300}, 200.0)       # grew, but within the hour
    assert len(events) == 1
    e._storage_check({**fs, "count": 300}, 100.0 + eng.FS_NOTE_S + 1)   # same count: quiet
    assert len(events) == 1
    e._storage_check({**fs, "count": 6196}, 100.0 + eng.FS_NOTE_S + 2)
    assert len(events) == 2 and "6,196" in events[1]


@pytest.mark.parametrize("width", [40, 50, 80, 99, 100, 140])
def test_dashboard_fits_every_width(width):
    from app import tui
    st = {"health": {"state": "jammed", "title": "MOUNT STUCK", "why": "x " * 80, "fuse_waiting": 93092,
                     "cache": {"used_gb": 9.99, "limit_gb": 10.0, "pct": 99.9}},
          "rclone": {"running": True}, "mount": {"healthy": False},
          "plex": {"reachable": True, "running": True, "perf": {"state": "busy", "db_ms": 2862,
                                                               "busy_with": "Updating Metadata x3"},
                   "libraries": [{"title": "A very long library title indeed", "count": "16889"}]},
          "link": {"remote": "DhakaFlixAll:", "target": "/srv/media-mount"},
          "system": {"cpu_pct": 55, "memory": {"used_pct": 72}, "uptime_hours": 3, "hostname": "h",
                     "storage": {"count": 6196, "dev": "dm-9", "mount": "/var/lib/plexmediaserver"}},
          "_prefetch": {"t": time.time(), "streams": [{"title": "Poor Things", "pos": 0, "cached_to": 90 << 20,
                                                      "need_bps": 300000, "speed_bps": 1700000}]}}
    ev = ["2026-12-11 17:10:13  Mount stuck: rclone has not answered 93,092 file requests " + "y" * 200]
    rows = tui.render(st, width, ev)
    text = "\n".join("".join(t for t, _ in r) for r in rows)
    for s in ("MOUNT STUCK", "93,092", "Poor Things", "6,196", "NOW PLAYING", "EVENTS"):
        assert s in text, (width, s)
    for r in rows[1:]:
        assert sum(len(t) for t, _ in r) <= max(40, width), (width, "".join(t for t, _ in r))


def test_stuck_reads_reset_after_5_min_when_nobody_watches(monkeypatch):
    from app import engine as E
    from app import plexhealth, rclone
    e = E.Engine.__new__(E.Engine)
    e._stuck = {"since": None, "next": 0.0, "last": -1e18, "noted": False}
    e._busy = False
    e.events, resets = [], []
    e.event = e.events.append
    e._reset_mount = resets.append
    viewers = {"n": 1}
    monkeypatch.setattr(plexhealth, "sessions", lambda: viewers["n"])
    monkeypatch.setattr(rclone.RcloneManager, "stopped_by_user", staticmethod(lambda: False))
    st = lambda w, state="ok": {"health": {"fuse_waiting": w, "state": state}}   # noqa: E731
    e._stuck_reads(st(860), now=0.0)
    e._stuck_reads(st(860), now=E.STUCK_HEAL_S - 1)
    assert not resets and not e.events                       # not 5 min yet
    e._stuck_reads(st(860), now=E.STUCK_HEAL_S + 1)          # someone watching: wait, say it once
    e._stuck_reads(st(860), now=E.STUCK_HEAL_S + 1 + E.STUCK_CHECK_S)
    assert not resets and len(e.events) == 1 and "the reset waits until they stop" in e.events[0]
    viewers["n"] = 0
    e._stuck_reads(st(860), now=E.STUCK_HEAL_S + 2 + 2 * E.STUCK_CHECK_S)
    assert resets == ["remount_stuck"] and "860 reads stuck" in e.events[-1]
    t0 = E.STUCK_HEAL_S + 2 + 2 * E.STUCK_CHECK_S
    for dt_ in (60, E.STUCK_HEAL_S + 120):                   # still stuck: not again within 30 min
        e._stuck_reads(st(500), now=t0 + dt_)
    assert resets == ["remount_stuck"]
    e._stuck_reads(st(500), now=t0 + E.STUCK_EVERY_S + 1)
    assert resets == ["remount_stuck"] * 2


def test_stuck_reads_ignores_short_bursts_and_the_big_jam(monkeypatch):
    from app import engine as E
    from app import plexhealth, rclone
    e = E.Engine.__new__(E.Engine)
    e._stuck = {"since": None, "next": 0.0, "last": -1e18, "noted": False}
    e._busy = False
    e.events, resets = [], []
    e.event = e.events.append
    e._reset_mount = resets.append
    monkeypatch.setattr(plexhealth, "sessions", lambda: 0)
    monkeypatch.setattr(rclone.RcloneManager, "stopped_by_user", staticmethod(lambda: False))
    st = lambda w, state="ok": {"health": {"fuse_waiting": w, "state": state}}   # noqa: E731
    e._stuck_reads(st(150), now=0.0)
    e._stuck_reads(st(40), now=200.0)                        # dropped below: the clock restarts
    e._stuck_reads(st(150), now=310.0)
    e._stuck_reads(st(150), now=500.0)
    assert not resets
    e._stuck_reads(st(5000, "jammed"), now=9000.0)           # the jam alarm handles that one
    e._stuck_reads(st(None), now=9500.0)                     # Windows / unreadable counter
    assert not resets and e._stuck["since"] is None
    monkeypatch.setattr(rclone.RcloneManager, "stopped_by_user", staticmethod(lambda: True))
    e._stuck_reads(st(150), now=10000.0)
    e._stuck_reads(st(150), now=10000.0 + E.STUCK_HEAL_S + 1)
    assert not resets                                        # mount stopped on purpose
    from app import config
    monkeypatch.setattr(rclone.RcloneManager, "stopped_by_user", staticmethod(lambda: False))
    monkeypatch.setattr(E, "load", lambda refresh=False: {**config.DEFAULTS, "auto_heal": False})
    e._stuck_reads(st(150), now=20000.0)
    e._stuck_reads(st(150), now=20000.0 + E.STUCK_HEAL_S + 1)
    assert not resets                                        # auto-heal switched off
    monkeypatch.setattr(E, "load", lambda refresh=False: dict(config.DEFAULTS))
    e._stuck_reads(st(150), now=20000.0 + E.STUCK_HEAL_S + 2)
    assert resets == ["remount_stuck"]


# ── a few reads hung for minutes (2026-12-15, BDFlix4 down) ───────────────
def _hung_engine(monkeypatch, viewers=0):
    from app import engine as E
    from app import plexhealth, rclone
    e = E.Engine.__new__(E.Engine)
    e._hung = {"seen": {}, "next": 0.0, "noted": set(), "redo": None}
    e._restore = {"next": 1e18, "thread": None, "tried": {}}
    e._busy = False
    from types import SimpleNamespace
    e.health = SimpleNamespace(reconnecting=False)
    monkeypatch.setattr(plexhealth, "activities", lambda: [])
    e.events, resets, killed = [], [], []
    e.event = e.events.append
    e._reset_mount = resets.append
    monkeypatch.setattr(E.os, "name", "posix")
    monkeypatch.setattr(plexhealth, "sessions", lambda: viewers)
    monkeypatch.setattr(rclone.RcloneManager, "stopped_by_user", staticmethod(lambda: False))
    from pathlib import PurePosixPath
    monkeypatch.setattr(rclone, "current_mount", lambda: PurePosixPath("/srv/media-mount"))   # a Path, as live
    return E, e, resets, killed


F = "/srv/media-mount/BDFlix4/Dhallywood (Bangladeshi)/2026/Annapurna (2025)/Annapurna (2025) 720p.mp4"


def test_hung_matcher_is_killed_after_10_min_even_while_watching(monkeypatch):
    E, e, resets, killed = _hung_engine(monkeypatch, viewers=1)
    rows = [{"pid": 15498, "comm": "Plex Media Scan", "file": F, "rchar": 5000}]
    for t in range(0, int(E.HUNG_READ_S) + 1, int(E.HUNG_CHECK_S)):
        e._hung_readers({}, now=float(t), scan=lambda m: rows, kill=killed.append)
    assert killed == [15498] and not resets
    assert "BDFlix4" in e.events[-1] and "stopped them" in e.events[-1]


def test_killed_but_frozen_helper_gets_a_mount_reset_not_another_kill(monkeypatch):
    # 2026-12-24: six matchers with SIGKILL pending for 35 min, "stopped" again every 10 min
    E, e, resets, killed = _hung_engine(monkeypatch, viewers=0)
    rows = [{"pid": 11952, "comm": "Plex Media Scan", "file": F, "rchar": 5000}]
    t = 0.0
    while t <= E.HUNG_READ_S + E.UNDEAD_S + 2 * E.HUNG_CHECK_S:
        e._hung_readers({}, now=t, scan=lambda m: rows, kill=killed.append)
        t += E.HUNG_CHECK_S
    assert killed == [11952] and resets == ["remount_hung"]
    assert "stopped them" in e.events[0] and "resetting the mount" in e.events[1] and len(e.events) == 2
    while t <= 3 * E.HUNG_READ_S:                       # it even survived the reset: again, but not every minute
        e._hung_readers({}, now=t, scan=lambda m: rows, kill=killed.append)
        t += E.HUNG_CHECK_S
    assert killed == [11952] and len(resets) == 2


def test_frozen_helper_waits_for_viewers_and_a_dead_one_is_forgotten(monkeypatch):
    E, e, resets, killed = _hung_engine(monkeypatch, viewers=1)
    rows = [{"pid": 7, "comm": "Plex Media Scan", "file": F, "rchar": 1}]
    for i in range(16):
        e._hung_readers({}, now=i * E.HUNG_CHECK_S, scan=lambda m: rows, kill=killed.append)
    assert killed == [7] and not resets and "waits until they stop" in e.events[-1]
    e._hung_readers({}, now=16 * E.HUNG_CHECK_S, scan=lambda m: [], kill=killed.append)       # it died after all
    assert e._hung["killed"] == {}


def test_slow_but_moving_read_is_left_alone(monkeypatch):
    E, e, resets, killed = _hung_engine(monkeypatch)
    for i, t in enumerate(range(0, int(E.HUNG_READ_S) * 2, int(E.HUNG_CHECK_S))):
        rows = [{"pid": 7, "comm": "Plex Media Scan", "file": F, "rchar": 1000 + i}]   # moves
        e._hung_readers({}, now=float(t), scan=lambda m, r=rows: r, kill=killed.append)
    assert not killed and not resets and not e.events


def test_hung_plex_server_read_resets_mount_only_when_nobody_watches(monkeypatch):
    E, e, resets, killed = _hung_engine(monkeypatch, viewers=1)
    rows = [{"pid": 10235, "comm": "Plex Media Serv", "file": F, "rchar": 9}]
    for t in range(0, int(E.HUNG_READ_S) + 3 * int(E.HUNG_CHECK_S), int(E.HUNG_CHECK_S)):
        e._hung_readers({}, now=float(t), scan=lambda m: rows, kill=killed.append)
    assert not killed and not resets and len(e.events) == 1 and "waits" in e.events[0]
    from app import plexhealth
    monkeypatch.setattr(plexhealth, "sessions", lambda: 0)
    e._hung_readers({}, now=E.HUNG_READ_S + 10 * E.HUNG_CHECK_S, scan=lambda m: rows, kill=killed.append)
    assert resets == ["remount_hung"] and not killed


def test_blocked_readers_reads_proc(tmp_path):
    from app import stuckproc
    p = tmp_path / "proc" / "42"
    (p / "task" / "42").mkdir(parents=True)
    (p / "fd").mkdir()
    (p / "comm").write_text("Plex Media Scan\n")
    (p / "task" / "42" / "status").write_text("Name: x\nState:\tD (disk sleep)\n")
    (p / "io").write_text("rchar: 123\nwchar: 0\n")
    try:
        (p / "fd" / "5").symlink_to(F)
    except OSError:
        import pytest
        pytest.skip("no symlinks here")
    from pathlib import PurePosixPath
    (p / "task" / "42" / "io").write_text("rchar: 123\nwchar: 0\n")
    rows = stuckproc.blocked_readers(PurePosixPath("/srv/media-mount"), proc=str(tmp_path / "proc"))
    assert rows == [{"pid": 42, "tid": 42, "comm": "Plex Media Scan", "file": F, "rchar": 123}]
    (p / "task" / "42" / "stack").write_text("[<0>] mmc_wait_for_req+0x1\n")   # blocked on the SD card
    assert stuckproc.blocked_readers("/srv/media-mount", proc=str(tmp_path / "proc")) == []
    assert stuckproc.source_of(F, "/srv/media-mount") == "BDFlix4"


def test_hung_thread_inside_a_streaming_plex_is_seen(monkeypatch):
    # 2026-12-16: PMS ScannerPipe + 3 analysis threads hung 3 h while the same process streamed Rog
    E, e, resets, killed = _hung_engine(monkeypatch, viewers=1)
    step = {"n": 0}

    def scan(m):
        step["n"] += 1
        return [{"pid": 100, "tid": 101, "comm": "Plex Media Serv", "file": F, "rchar": 5},       # hung
                {"pid": 100, "tid": 102, "comm": "Plex Media Serv", "file": F, "rchar": step["n"]}]  # stream
    for t in range(0, int(E.HUNG_READ_S) + 2 * int(E.HUNG_CHECK_S), int(E.HUNG_CHECK_S)):
        e._hung_readers({}, now=float(t), scan=scan, kill=killed.append)
    assert not killed and not resets and len(e.events) == 1
    assert "1 Plex read(s) hung" in e.events[0] and "waits" in e.events[0]


def test_after_a_hang_fix_what_it_stopped_is_started_again(monkeypatch, tmp_path):
    E, e, resets, killed = _hung_engine(monkeypatch, viewers=0)
    from app import plexhealth as ph
    monkeypatch.setattr(ph, "parallel", lambda: 1)
    acts = {"now": [{"type": "library.update.section", "title": "Scanning Kolkata Bangla Movies",
                     "section": "7"}]}
    monkeypatch.setattr(ph, "activities", lambda: acts["now"])
    issued, items = [], []
    monkeypatch.setattr(ph, "issue_refresh", lambda secs, force: issued.append((tuple(secs), force)) or
                        {"sections": secs})
    monkeypatch.setattr(ph, "refresh_items", lambda ids: items.extend(ids) or len(ids))
    marker = {"sections": ["7", "1"], "names": {"7": "Kolkata Bangla Movies"}, "paused": False}
    monkeypatch.setattr(ph, "refresh_marker", lambda: dict(marker))
    monkeypatch.setattr(ph, "save_refresh_marker", lambda m: marker.update(m))
    rows = [{"pid": 10235, "tid": 11007, "comm": "Plex Media Serv", "file": F, "rchar": 9},
            {"pid": 15298, "tid": 15298, "comm": "Plex Media Scan", "file": F, "rchar": 1, "item": 845015}]
    t = 0.0
    while not resets:
        e._hung_readers({}, now=t, scan=lambda m: rows, kill=killed.append)
        t += E.HUNG_CHECK_S
    assert killed == [15298] and resets == ["remount_hung"] and not issued
    acts["now"] = []                                     # the reset stopped the scan and the refresh
    rows = []
    while t < E.HUNG_READ_S + E.REDO_AFTER_S + 3 * E.HUNG_CHECK_S:
        e._hung_readers({}, now=t, scan=lambda m: rows, kill=killed.append)
        t += E.HUNG_CHECK_S
    assert (("7",), False) in issued and (("7",), True) in issued and items == [845015]
    assert "started again" in e.events[-1] and "scan of Kolkata Bangla Movies" in e.events[-1]
    n = len(issued)
    e._hung_readers({}, now=t + 10 * E.HUNG_CHECK_S, scan=lambda m: [], kill=killed.append)
    assert len(issued) == n                              # once, not every minute


def test_redo_skips_what_is_running_again(monkeypatch):
    E, e, resets, killed = _hung_engine(monkeypatch, viewers=0)
    from app import plexhealth as ph
    monkeypatch.setattr(ph, "activities", lambda: [
        {"type": "library.update.section", "title": "Scanning", "section": "7"},
        {"type": "library.update.item.metadata", "title": "Updating Metadata", "section": None}])
    issued = []
    monkeypatch.setattr(ph, "issue_refresh", lambda secs, force: issued.append(secs) or {"sections": secs})
    monkeypatch.setattr(ph, "refresh_marker", lambda: {"sections": ["7"], "paused": False})
    e._plan_redo(0.0, sections={"7"}, refresh=True)
    e._hung_readers({}, now=E.REDO_AFTER_S + 1, scan=lambda m: [], kill=killed.append)
    assert issued == [] and e._hung["redo"] is None and not e.events


def test_item_of_reads_the_matcher_command_line(tmp_path):
    from app import stuckproc
    (tmp_path / "5").mkdir()
    (tmp_path / "5" / "cmdline").write_bytes(b"/usr/lib/plexmediaserver/Plex Media Scanner\0--match\0"
                                             b"--item\0845015\0--content-type=application/json\0")
    assert stuckproc.item_of(5, proc=str(tmp_path)) == 845015
    assert stuckproc.item_of(6, proc=str(tmp_path)) is None


# ── the watcher keeps the artwork download going (2026-12-18) ──────────────
def _art_engine(monkeypatch, tmp_path, state=None, alive=False, local=True):
    from app import artwork as art
    from app import engine as E
    from app import plexm
    e = E.Engine.__new__(E.Engine)
    e._art = {"next": 0.0, "respawned": -1e18, "db_ok": True}
    e.events = []
    e.event = e.events.append
    monkeypatch.setattr(E.os, "name", "posix")
    monkeypatch.setattr(E, "load", lambda *a, **k: {"artwork_auto": "daily"})
    monkeypatch.setattr(plexm, "_plex_is_local", lambda: local)
    monkeypatch.setattr(art, "STATE", tmp_path / "artwork.json")
    monkeypatch.setattr(art, "STOP", tmp_path / "artwork.stop")
    monkeypatch.setattr(art, "DATA_DIR", tmp_path)
    spawned, started = [], []
    monkeypatch.setattr(art, "spawn", lambda: spawned.append(1) or 4242)
    monkeypatch.setattr(art, "start", lambda secs: started.append(secs) or {"ok": True, "msg": "started"})
    monkeypatch.setattr(art, "alive", lambda pid: alive)
    monkeypatch.setattr(plexm.PlexManager, "libraries", staticmethod(lambda refresh=False: [
        {"key": "1", "title": "Movies", "type": "movie", "count": 18709},
        {"key": "16", "title": "Dhallywood", "type": "movie", "count": 168},
        {"key": "5", "title": "Music", "type": "artist", "count": 3}]))
    if state is not None:
        art.save_state(state)
    return E, e, art, spawned, started


def test_dead_artwork_worker_is_started_again_where_it_stopped(monkeypatch, tmp_path):
    from app import artwork as art0
    st = art0.new_state([("16", "Dhallywood", "movie")])
    st.update(pid=999, checked=5000)
    E, e, art, spawned, started = _art_engine(monkeypatch, tmp_path, st, alive=False)
    e._artwork_keeper(now=0.0, wall=1e9)
    assert spawned == [1] and not started and "started it again" in e.events[-1]
    e._artwork_keeper(now=E.ART_CHECK_S, wall=1e9)          # died again at once: wait, don't loop
    assert spawned == [1]


def test_running_or_stopped_artwork_worker_is_left_alone(monkeypatch, tmp_path):
    from app import artwork as art0
    E, e, art, spawned, started = _art_engine(monkeypatch, tmp_path, art0.new_state([]), alive=True)
    e._artwork_keeper(now=0.0)
    assert not spawned and not started
    E, e, art, spawned, started = _art_engine(monkeypatch, tmp_path, art0.new_state([]), alive=False)
    art.STOP.write_text("x")                                   # the user stopped it
    e._artwork_keeper(now=0.0)
    assert not spawned and not started


def test_finished_run_is_announced_once_and_redone_daily(monkeypatch, tmp_path):
    from app import artwork as art0
    st = art0.new_state([])
    st.update(done=True, updated=1000.0, fixed=114000)
    E, e, art, spawned, started = _art_engine(monkeypatch, tmp_path, st)
    e._artwork_keeper(now=0.0, wall=2000.0)
    assert "finished" in e.events[-1] and not started
    e._artwork_keeper(now=E.ART_CHECK_S, wall=3000.0)
    assert len(e.events) == 1 and not started               # said once
    e._artwork_keeper(now=2 * E.ART_CHECK_S, wall=1000.0 + E.ART_DAILY_S + 1)
    assert started and [s[0] for s in started[0]] == ["16", "1"]   # small libraries first, no music
    assert "daily" in e.events[-1]


def test_no_artwork_state_starts_a_first_pass_and_off_does_nothing(monkeypatch, tmp_path):
    E, e, art, spawned, started = _art_engine(monkeypatch, tmp_path)
    e._artwork_keeper(now=0.0)
    assert started
    E, e, art, spawned, started = _art_engine(monkeypatch, tmp_path)
    monkeypatch.setattr(E, "load", lambda *a, **k: {"artwork_auto": "off"})
    e._artwork_keeper(now=0.0)
    assert not started and not spawned


def test_hang_fix_redoes_an_item_at_most_once_a_day(monkeypatch):
    E, e, resets, killed = _hung_engine(monkeypatch, viewers=0)
    from app import plexhealth as ph
    items = []
    monkeypatch.setattr(ph, "refresh_items", lambda ids: items.extend(ids) or len(ids))
    monkeypatch.setattr(ph, "refresh_marker", lambda: None)
    for k in range(3):                                      # the same dead file hangs again and again
        t = k * 700.0
        e._plan_redo(t, items={845015})
        e._redo_stopped(t + E.REDO_AFTER_S + 1)
    assert items == [845015]
    e._plan_redo(E.REDO_ONCE_S + 5000, items={845015})
    e._redo_stopped(E.REDO_ONCE_S + 5000 + E.REDO_AFTER_S + 1)
    assert items == [845015, 845015]                        # next day: once more


def test_no_plex_database_here_means_no_artwork_worker(monkeypatch, tmp_path):
    E, e, art, spawned, started = _art_engine(monkeypatch, tmp_path)
    del e._art["db_ok"]
    monkeypatch.setattr(art, "db_path", lambda: str(tmp_path / "nope.db"))
    e._artwork_keeper(now=0.0)
    assert not started and not spawned
