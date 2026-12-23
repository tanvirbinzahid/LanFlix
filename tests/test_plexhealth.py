"""Intelligent Plex supervision: probes, busy-cause, tuning plan, crash
recovery, hang vs busy, stuck scans, refresh resume, pressure. No real Plex:
every network call is replaced, decisions are driven with fake samples."""
import time

import pytest

from app import engine as eng_mod
from app import plexhealth as ph

ACTS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<MediaContainer size="3">
<Activity uuid="u1" type="library.update.section" cancellable="0" userID="1" title="Scanning TV SERIES"
 subtitle="Stargate-Atlantis - Season 1" progress="75"><Context librarySectionID="17" /></Activity>
<Activity uuid="u2" type="library.update.item.metadata" cancellable="0" userID="1" title="Updating Metadata"
 subtitle="Dune (2021)" progress="-1"></Activity>
<Activity uuid="u3" type="library.update.item.metadata" cancellable="0" userID="1" title="Updating Metadata"
 subtitle="Dune Drifter (2020)" progress="49"></Activity>
</MediaContainer>"""


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(ph, "STOP_MARKER", tmp_path / "plex.user-stopped")
    monkeypatch.setattr(ph, "REFRESH_MARKER", tmp_path / "plex-refresh.json")
    monkeypatch.setattr(ph, "TUNE_STATE", tmp_path / "plex-tuning.json")
    monkeypatch.setattr(ph, "DATA_DIR", tmp_path)
    monkeypatch.setattr(eng_mod, "EVENTS_LOG", tmp_path / "events.log")
    monkeypatch.setattr(eng_mod, "load", lambda: {"plex_watchdog": True, "auto_heal": True,
                                                   "plex_tuning": True, "plex_scan_interval": "12h",
                                                   "plex_heavy_hours": "1-7"})
    return tmp_path


def make_engine(**kw):
    events = []
    e = eng_mod.Engine(heal=True, on_event=events.append, **kw)
    actions = []

    def fake_action(name, fn, done=None):
        actions.append(name)
        return True
    e.run_action = fake_action
    return e, events, actions


ST = {"mount": {"healthy": True}, "plex": {"reachable": True}}


# ── pure helpers ──
@pytest.mark.parametrize("sample,state", [
    ({"alive": None}, "unknown"), ({"alive": False}, "down"),
    ({"alive": True, "db_ms": None}, "stalled"), ({"alive": True, "db_ms": 12000}, "stalled"),
    ({"alive": True, "db_ms": 3000}, "busy"), ({"alive": True, "db_ms": 40}, "fast")])
def test_classify(sample, state):
    assert ph.classify(sample) == state


def test_activities_parse_and_summary():
    acts = ph.parse_activities(ACTS_XML)
    assert [a["section"] for a in acts] == ["17", None, None]
    assert acts[0]["progress"] == 75 and acts[1]["progress"] == -1
    assert ph.summarize(acts) == "Scanning TV SERIES, Updating Metadata ×2"
    assert ph.metadata_active(acts) and not ph.metadata_active(acts[:1])
    assert ph.summarize([]) == "nothing running" and ph.parse_activities("<broken") == []


def test_tuning_plan_only_known_different_allowed():
    targets = ph.tuning_targets(43200)
    cur = {"ScheduledLibraryUpdateInterval": {"value": "3600", "enum": ["900", "3600", "43200", "86400"]},
           "FSEventLibraryUpdatesEnabled": {"value": "1", "enum": []},
           "ScannerLowPriority": {"value": "1", "enum": []},            # already right
           "ButlerTaskDeepMediaAnalysis": {"value": "1", "enum": []}}
    plan = ph.tuning_plan(cur, targets)
    assert plan == {"ScheduledLibraryUpdateInterval": "43200", "FSEventLibraryUpdatesEnabled": "0",
                    "ButlerTaskDeepMediaAnalysis": "0"}           # unknown prefs never written
    cur["ScheduledLibraryUpdateInterval"]["enum"] = ["900", "3600"]   # target not offered -> skip
    assert "ScheduledLibraryUpdateInterval" not in ph.tuning_plan(cur, targets)


def test_crash_cause_reads_last_real_error(tmp_path):
    log = tmp_path / "pms.log"
    log.write_text(
        "Dec 06, 2026 11:25:22.900 [1] INFO - starting\n"
        "Dec 06, 2026 11:25:22.927 [5] ERROR - SQLITE3:0x7, 1544, attempt to write a readonly database\n"
        "Dec 06, 2026 11:25:23.000 [6] ERROR - [EventSourceClient/pubsub] Retrying in 15 seconds.\n",
        encoding="utf-8")
    assert ph.crash_cause(log) == "ERROR - SQLITE3:0x7, 1544, attempt to write a readonly database"
    assert ph.crash_cause(tmp_path / "missing.log") == ""


def test_pressure_problem():
    assert ph.pressure_problem({}) == ""
    assert "thrashing" in ph.pressure_problem({"memory": {"full": 25}, "mem_total_mb": 3500})
    assert "almost full" in ph.pressure_problem({"memory": {"full": 0}, "mem_avail_mb": 90,
                                                 "mem_total_mb": 3500, "swap_total_mb": 8000})
    assert "no swap" in ph.pressure_problem({"memory": {}, "mem_avail_mb": 1500,
                                             "mem_total_mb": 3500, "swap_total_mb": 0})
    assert ph.pressure_problem({"memory": {}, "mem_avail_mb": 1500, "mem_total_mb": 3500,
                                "swap_total_mb": 10000}) == ""


def test_user_stop_marker(sandbox):
    assert not ph.user_stopped()
    ph.mark_user_stop(True)
    assert ph.user_stopped()
    ph.mark_user_stop(False)
    assert not ph.user_stopped()


# ── engine decisions ──
def feed(e, sample, acts, now, pressure=None):
    e._on_perf({"sample": sample, "acts": acts, "pressure": pressure or {}, "tuned": None}, ST, now)


def test_busy_is_announced_once_with_cause_and_never_restarts(sandbox):
    e, ev, act = make_engine()
    acts = ph.parse_activities(ACTS_XML)
    feed(e, {"alive": True, "db_ms": 4000}, acts, 0)
    assert not ev                                            # hysteresis: 1 sample is not enough
    feed(e, {"alive": True, "db_ms": 5000}, acts, 60)
    assert len(ev) == 1 and "slow" in ev[0] and "Scanning TV SERIES" in ev[0]
    for i in range(2, 40):                                   # busy for ~40 min, also stalled
        feed(e, {"alive": True, "db_ms": 15000 if i % 2 else 4000}, acts, i * 60)
    assert not act                                           # work running -> never restart
    feed(e, {"alive": True, "db_ms": 30}, [], 3000)
    feed(e, {"alive": True, "db_ms": 30}, [], 3060)
    assert any("responsive again" in x for x in ev)


def test_stalled_and_idle_is_a_hang_and_restarts_once(sandbox, monkeypatch):
    from app import rclone
    monkeypatch.setattr(rclone.RcloneManager, "mount_healthy", staticmethod(lambda: True))
    e, ev, act = make_engine()
    e._wd["last"] = -10_000
    for i in range(12):                                      # 11 min stalled, nothing running
        feed(e, {"alive": True, "db_ms": None}, [], 1000 + i * 60)
    assert act == ["plex_hang"] and any("hung" in x for x in ev)
    for i in range(12, 20):                                  # cooldown: no second restart
        feed(e, {"alive": True, "db_ms": None}, [], 1000 + i * 60)
    assert act == ["plex_hang"]


def test_crash_recovery_restarts_with_backoff_and_respects_user_stop(sandbox, monkeypatch):
    from app import plexm, rclone
    monkeypatch.setattr(plexm.PlexManager, "processes", staticmethod(lambda: []))
    monkeypatch.setattr(plexm, "_plex_is_local", lambda: True)
    monkeypatch.setattr(rclone.RcloneManager, "mount_healthy", staticmethod(lambda: True))
    monkeypatch.setattr(ph, "crash_cause", lambda *a, **k: "ERROR - attempt to write a readonly database")
    e, ev, act = make_engine(manage_plex=True)
    st = {"plex": {"reachable": False}}
    clock = [1000.0]
    monkeypatch.setattr(eng_mod.time, "monotonic", lambda: clock[0])

    def tick(n=1):
        for _ in range(n):
            e._wd["next"] = 0
            e._plex_watchdog(st)
            clock[0] += 31
    tick()
    assert act == []                                         # 1 miss: maybe just restarting
    tick()
    assert act == ["plex_recover"] and "readonly database" in ev[-1]
    tick()                                                   # needs 2 fresh misses again
    assert act == ["plex_recover"]
    tick()
    assert act == ["plex_recover", "plex_recover"]           # 2 misses + 30 s backoff passed
    tick(2)                                                  # 2 misses = 62 s >= 60 s backoff
    assert act.count("plex_recover") == 3
    tick(3)                                                  # 120 s backoff now limits it
    assert act.count("plex_recover") == 3
    tick()
    assert act.count("plex_recover") == 4
    ph.mark_user_stop(True)                                  # a person stopped it
    tick(40)
    assert act.count("plex_recover") == 4
    ph.mark_user_stop(False)
    e3, _, act3 = make_engine(manage_plex=True)              # API answers -> it IS running
    for _ in range(6):
        e3._wd["next"] = 0
        e3._plex_watchdog({"plex": {"reachable": True}})
        clock[0] += 31
    assert act3 == []
    e2, _, act2 = make_engine(manage_plex=False)             # watcher doesn't own Plex
    for _ in range(5):
        e2._wd["next"] = 0
        e2._plex_watchdog(st)
        clock[0] += 31
    assert act2 == []


def test_stuck_scan_reported_once(sandbox):
    e, ev, _ = make_engine()
    acts = ph.parse_activities(ACTS_XML)[:1]
    e._stuck_scans(acts, 0)
    e._stuck_scans(acts, 3600)
    assert not ev
    e._stuck_scans(acts, 7300)
    e._stuck_scans(acts, 9000)
    assert len(ev) == 1 and "75%" in ev[0] and "2 h" in ev[0]
    moved = [dict(acts[0], progress=80)]
    e._stuck_scans(moved, 9100)
    assert e._scans["u1"][0] == 80 and e._scans["u1"][2] is False


def test_refresh_resumed_after_restart_then_finishes(sandbox, monkeypatch):
    monkeypatch.setattr(ph, "parallel", lambda: 1)               # one library at a time
    issued = []
    monkeypatch.setattr(ph, "issue_refresh",
                        lambda secs, force: issued.append((tuple(secs), force)) or
                        {"ok": True, "sections": secs, "msg": "ok"})
    monkeypatch.setattr(eng_mod, "_plex_started_after", lambda t: False)
    e, ev, _ = make_engine()
    t0 = time.time()
    ph.save_refresh_marker({"sections": ["1", "9"], "requested": t0, "issued": t0,
                            "quiet_since": None, "resumes": 0})
    meta = ph.parse_activities(ACTS_XML)
    e._refresh_resume(meta, ST)                               # running, no restart
    assert not issued and ph.refresh_marker()["quiet_since"] is None
    e._plex_back = True                                       # Plex came back after a restart
    e._refresh_resume([], ST)
    assert issued == [(("1",), True)] and ph.refresh_marker()["resumes"] == 1   # current library only
    assert any("resumed" in x for x in ev)
    m = ph.refresh_marker()
    m["quiet_since"] = time.time() - 1000                     # quiet > 15 min: library 1 done
    ph.save_refresh_marker(m)
    e._refresh_resume([], ST)
    m = ph.refresh_marker()
    assert issued[-1] == (("9",), True) and m["sections"] == ["9"] and m["done"] == ["1"]
    assert "library 1 done - now library 9" in ev[-1]
    m["quiet_since"] = time.time() - 1000                     # library 9 done too
    ph.save_refresh_marker(m)
    e._refresh_resume([], ST)
    assert ph.refresh_marker() is None and "finished" in ev[-1]


def test_quiet_after_a_late_confirmed_pause_is_not_finished(sandbox, monkeypatch):
    # 2026-12-15 15:27: the cancel "timed out" but Plex did stop; 16 min of quiet then
    # read as "finished" and the artwork download was dropped for good
    issued = []
    monkeypatch.setattr(ph, "issue_refresh", lambda secs, force: issued.append(tuple(secs)) or
                        {"ok": True, "sections": secs, "msg": "ok"})
    monkeypatch.setattr(eng_mod, "_plex_started_after", lambda t: False)
    e, ev, _ = make_engine()
    t0 = time.time()
    ph.save_refresh_marker({"sections": ["1", "9"], "requested": t0 - 100, "issued": t0 - 100,
                            "quiet_since": time.time() - 1000, "resumes": 0, "cancel_tried": t0})
    e._refresh_resume([], ST)
    m = ph.refresh_marker()
    assert m and m["paused"] is True and m["sections"] == ["1", "9"] and not issued
    assert "confirmed late" in ev[-1]


def test_cancel_attempt_is_remembered_even_when_it_times_out(sandbox, monkeypatch):
    _guard_env(monkeypatch, hour=21)
    monkeypatch.setattr(eng_mod, "_refresh_while_watching", lambda: False)
    monkeypatch.setattr(ph, "cancel_refresh", lambda: {"ok": False, "msg": "cancel refused: timed out"})
    ph.save_refresh_marker({"sections": ["1"], "requested": time.time() - 50, "issued": time.time() - 50,
                            "quiet_since": None, "resumes": 0})
    e, ev, _ = make_engine()
    e._on_perf(_perf(blocked=0, sessions=1), ST, 1000)
    m = ph.refresh_marker()
    assert not m.get("paused") and m["cancel_tried"] >= m["issued"]


def test_start_refreshes_one_library_at_a_time(sandbox, monkeypatch):
    monkeypatch.setattr(ph, "parallel", lambda: 1)
    issued = []
    monkeypatch.setattr(ph, "issue_refresh", lambda secs, force: issued.append((tuple(secs), force)) or
                        {"ok": secs != ["7"], "sections": [] if secs == ["7"] else secs, "msg": "ok"})
    r = ph.start_metadata_refresh(["7", "16", "1"], {"16": "Dhallywood"})
    m = ph.refresh_marker()
    assert issued == [(("7",), True), (("16",), True)]       # 7 unreachable -> skipped
    assert m["sections"] == ["16", "1"] and m["done"] == [] and "now: Dhallywood" in r["msg"]


def test_start_refreshes_three_libraries_at_once_by_default(sandbox, monkeypatch):
    issued = []
    monkeypatch.setattr(ph, "issue_refresh", lambda secs, force: issued.append(tuple(secs)) or
                        {"ok": True, "sections": secs, "msg": "ok"})
    assert ph.parallel() == 3
    r = ph.start_metadata_refresh(["16", "18", "7", "17", "2"], {"16": "Dhallywood"})
    assert issued == [("16",), ("18",), ("7",)] and r["sections"] == ["16", "18", "7"]
    assert ph.batch(ph.refresh_marker()) == ["16", "18", "7"] and "3 at a time" in r["msg"]


def test_a_finished_set_moves_on_to_the_next_set(sandbox, monkeypatch):
    issued = []
    monkeypatch.setattr(ph, "issue_refresh", lambda secs, force: issued.append(tuple(secs)) or
                        {"ok": True, "sections": secs, "msg": "ok"})
    monkeypatch.setattr(eng_mod, "_plex_started_after", lambda t: False)
    e, ev, _ = make_engine()
    t0 = time.time()
    ph.save_refresh_marker({"sections": ["16", "18", "7", "17", "2"], "done": [], "requested": t0,
                            "issued": t0 - 2000, "quiet_since": t0 - 1000, "resumes": 0})
    e._refresh_resume([], ST)
    m = ph.refresh_marker()
    assert issued == [("17", "2")] and m["done"] == ["16", "18", "7"] and m["sections"] == ["17", "2"]
    assert "library 16, library 18, library 7 done - now library 17, library 2" in ev[-1]
    m["quiet_since"] = time.time() - 1000
    ph.save_refresh_marker(m)
    e._refresh_resume([], ST)
    assert ph.refresh_marker() is None and "finished" in ev[-1]


def test_refresh_parallel_setting(sandbox, monkeypatch):
    from app import config
    for v, n in (("1", 1), ("4", 4), ("all", 10**6)):
        monkeypatch.setattr(config, "load", lambda *a, v=v, **k: {"refresh_parallel": v})
        assert ph.parallel() == n



def test_refresh_not_resumed_while_mount_down(sandbox, monkeypatch):
    monkeypatch.setattr(ph, "issue_refresh", lambda *a, **k: pytest.fail("must not refresh"))
    e, _, _ = make_engine()
    t0 = time.time()
    ph.save_refresh_marker({"sections": ["1"], "requested": t0, "issued": t0, "quiet_since": None})
    e._plex_back = True
    e._refresh_resume([], {"mount": {"healthy": False}})


def test_pressure_event_rate_limited(sandbox):
    e, ev, _ = make_engine()
    p = {"memory": {"full": 30}, "mem_total_mb": 3500, "mem_avail_mb": 100, "swap_total_mb": 0}
    feed(e, {"alive": True, "db_ms": 30}, [], 100, pressure=p)
    feed(e, {"alive": True, "db_ms": 30}, [], 200, pressure=p)
    assert sum("System:" in x for x in ev) == 1
    feed(e, {"alive": True, "db_ms": 30}, [], 100 + eng_mod.PRESSURE_NOTE_S + 1, pressure=p)
    assert sum("System:" in x for x in ev) == 2


def test_unknown_samples_change_nothing(sandbox):
    e, ev, act = make_engine()
    for i in range(30):
        feed(e, {"alive": None, "error": "no token"}, None, i * 60)
    assert not ev and not act and e._perf["state"] is None


def test_light_status_skips_library_counts(sandbox, monkeypatch):
    from app import plexm, rclone
    calls = []
    monkeypatch.setattr(plexm.PlexManager, "reachable", staticmethod(lambda: True))
    monkeypatch.setattr(plexm.PlexManager, "processes", staticmethod(lambda: [{"pid": 1}]))
    monkeypatch.setattr(plexm.PlexManager, "libraries", staticmethod(lambda **k: calls.append(1) or []))
    monkeypatch.setattr(rclone.RcloneManager, "processes", staticmethod(lambda: []))
    e, _, _ = make_engine(light=True)
    monkeypatch.setattr(e.health, "diagnostics", lambda: {"state": "ok"})
    st = e.status()
    assert calls == [] and st["plex"]["perf"]["state"] is None
    e2, _, _ = make_engine()
    monkeypatch.setattr(e2.health, "diagnostics", lambda: {"state": "ok"})
    e2.status()
    assert calls == [1]


def test_failed_tuning_is_retried_soon_not_in_6_hours(sandbox):
    e, ev, _ = make_engine()
    e._tune_next = 1000 + eng_mod.TUNE_INTERVAL_S          # as set when the attempt started
    e._on_perf({"sample": {"alive": True, "db_ms": 30}, "acts": [], "pressure": {},
                "tuned": {"ok": False, "msg": "Plex refused: Connection error: timed out", "changed": {}}},
               ST, 1000)
    assert e._tune_next == 1000 + eng_mod.TUNE_RETRY_S
    assert "retrying in 5 min" in ev[-1]
    e._on_perf({"sample": {"alive": True, "db_ms": 30}, "acts": [], "pressure": {},
                "tuned": {"ok": True, "msg": "tuned: X 1 -> 0", "changed": {"X": "1 -> 0"}}}, ST, 1400)
    assert "tuned: X" in ev[-1] and "retrying" not in ev[-1]


# ── write guard: playback must win over background library work ──
BLOCKED_LOG = (b"Dec 06, 2026 23:38:17.384 [1] ERROR - Waited over 10 seconds for a busy database; giving up.\n"
               b"Dec 06, 2026 23:38:17.385 [1] ERROR - Saving activity history aborted with DB exception\n")


def test_logtail_only_new_lines_and_rotation(tmp_path):
    log = tmp_path / "pms.log"
    log.write_bytes(BLOCKED_LOG * 3)                          # history: not news
    t = ph.LogTail(log)
    assert t.read_new() == b""
    with open(log, "ab") as f:
        f.write(BLOCKED_LOG)
    assert ph.count_write_blocked(t.read_new()) == 1
    assert t.read_new() == b""
    log.write_bytes(BLOCKED_LOG)                              # rotated: smaller file
    assert ph.count_write_blocked(t.read_new()) == 1


@pytest.mark.parametrize("spec,hour,ok", [("1-7", 0, False), ("1-7", 1, True), ("1-7", 6, True),
                                          ("1-7", 7, False), ("23-7", 23, True), ("23-7", 3, True),
                                          ("23-7", 12, False), ("any", 15, True)])
def test_heavy_hours(spec, hour, ok):
    assert ph.in_heavy_hours(spec, hour) is ok


def _perf(blocked=0, sessions=0, acts_xml=ACTS_XML, plays=0):
    return {"sample": {"alive": True, "db_ms": 30}, "acts": ph.parse_activities(acts_xml),
            "pressure": {}, "tuned": None, "blocked": blocked, "sessions": sessions, "plays": plays}


def _guard_env(monkeypatch, hour):
    calls = []
    monkeypatch.setattr(ph, "cancel_refresh", lambda: calls.append("cancel") or {"ok": True, "msg": "cancelled"})
    monkeypatch.setattr(ph, "issue_refresh", lambda s, force: calls.append(("refresh", tuple(s), force))
                        or {"ok": True, "sections": s, "msg": f"refresh started for {len(s)}"})
    monkeypatch.setattr(eng_mod, "_plex_started_after", lambda t: False)
    monkeypatch.setattr(eng_mod.time, "localtime", lambda t=None: time.struct_time((2026, 12, 7, hour, 0, 0, 0, 341, 0)))
    return calls


def test_blocked_writes_pause_the_refresh_until_quiet_hours(sandbox, monkeypatch):
    monkeypatch.setattr(ph, "parallel", lambda: 1)               # one library at a time
    calls = _guard_env(monkeypatch, hour=21)
    ph.save_refresh_marker({"sections": ["1", "9"], "requested": time.time(), "issued": time.time(),
                            "quiet_since": None, "resumes": 0})
    e, ev, act = make_engine()
    e._on_perf(_perf(blocked=2, plays=1), ST, 1000)           # someone pressed play: writes fail
    assert calls == ["cancel"] and ph.refresh_marker()["paused"] is True
    assert "could not save (2x 'busy database'" in ev[-1] and "between 1:00 and 7:00" in ev[-1]
    assert act == []                                          # never a restart
    e._on_perf(_perf(blocked=1), ST, 1060)                    # cooldown: no cancel storm
    assert calls == ["cancel"]
    e._on_perf(_perf(acts_xml="<MediaContainer/>"), ST, 1200)  # evening, idle: stays paused
    assert calls == ["cancel"] and ph.refresh_marker()["paused"]
    calls = _guard_env(monkeypatch, hour=3)
    e._on_perf(_perf(sessions=1, acts_xml="<MediaContainer/>"), ST, 1300)   # 3 am but watching
    assert calls == []
    m = ph.refresh_marker()
    m["hold_until"] = time.time() - 1                          # the 30 min hold has passed
    ph.save_refresh_marker(m)
    e._on_perf(_perf(sessions=0, acts_xml="<MediaContainer/>"), ST, 1400)   # 3 am, nobody
    assert calls == [("refresh", ("1",), True)]                # the current library only
    m = ph.refresh_marker()
    assert m and not m["paused"] and "continued the paused" in ev[-1]


def test_failed_play_with_nobody_watching_yet_holds_the_pause_only_briefly(sandbox, monkeypatch):
    # 2026-12-15 13:37: a 30 min hold turned a day-long artwork download into 2 minutes of
    # work per half hour. Someone pressed play and it failed: give them 5 minutes to retry.
    calls = _guard_env(monkeypatch, hour=13)
    ph.save_refresh_marker({"sections": ["1"], "requested": time.time(), "issued": time.time(),
                            "quiet_since": None, "resumes": 0})
    e, ev, _ = make_engine()
    t0 = time.time()
    e._on_perf(_perf(blocked=1, sessions=0, plays=1), ST, 1000)
    m = ph.refresh_marker()
    assert calls == ["cancel"] and m["paused"] is True
    assert t0 + eng_mod.BUSY_IDLE_HOLD_S - 5 <= m["hold_until"] <= t0 + eng_mod.BUSY_IDLE_HOLD_S + 5


def test_pause_while_someone_watches_keeps_the_long_hold(sandbox, monkeypatch):
    calls = _guard_env(monkeypatch, hour=13)
    ph.save_refresh_marker({"sections": ["1"], "requested": time.time(), "issued": time.time(),
                            "quiet_since": None, "resumes": 0})
    e, ev, _ = make_engine()
    t0 = time.time()
    e._on_perf(_perf(blocked=1, sessions=1), ST, 1000)
    m = ph.refresh_marker()
    assert calls == ["cancel"] and m["hold_until"] >= t0 + eng_mod.PAUSE_HOLD_S - 5


def test_someone_watching_pauses_a_running_refresh_before_it_fails(sandbox, monkeypatch):
    calls = _guard_env(monkeypatch, hour=21)
    monkeypatch.setattr(eng_mod, "_refresh_while_watching", lambda: False)   # setting "off"
    ph.save_refresh_marker({"sections": ["1"], "requested": time.time(), "issued": time.time(),
                            "quiet_since": None, "resumes": 0})
    e, ev, _ = make_engine()
    e._on_perf(_perf(blocked=0, sessions=1), ST, 1000)
    assert calls == ["cancel"] and "1 watching while the metadata/artwork refresh runs" in ev[-1]


def test_paused_refresh_not_resumed_by_a_restart_and_not_marked_finished(sandbox, monkeypatch):
    calls = _guard_env(monkeypatch, hour=21)
    monkeypatch.setattr(eng_mod, "_plex_started_after", lambda t: True)
    old = time.time() - 3 * 3600
    ph.save_refresh_marker({"sections": ["1"], "requested": old, "issued": old, "quiet_since": old,
                            "resumes": 0, "paused": True})
    e, ev, _ = make_engine()
    e._on_perf(_perf(acts_xml="<MediaContainer/>"), ST, 1000)
    assert calls == [] and ph.refresh_marker()["paused"]


def test_blocked_with_nothing_to_pause_is_only_reported(sandbox, monkeypatch):
    calls = _guard_env(monkeypatch, hour=21)
    e, ev, act = make_engine()
    e._on_perf(_perf(blocked=3, acts_xml="<MediaContainer/>"), ST, 1000)
    e._on_perf(_perf(blocked=3, acts_xml="<MediaContainer/>"), ST, 1100)   # rate-limited
    assert calls == [] and act == []
    assert sum("no scan or refresh running" in x for x in ev) == 1


def test_scan_blocking_writes_is_cancelled_without_a_marker(sandbox, monkeypatch):
    calls = _guard_env(monkeypatch, hour=21)
    e, ev, _ = make_engine()
    e._on_perf(_perf(blocked=1, plays=1), ST, 1000)
    assert calls == ["cancel"] and "scheduled scan simply runs again later" in ev[-1]


def test_busy_database_with_nobody_there_lets_the_scan_finish(sandbox, monkeypatch):
    # up to 2026-12-24 one 'busy database' line cancelled every scan even at 4 am: no scan of
    # the big libraries ever finished, and 9,900 films hidden by an outage stayed hidden.
    calls = _guard_env(monkeypatch, hour=4)
    e, ev, _ = make_engine()
    for t in range(1000, 4000, 60):
        e._on_perf(_perf(blocked=2, sessions=0), ST, t)
    assert calls == [] and sum("nobody is watching, so it carries on" in x for x in ev) == 2   # said per 30 min
    e._on_perf(_perf(blocked=1, sessions=0, plays=1), ST, 4060)      # now someone presses play
    assert calls == ["cancel"]


def test_busy_database_pauses_when_viewers_are_unknown_or_play_was_just_pressed(sandbox, monkeypatch):
    calls = _guard_env(monkeypatch, hour=4)
    e, _, _ = make_engine()
    e._on_perf(_perf(blocked=1, sessions=None), ST, 1000)            # Plex too busy to say who watches
    assert calls == ["cancel"]
    e, _, _ = make_engine()
    calls.clear()
    e._on_perf(_perf(plays=1), ST, 1000)                             # play pressed ...
    assert calls == []
    e._on_perf(_perf(blocked=1), ST, 1060)                           # ... Plex gives up in the next minute
    assert calls == ["cancel"]


def test_play_attempts_are_read_from_plex_log():
    log = (b"Dec 24, 2026 02:10:43.127 [1] DEBUG - Request: [127.0.0.1:42508 (Loopback)] GET /library/sections/1/refresh\n"
           b"Dec 24, 2026 02:11:00.000 [1] DEBUG - Request: [192.168.68.112:5011 (Subnet)] POST /playQueues?type=video\n"
           b"Dec 24, 2026 02:11:01.000 [1] DEBUG - Request: [[::1]:5012 (Loopback)] GET /:/timeline?state=playing\n"
           b"Dec 24, 2026 02:11:02.000 [1] DEBUG - Request: [10.0.0.2:5013 (WAN)] GET /video/:/transcode/universal/start.mpd\n"
           b"Dec 24, 2026 02:11:03.000 [1] DEBUG - Request: [127.0.0.1:5014 (Loopback)] GET /status/sessions (2 live)\n")
    assert ph.count_play_attempts(log) == 3 and ph.count_play_attempts(b"") == 0


def test_refresh_pauses_when_quiet_hours_end(sandbox, monkeypatch):
    calls = _guard_env(monkeypatch, hour=6)
    ph.save_refresh_marker({"sections": ["1"], "requested": time.time(), "issued": time.time(),
                            "quiet_since": None, "resumes": 0})
    e, ev, _ = make_engine()
    e._on_perf(_perf(), ST, 1000)                              # 06:xx: runs
    assert calls == [] and not ph.refresh_marker().get("paused")
    calls = _guard_env(monkeypatch, hour=7)
    e._on_perf(_perf(), ST, 1100)                              # 07:00: window over
    assert calls == ["cancel"] and ph.refresh_marker()["paused"] and "Quiet hours over" in ev[-1]
    e._on_perf(_perf(acts_xml="<MediaContainer/>"), ST, 1200)  # daytime: stays paused
    assert calls == ["cancel"]


def test_daytime_refresh_started_by_user_is_not_paused_without_a_window_end(sandbox, monkeypatch):
    calls = _guard_env(monkeypatch, hour=14)
    ph.save_refresh_marker({"sections": ["1"], "requested": time.time(), "issued": time.time(),
                            "quiet_since": None, "resumes": 0})
    e, ev, _ = make_engine()
    for t in (1000, 1100, 1200):
        e._on_perf(_perf(), ST, t)
    assert calls == [] and not ph.refresh_marker().get("paused")


def test_night_pause_for_playback_holds_30_min_no_flip_flop(sandbox, monkeypatch):
    calls = _guard_env(monkeypatch, hour=2)
    ph.save_refresh_marker({"sections": ["1"], "requested": time.time(), "issued": time.time(),
                            "quiet_since": None, "resumes": 0})
    e, ev, _ = make_engine()
    e._on_perf(_perf(blocked=1, plays=1), ST, 1000)            # 2 am, someone presses play
    assert calls == ["cancel"]
    e._on_perf(_perf(acts_xml="<MediaContainer/>"), ST, 1060)  # a minute later: still paused
    assert calls == ["cancel"] and ph.refresh_marker()["paused"]
    m = ph.refresh_marker()
    m["hold_until"] = time.time() - 1                          # 30 min later, nobody watching
    ph.save_refresh_marker(m)
    e._on_perf(_perf(acts_xml="<MediaContainer/>"), ST, 3000)
    assert calls[-1][0] == "refresh" and not ph.refresh_marker()["paused"]


def test_recent_write_blocked_counts_only_fresh_lines():
    now = time.mktime(time.strptime("Dec 07, 2026 23:40:00", "%b %d, %Y %H:%M:%S"))
    data = (b"Dec 07, 2026 22:38:17.384 [1] ERROR - Waited over 10 seconds for a busy database; giving up.\n"
            b"Dec 07, 2026 23:30:01.100 [1] ERROR - Waited over 10 seconds for a busy database; giving up.\n"
            b"Dec 07, 2026 23:39:59.900 [1] ERROR - Waited over 10 seconds for a busy database; giving up.\n"
            b"Dec 07, 2026 23:39:59.900 [1] ERROR - something else\n")
    assert ph.recent_write_blocked(data, minutes=15, now=now) == 2
    assert ph.count_write_blocked(data) == 3


def test_paused_refresh_still_running_is_drained_by_restart_only_when_nobody_watches(sandbox, monkeypatch):
    calls = _guard_env(monkeypatch, hour=11)
    monkeypatch.setattr(ph, "user_stopped", lambda: False)
    from app import rclone
    monkeypatch.setattr(rclone.RcloneManager, "mount_healthy", staticmethod(lambda: True))
    clock = [5000.0]
    monkeypatch.setattr(eng_mod.time, "monotonic", lambda: clock[0])
    ph.save_refresh_marker({"sections": ["1"], "requested": time.time(), "issued": time.time(),
                            "quiet_since": None, "resumes": 0, "paused": True})
    e, ev, act = make_engine(manage_plex=True)
    e._on_perf(_perf(sessions=1), ST, clock[0])                 # queue still running, someone watching
    clock[0] += eng_mod.DRAIN_GRACE_S + 1
    e._on_perf(_perf(sessions=1), ST, clock[0])
    assert act == []                                            # never interrupt a stream
    e._on_perf(_perf(sessions=0), ST, clock[0])                 # nobody now
    assert act == ["plex_drain"] and "clear its queue" in ev[-1]
    clock[0] += eng_mod.DRAIN_GRACE_S + 1
    e._on_perf(_perf(sessions=0), ST, clock[0])
    e._on_perf(_perf(sessions=0), ST, clock[0])
    assert act == ["plex_drain"]                                # at most once an hour
    assert calls == []                                          # refresh stays paused


def test_no_drain_in_quiet_hours_or_when_not_owning_plex(sandbox, monkeypatch):
    _guard_env(monkeypatch, hour=3)
    clock = [5000.0]
    monkeypatch.setattr(eng_mod.time, "monotonic", lambda: clock[0])
    ph.save_refresh_marker({"sections": ["1"], "requested": time.time(), "issued": time.time(),
                            "quiet_since": None, "resumes": 0, "paused": True, "hold_until": time.time() + 999})
    e, ev, act = make_engine(manage_plex=True)
    for _ in range(3):
        e._on_perf(_perf(sessions=0), ST, clock[0])
        clock[0] += eng_mod.DRAIN_GRACE_S + 1
    assert act == []                                            # 3 am: the refresh is allowed to run


REFUSED_LOG = (b"Dec 08, 2026 14:49:30.571 [5] DEBUG - [Req#23b3/Transcode] Streaming Resource: Reached Decision "
               b"id=879074 codes=(General=2000,Neither direct play nor conversion is available. Direct Play=3000,"
               b"App cannot direct play this item. Direct play is disabled. Transcode=4010,This item cannot be "
               b"played at this time. The server has reached its configured limit for maximum simultaneous video "
               b"transcodes.)\n"
               b"Dec 08, 2026 14:49:30.636 [5] DEBUG - [Req#23bd/Transcode] Streaming Resource: Reached Decision "
               b"id=933347 codes=(General=1001,Direct play not available; Conversion OK.)\n")
ITEM = """<MediaContainer><Video ratingKey="879074" title="Baby" year="2015"><Media><Part id="1596640">
<Stream streamType="1" codec="h264" height="816"/><Stream streamType="2" codec="ac3" selected="1"/>
<Stream streamType="3" codec="pgs" selected="1"/></Part></Media></Video></MediaContainer>"""


def test_refused_plays_only_the_refused_decisions():
    assert ph.refused_plays(REFUSED_LOG) == ["879074"]
    assert ph.refused_plays(REFUSED_LOG * 2) == ["879074"]
    assert ph.refused_plays(b"nothing") == []


def test_fix_refused_play_turns_picture_subtitles_off(monkeypatch):
    from app import plexm
    calls = []
    monkeypatch.setattr(plexm, "_get", lambda p, timeout=8: {"status": 200, "body": ITEM})
    monkeypatch.setattr(plexm, "_request", lambda p, m="GET", timeout=15: calls.append((m, p)) or {"status": 200})
    r = ph.fix_refused_play("879074")
    assert r == {"title": "Baby (2015)", "fixed": True, "why": "subs:pgs"}
    assert calls == [("PUT", "/library/parts/1596640?subtitleStreamID=0&allParts=1")]
    assert "Switched its subtitles off - press play again" in ph.refused_message(r)
    calls.clear()                                                # text subs / none: video is the cause
    monkeypatch.setattr(plexm, "_get", lambda p, timeout=8: {"status": 200, "body": ITEM.replace('codec="pgs"', 'codec="srt"')})
    r = ph.fix_refused_play("879074")
    assert r["fixed"] is False and r["why"] == "video:h264 816p" and calls == []
    assert "can't take its video (h264 816p)" in ph.refused_message(r)


POOR_THINGS = """<MediaContainer><Video ratingKey="781366" title="Poor Things" year="2023">
<Media videoCodec="hevc" videoResolution="1080" container="mkv"><Part id="11" file="/m/Poor Things 1080p x265.mkv">
<Stream streamType="1" codec="hevc" height="1080"/><Stream streamType="2" codec="aac"/></Part></Media>
<Media videoCodec="h264" videoResolution="720" container="mkv"><Part id="12" file="/m/Poor.Things.720p.x264.mkv">
<Stream streamType="1" codec="h264" height="720"/></Part></Media>
</Video></MediaContainer>"""


def test_refused_hevc_names_the_copy_that_plays(monkeypatch):
    from app import plexm
    calls = []
    monkeypatch.setattr(plexm, "_get", lambda p, timeout=8: {"status": 200, "body": POOR_THINGS})
    monkeypatch.setattr(plexm, "_request", lambda p, m="GET", timeout=15: calls.append((m, p)) or {"status": 200})
    r = ph.fix_refused_play("781366")
    assert r == {"title": "Poor Things (2023)", "fixed": False, "why": "video:hevc 1080p", "alts": ["720p h264"]}
    assert calls == []                                   # nothing to change on the server
    m = ph.refused_message(r)
    assert "another copy every player takes (720p h264)" in m and "Play Version → 720p" in m
    one = POOR_THINGS.split("<Media videoCodec=\"h264\"")[0] + "</Video></MediaContainer>"
    monkeypatch.setattr(plexm, "_get", lambda p, timeout=8: {"status": 200, "body": one})
    r = ph.fix_refused_play("781366")
    assert "alts" not in r and "Plex app instead of a browser" in ph.refused_message(r)


def test_tuning_keeps_plex_debug_log_for_decisions():
    assert ph.tuning_targets(43200)["logDebug"] == "1"


def test_stuck_action_is_released_and_reported(sandbox, monkeypatch):
    import threading
    clock = [100.0]
    monkeypatch.setattr(eng_mod.time, "monotonic", lambda: clock[0])
    e, ev, act = make_engine(manage_plex=True)
    e.run_action = eng_mod.Engine.run_action.__get__(e)          # the real one, not the fake
    gate = threading.Event()
    assert e.run_action("plex_drain", lambda: gate.wait(5) and {"ok": True, "msg": "late"})
    assert e.busy
    e._release_stuck_action()
    assert e.busy                                               # not yet
    clock[0] += eng_mod.ACTION_STUCK_S + 1
    e._release_stuck_action()
    assert not e.busy and "no result after 10 min - stuck" in ev[-1]
    assert e.run_action("other", lambda: {"ok": True, "msg": "x"})   # healing can act again
    gate.set()


def test_refresh_keeps_running_while_watching_by_default(sandbox, monkeypatch):
    # 2026-12-15: the user chose "keep downloading while watching; pause only if the
    # database actually gets stuck"
    calls = _guard_env(monkeypatch, hour=21)
    ph.save_refresh_marker({"sections": ["1"], "requested": time.time(), "issued": time.time(),
                            "quiet_since": None, "resumes": 0})
    e, ev, _ = make_engine()
    e._on_perf(_perf(blocked=0, sessions=1), ST, 1000)
    assert calls == [] and not ph.refresh_marker().get("paused")
    e._guard_next = 0
    e._on_perf(_perf(blocked=1, sessions=1), ST, 1100)               # database stuck: pause
    assert calls == ["cancel"] and ph.refresh_marker()["paused"] is True


def test_paused_refresh_continues_while_watching_after_the_hold(sandbox, monkeypatch):
    monkeypatch.setattr(ph, "parallel", lambda: 1)               # one library at a time
    issued = []
    monkeypatch.setattr(ph, "issue_refresh", lambda secs, force: issued.append(tuple(secs)) or
                        {"ok": True, "sections": secs, "msg": "ok"})
    monkeypatch.setattr(ph, "in_heavy_hours", lambda h, hr: True)
    e, ev, _ = make_engine()
    ph.save_refresh_marker({"sections": ["1", "9"], "requested": time.time(), "issued": time.time(),
                            "quiet_since": None, "resumes": 0, "paused": True,
                            "hold_until": time.time() + 600})
    e._refresh_resume([], ST, 1)
    assert issued == []                                              # still inside the hold
    m = ph.refresh_marker()
    m["hold_until"] = 0
    ph.save_refresh_marker(m)
    e._refresh_resume([], ST, 1)
    assert issued == [("1",)] and not ph.refresh_marker()["paused"] and "Pause over" in ev[-1]
    monkeypatch.setattr(eng_mod, "_refresh_while_watching", lambda: False)
    m = ph.refresh_marker()
    m.update(paused=True, hold_until=0)
    ph.save_refresh_marker(m)
    e._refresh_resume([], ST, 1)
    assert issued == [("1",)]                                        # "off": waits for an empty house


def test_tuning_keeps_a_setting_the_user_changed_in_plex(sandbox, monkeypatch):
    # 2026-12-15 23:47: the user set the scan interval to 1 h in Plex; the watcher put it back to 12 h
    prefs = {"ScheduledLibraryUpdateInterval": "43200", "ScannerLowPriority": "1"}
    puts = []
    monkeypatch.setattr(ph, "read_prefs", lambda ids: {k: {"value": v, "enum": []}
                                                       for k, v in prefs.items() if k in ids})

    def put(path, method="GET"):
        import urllib.parse
        q = dict(urllib.parse.parse_qsl(path.split("?", 1)[1]))
        puts.append(q)
        prefs.update(q)
        return {"status": 200}
    import app.plexm as plexm
    monkeypatch.setattr(plexm, "_request", put)
    targets = {"ScheduledLibraryUpdateInterval": "43200", "ScannerLowPriority": "1"}
    assert ph.apply_tuning(targets)["msg"].startswith("already tuned")   # remembers what is ours
    prefs["ScheduledLibraryUpdateInterval"] = "3600"                     # the user changes it in Plex
    r = ph.apply_tuning(targets)
    assert not puts and r["kept"] == {"ScheduledLibraryUpdateInterval": "3600"}
    assert "kept your own Plex setting" in r["msg"]
    r = ph.apply_tuning(targets)                                         # and keeps doing so, quietly
    assert not puts and not r.get("kept") and prefs["ScheduledLibraryUpdateInterval"] == "3600"
    prefs["ScannerLowPriority"] = "0"                                    # a setting LANflix never saw
    r = ph.apply_tuning(targets)                                         # changed: also the user's
    assert not puts and r["kept"] == {"ScannerLowPriority": "0"}
    r = ph.apply_tuning(targets, respect_user=False)                     # `plex tune --apply`
    assert puts and prefs == {"ScheduledLibraryUpdateInterval": "43200", "ScannerLowPriority": "1"}


def test_each_setting_is_tuned_at_most_once_ever(sandbox, monkeypatch):
    # 2026-12-16: the user turned automatic + partial scans back on in Plex; LANflix must never
    # switch them off again, even if it can't tell the change was the user's
    prefs = {"FSEventLibraryUpdatesEnabled": "1", "ScheduledLibraryUpdateInterval": "3600"}
    puts = []
    monkeypatch.setattr(ph, "read_prefs", lambda ids: {k: {"value": v, "enum": []}
                                                       for k, v in prefs.items() if k in ids})

    def put(path, method="GET"):
        import urllib.parse
        q = dict(urllib.parse.parse_qsl(path.split("?", 1)[1]))
        puts.append(q)
        prefs.update(q)
        return {"status": 200}
    import app.plexm as plexm
    monkeypatch.setattr(plexm, "_request", put)
    targets = {"FSEventLibraryUpdatesEnabled": "0", "ScheduledLibraryUpdateInterval": "43200"}
    ph.apply_tuning(targets)                                  # first time: tuned
    assert puts == [{"FSEventLibraryUpdatesEnabled": "0", "ScheduledLibraryUpdateInterval": "43200"}]
    st = ph._tune_state()
    st["set"]["FSEventLibraryUpdatesEnabled"] = "1"          # even a muddled record of what it wrote
    ph._save_tune_state(st)
    prefs.update(FSEventLibraryUpdatesEnabled="1", ScheduledLibraryUpdateInterval="3600")
    for _ in range(3):
        ph.apply_tuning(targets)
    assert len(puts) == 1 and prefs == {"FSEventLibraryUpdatesEnabled": "1",
                                        "ScheduledLibraryUpdateInterval": "3600"}
