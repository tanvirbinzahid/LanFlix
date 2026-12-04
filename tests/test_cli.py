"""CLI tests: argument parsing everywhere, Linux path rules on POSIX."""
import os

import pytest

from app import cli, links


def test_parser_has_all_commands():
    p = cli.build_parser()
    for argv in (["doctor"], ["status", "--json"], ["health"], ["setup"], ["server", "list"],
                 ["server", "add", "ftp", "Circle", "ftp://10.0.0.1/Movies", "--user", "u"],
                 ["link", "add", "a", "A:", "/srv/media/a"], ["link", "use", "a"],
                 ["link", "edit", "a", "--rename", "b"], ["mount", "--allow-other"], ["unmount"],
                 ["remount"], ["plex", "scan", "3"], ["plex", "add", "Films", "movie", "/m/a", "/m/b"],
                 ["plex", "edit", "3", "--add", "/m/c"], ["plex", "remove", "3", "--yes"],
                 ["plex", "restart"], ["settings", "set", "poll_interval", "5"], ["settings", "preset", "balanced"],
                 ["quicklinks", "add", "Web", "http://x"], ["logs", "rclone", "-f", "--level", "error"],
                 ["dashboard", "--once"], ["watch", "--mount"], ["service", "install", "--enable"]):
        assert p.parse_args(argv).fn


def test_ftp_password_is_never_an_argument():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["server", "add", "ftp", "X", "h", "--password", "pw"])


posix = pytest.mark.skipif(os.name == "nt", reason="POSIX path rules")


@posix
@pytest.mark.parametrize("target,ok", [
    ("/home/someone/media-mount", True), ("/srv/media/flix", True),
    ("/", False), ("/etc/x", False), ("/usr/local/m", False), ("/var/lib/plexmediaserver/m", False),
    ("/home", False), ("/mnt", False), (os.path.expanduser("~"), False),
])
def test_posix_protected_targets(target, ok):
    assert (links.protected_reason(target) is None) == ok


@posix
def test_posix_targets_must_be_absolute():
    assert links.TARGET_RE.match("/srv/media") and not links.TARGET_RE.match("media")


@posix
def test_unit_runs_the_watcher():
    u = cli.unit_text(allow_other=True)
    assert "watch --mount --allow-other" in u and "ExecStopPost=" in u and "unmount" in u


def test_dashboard_renders_without_terminal():
    from app import tui
    st = {"health": {"state": "ok", "title": "SYSTEM READY", "why": "fine", "latency_ms": 12.0,
                     "listing_count": 19, "remote_errors": 0, "cache": None},
          "rclone": {"running": True}, "mount": {"healthy": True},
          "plex": {"reachable": True, "running": True,
                   "libraries": [{"title": "Movies", "count": "16988", "paths": []}]},
          "link": {"remote": "Flix:", "target": "/srv/m"},
          "system": {"cpu_pct": 12, "memory": {"used_pct": 40}, "uptime_hours": 5, "hostname": "box"},
          "disk": {"used_pct": 50, "free_gb": 100}}
    text = "\n".join("".join(t for t, _ in r) for r in tui.render(st, 110, ["12:00:00  Plex online"]))
    for s in ("SYSTEM READY", "REMOTE", "STREAM", "Movies", "16,988", "Plex online", "[q]uit"):
        assert s in text
    assert [s for _, s in tui.stages(st)] == ["ok"] * 5


def test_stages_flag_dead_mount():
    from app import tui
    st = {"health": {"state": "disconnected"}, "rclone": {"running": False},
          "mount": {"healthy": False}, "plex": {"reachable": True, "running": True}}
    d = dict(tui.stages(st))
    assert d["RCLONE"] == "bad" and d["STREAM"] == "bad" and d["PLEX"] == "ok"


@posix
def test_is_mounted_reads_the_kernel_table(tmp_path):
    from app import posix as px
    assert px.is_mounted("/") and not px.is_mounted(tmp_path)
