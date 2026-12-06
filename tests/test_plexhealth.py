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
    monkeypatch.setattr(eng_mod, "EVENTS_LOG", tmp_path / "events.log")
    monkeypatch.setattr(eng_mod, "load", lambda: {"plex_watchdog": True, "auto_heal": True,
                                                   "plex_tuning": True, "plex_scan_interval": "12h"})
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
    assert issued == [(("1", "9"), True)] and ph.refresh_marker()["resumes"] == 1
    assert any("resumed" in x for x in ev)
    m = ph.refresh_marker()
    m["quiet_since"] = time.time() - 1000                     # quiet > 15 min
    ph.save_refresh_marker(m)
    e._refresh_resume([], ST)
    assert ph.refresh_marker() is None and any("finished" in x for x in ev)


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
