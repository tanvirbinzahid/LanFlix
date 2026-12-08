"""CLI tests: argument parsing everywhere, Linux path rules on POSIX."""
import os
from pathlib import Path

import pytest

from app import cli, links


def test_parser_has_all_commands():
    p = cli.build_parser()
    for argv in (["doctor"], ["status", "--json"], ["health"], ["setup"], ["server", "list"],
                 ["local"], ["local", "list"], ["local", "show", "/x"], ["local", "add", "N", "movie", "/x"],
                 ["local", "attach", "3", "/x"], ["cache"], ["cache", "--size", "20G", "--age", "7d"],
                 ["cache", "--mode", "full"], ["plex", "refresh"], ["plex", "refresh", "1", "9", "--metadata"],
                 ["plex", "tune"], ["plex", "tune", "--apply"],
                 ["plex", "refresh", "--pause"], ["plex", "refresh", "--cancel"],
                 ["plex", "convert"], ["plex", "convert", "on"], ["streams"],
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


@pytest.mark.parametrize("raw,want", [("20G", "20G"), ("20g", "20G"), ("20GB", "20G"), (" 500 M ", "500M"),
                                      ("1T", "1T"), ("10T", "10T"), ("11T", None), ("50M", None),
                                      ("1.5G", None), ("20", None), ("20G;rm", None), ("", None)])
def test_cache_size_values(raw, want):
    from app import config
    assert config.normalize_cache_size(raw) == want
    if want:
        assert config._valid_value("vfs_cache_max_size", want)


@pytest.mark.parametrize("raw,want", [("7d", "7d"), ("7 days", "7d"), ("36H", "36h"), ("2w", "2w"),
                                      ("90m", "90m"), ("1 week", "1w"), ("365d", "365d"), ("366d", None),
                                      ("2m", None), ("7x", None), ("1.5d", None), ("7d --x", None)])
def test_cache_age_values(raw, want):
    from app import config
    assert config.normalize_cache_age(raw) == want
    if want:
        assert config._valid_value("vfs_cache_max_age", want)


def test_cache_presets_and_hostile_values():
    from app import config
    for p in config.CACHE_PRESETS.values():
        for k, v in p["values"].items():
            assert config._valid_value(k, v), (k, v)
    for bad in ("10G --rc", "10G\n--x", "-1G", "10 G"):
        assert not config._valid_value("vfs_cache_max_size", bad)
    assert config.parse_size("1T") == 1024 ** 4


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_plex_can_read_walks_parents(monkeypatch):
    import shutil
    import tempfile
    from app import cli_manage
    # pytest's own tmp dirs are 0700, so build the tree in world-traversable /var/tmp
    if not os.path.isdir("/var/tmp") or not all(os.stat(p).st_mode & 0o001 for p in ("/", "/var", "/var/tmp")):
        pytest.skip("/var/tmp is not world-traversable here")
    base = Path(tempfile.mkdtemp(dir="/var/tmp"))
    try:
        os.chmod(base, 0o755)
        monkeypatch.setattr(cli_manage, "_plex_ids", lambda: (os.getuid() + 12345, {os.getgid() + 54321}))
        d = base / "a" / "b"
        d.mkdir(parents=True)
        os.chmod(base / "a", 0o755)
        os.chmod(d, 0o755)
        assert cli_manage.plex_can_read(str(d)) is True
        os.chmod(d, 0o750)                          # no r/x for "others"
        assert cli_manage.plex_can_read(str(d)) is False
        os.chmod(d, 0o755)
        os.chmod(base / "a", 0o700)                 # parent not traversable
        assert cli_manage.plex_can_read(str(d)) is False
    finally:
        os.chmod(base / "a", 0o755)
        shutil.rmtree(base, ignore_errors=True)


def test_check_folders_rejects_missing_local(tmp_path, monkeypatch, capsys):
    from app import cli_manage, plexm
    monkeypatch.setattr(plexm, "_on_media_mount", lambda p: False)
    monkeypatch.setattr(cli_manage, "plex_can_read", lambda p: True)
    assert cli_manage._check_folders([str(tmp_path / "nope")]) is None
    got = cli_manage._check_folders([str(tmp_path)])
    assert got and os.path.samefile(got[0], tmp_path)


@pytest.mark.skipif(os.name == "nt", reason="sparse files / st_blocks")
def test_cache_usage_counts_disk_blocks_not_sparse_size(tmp_path, monkeypatch):
    from app import health, rclone
    f = tmp_path / "movie.mkv"
    with open(f, "wb") as fh:                     # 1 GiB apparent, ~4 KiB on disk
        fh.seek(1024 ** 3)
        fh.write(b"x")
    monkeypatch.setattr(rclone, "CACHE_DIR", tmp_path)
    use = health.HealthModel().cache_usage()
    assert use is not None and use["used_gb"] < 0.01
