"""Scheduled restarts (schedule.py + Engine._scheduled_restart + CLI + dashboard form)."""
import datetime as dt
import types

import pytest

from app import schedule as sc

D = dt.datetime


def test_parse_and_normalize():
    assert sc.normalize("daily 6:00") == "daily 06:00"
    assert sc.normalize(" Daily  06:00,18:30 ") == "daily 06:00,18:30"
    assert sc.normalize("weekly Sunday,wed 04:30") == "weekly wed,sun 04:30"
    assert sc.normalize("off") == "off" and sc.normalize("") == "off"
    for bad in ("daily", "daily 25:00", "daily 6", "weekly 04:30", "weekly xyz 04:30", "hourly 06:00",
                "daily 06:00; rm -rf /"):
        assert sc.normalize(bad) is None, bad


def test_slots_daily_and_weekly():
    p = sc.parse("daily 06:00")
    assert sc.last_slot(p, D(2026, 12, 14, 5, 59)) == D(2026, 12, 13, 6, 0)
    assert sc.last_slot(p, D(2026, 12, 14, 6, 0)) == D(2026, 12, 14, 6, 0)
    assert sc.next_slot(p, D(2026, 12, 14, 6, 0)) == D(2026, 12, 15, 6, 0)
    w = sc.parse("weekly sun,wed 04:30")                     # 2026-12-13 is a Sunday
    assert sc.next_slot(w, D(2026, 12, 13, 5, 0)) == D(2026, 12, 16, 4, 30)
    assert sc.last_slot(w, D(2026, 12, 15, 12, 0)) == D(2026, 12, 13, 4, 30)
    two = sc.parse("daily 06:00,18:00")
    assert sc.last_slot(two, D(2026, 12, 14, 19, 0)) == D(2026, 12, 14, 18, 0)
    assert "next Mon 14 Dec 06:00" in sc.describe("daily 06:00", "all", "120", D(2026, 12, 13, 7, 0))
    assert "waits up to 2 h for viewers" in sc.describe("daily 06:00", "all", "120", D(2026, 12, 13, 7, 0))
    assert "restarts even if someone watches" in sc.describe("daily 06:00", "plex", "0")


def test_decide_run_wait_skip_late():
    p = sc.parse("daily 06:00")
    six = D(2026, 12, 14, 6, 0)
    asked = []
    v0 = lambda: asked.append(1) or 0          # noqa: E731
    assert sc.decide(p, six + dt.timedelta(seconds=20), "", 120, v0) == ("run", six)
    assert sc.decide(p, six + dt.timedelta(minutes=5), "2026-12-14 06:00", 120, v0)[0] == "idle"
    n = len(asked)
    assert sc.decide(p, D(2026, 12, 14, 5, 0), "2026-12-13 06:00", 120, v0)[0] == "idle"
    assert len(asked) == n                     # Plex not asked when nothing is due
    assert sc.decide(p, six + dt.timedelta(minutes=30), "", 120, 1) == ("wait", six)
    assert sc.decide(p, six + dt.timedelta(minutes=121), "", 120, 1) == ("late", six)
    assert sc.decide(p, six + dt.timedelta(hours=8), "", 120, 0) == ("late", six)     # first install at 14:00
    assert sc.decide(p, six + dt.timedelta(minutes=1), "", 0, 3) == ("run", six)      # don't wait
    assert sc.decide(p, six + dt.timedelta(minutes=20), "", 0, 0)[0] == "late"


def test_settings_validation(tmp_path, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(config, "_cache", None)
    c = config.save({"restart_schedule": "daily 06:00", "restart_what": "all", "restart_wait": "120"})
    assert (c["restart_schedule"], c["restart_what"], c["restart_wait"]) == ("daily 06:00", "all", "120")
    c = config.save({"restart_schedule": "daily 6", "restart_what": "everything", "restart_wait": "7"})
    assert (c["restart_schedule"], c["restart_what"], c["restart_wait"]) == ("daily 06:00", "all", "120")
    assert config.save({"restart_schedule": "weekly sun 04:30"})["restart_schedule"] == "weekly sun 04:30"


@pytest.fixture
def eng(tmp_path, monkeypatch):
    from app import config
    from app import engine as E
    monkeypatch.setattr(sc, "LAST_FILE", tmp_path / "restart-schedule.last")
    cfg = {"restart_schedule": "daily 06:00", "restart_what": "all", "restart_wait": "120"}
    monkeypatch.setattr(config, "load", lambda refresh=False: dict(cfg))
    e = E.Engine.__new__(E.Engine)
    e._sched = {"next": 0.0, "waiting": None}
    e.events, ran = [], []
    e.event = e.events.append
    e.health = types.SimpleNamespace(invalidate=lambda: None)
    e.run_action = lambda name, fn, done=None: ran.append(name) or True
    viewers = {"n": 0}
    from app import plexhealth
    monkeypatch.setattr(plexhealth, "sessions", lambda: viewers["n"])
    return e, ran, viewers, cfg


def _at(e, t):
    e._sched["next"] = 0.0
    e._scheduled_restart(now_dt=t)


def test_engine_runs_once_per_slot(eng):
    e, ran, _, _ = eng
    six = D(2026, 12, 14, 6, 0, 10)
    _at(e, six)
    assert ran == ["scheduled restart"] and "restarting mount + Plex" in e.events[-1]
    assert sc.read_last() == "2026-12-14 06:00"
    _at(e, six + dt.timedelta(minutes=1))                    # same slot: not again
    assert ran == ["scheduled restart"]
    _at(e, six + dt.timedelta(days=1))
    assert len(ran) == 2


def test_engine_waits_for_viewers_then_restarts(eng):
    e, ran, viewers, _ = eng
    viewers["n"] = 1
    _at(e, D(2026, 12, 14, 6, 0, 5))
    _at(e, D(2026, 12, 14, 6, 10))
    assert not ran and sum("waits: someone is watching" in x for x in e.events) == 1     # said once
    viewers["n"] = 0
    _at(e, D(2026, 12, 14, 6, 40))
    assert ran == ["scheduled restart"]


def test_engine_skips_after_the_wait_and_ignores_old_slots(eng):
    e, ran, viewers, cfg = eng
    viewers["n"] = 2
    _at(e, D(2026, 12, 14, 6, 1))
    _at(e, D(2026, 12, 14, 8, 5))
    assert not ran and "skipped: someone was watching for 120 min" in e.events[-1]
    n = len(e.events)
    _at(e, D(2026, 12, 15, 14, 0))                           # watcher started at 14:00: no catch-up
    assert not ran and len(e.events) == n
    cfg["restart_schedule"] = "off"
    _at(e, D(2026, 12, 16, 6, 0, 5))
    assert not ran


def test_engine_checks_only_every_so_often(eng):
    e, ran, _, _ = eng
    e._scheduled_restart(now_dt=D(2026, 12, 14, 5, 59))
    e._scheduled_restart(now_dt=D(2026, 12, 14, 6, 0, 5))   # throttled
    assert not ran


def test_restart_frees_stuck_reads_and_respects_stops(monkeypatch):
    from app import config, plexhealth, plexm, rclone
    calls = []
    monkeypatch.setattr(config, "load", lambda refresh=False: {"plex_local": True})
    monkeypatch.setattr(rclone, "fuse_abort", lambda m: calls.append("abort") or True)
    monkeypatch.setattr(rclone, "current_mount", lambda: "/srv/media-mount")
    monkeypatch.setattr(rclone.RcloneManager, "restart", staticmethod(lambda timeout=60: calls.append("mount") or {"ok": True, "msg": "Mounted in 3s"}))
    monkeypatch.setattr(rclone.RcloneManager, "stopped_by_user", staticmethod(lambda: False))
    monkeypatch.setattr(plexm.PlexManager, "restart", staticmethod(lambda: calls.append("plex") or {"ok": True, "msg": "Plex started"}))
    monkeypatch.setattr(plexhealth, "user_stopped", lambda: False)
    r = sc.restart("all")
    import os
    assert calls == (["abort"] if os.name != "nt" else []) + ["mount", "plex"]   # mount first, then Plex
    assert r["ok"] and "Mounted in 3s" in r["msg"] and "Plex started" in r["msg"]
    calls.clear()
    monkeypatch.setattr(plexhealth, "user_stopped", lambda: True)
    monkeypatch.setattr(rclone.RcloneManager, "stopped_by_user", staticmethod(lambda: True))
    r = sc.restart("all")
    assert calls == [] and "mount stopped on purpose" in r["msg"] and "Plex stopped on purpose" in r["msg"]


def test_cli_schedule(tmp_path, monkeypatch, capsys):
    from app import cli, config, services
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(config, "_cache", None)
    monkeypatch.setattr(sc, "LAST_FILE", tmp_path / "last")
    monkeypatch.setattr(services, "watcher_running", lambda: True)
    p = cli.build_parser()
    a = p.parse_args(["schedule", "set", "daily", "6:00", "--wait", "60"])
    assert a.fn(a) == 0
    out = capsys.readouterr().out
    assert "daily 06:00 · mount + Plex" in out and "waits up to 1 h" in out
    a = p.parse_args(["schedule", "set", "weekly", "sun,wed", "04:30", "--what", "plex"])
    assert a.fn(a) == 0 and config.load()["restart_schedule"] == "weekly wed,sun 04:30"
    a = p.parse_args(["schedule", "set", "daily", "25:00"])
    assert a.fn(a) == 2 and config.load()["restart_schedule"] == "weekly wed,sun 04:30"
    a = p.parse_args(["schedule", "off"])
    assert a.fn(a) == 0 and config.load()["restart_schedule"] == "off"
    a = p.parse_args(["schedule"])
    assert a.fn(a) == 0 and "scheduled restart: off" in capsys.readouterr().out
