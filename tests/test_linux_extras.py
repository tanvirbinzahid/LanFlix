"""Linux/Android additions: Plex migration helpers, zombie filter, no-systemd paths."""
import importlib.util
import os
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
posix = pytest.mark.skipif(os.name == "nt", reason="POSIX /proc rules")


def _migrate():
    spec = importlib.util.spec_from_file_location("plexmig", ROOT / "tools" / "plex-migrate-windows.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_prefs_drop_windows_paths_and_force_safety():
    m = _migrate()
    xml = m.to_xml({"MachineIdentifier": "abc", "autoEmptyTrash": True, "DlnaEnabled": False,
                    "TranscoderTempDirectory": "M:\\PLEX\\TEMp", "HardwareAccelEncoderDevice": "NVENC",
                    "_10de-TranscodeCountLimit": 0, "FriendlyName": 'a "quoted" & <name>'})
    assert 'MachineIdentifier="abc"' in xml and 'DlnaEnabled="0"' in xml
    assert 'autoEmptyTrash="0"' in xml and 'ScheduledLibraryUpdatesEnabled="1"' in xml
    assert "TEMp" not in xml and "NVENC" not in xml and "_10de" not in xml
    import xml.etree.ElementTree as ET
    assert ET.fromstring(xml.split("?>", 1)[1]).attrib["FriendlyName"] == 'a "quoted" & <name>'


def test_rewrite_sql_moves_only_the_mount_prefix():
    m = _migrate()
    db = sqlite3.connect(":memory:")
    db.executescript("CREATE TABLE section_locations(root_path TEXT);"
                     "CREATE TABLE media_parts(file TEXT);")
    src = "M:\\PLEX\\media-mount"
    db.executemany("INSERT INTO section_locations VALUES (?)",
                   [(src + "\\English Movies",), ("E:\\Movies",), (src,), (src + "-old\\x",)])
    db.executemany("INSERT INTO media_parts VALUES (?)",
                   [(src + "\\TV\\It's ★ A\\S01\\e1.mkv",), ("E:\\Movies\\a.mkv",), ("",),
                    ("\\\\?\\" + src + "\\Long\\x.mkv",)])
    db.executescript(m.rewrite_sql(src, "/srv/media-mount"))
    assert [r[0] for r in db.execute("SELECT root_path FROM section_locations")] == [
        "/srv/media-mount/English Movies", "E:\\Movies", "/srv/media-mount", src + "-old\\x"]
    assert [r[0] for r in db.execute("SELECT file FROM media_parts")] == [
        "/srv/media-mount/TV/It's ★ A/S01/e1.mkv", "E:\\Movies\\a.mkv", "", "/srv/media-mount/Long/x.mkv"]


@posix
def test_zombies_are_not_running():
    from app import posix as px
    import subprocess
    import time
    p = subprocess.Popen(["sleep", "0"])
    time.sleep(0.3)                       # exited but not reaped yet → zombie
    assert px._zombie(p.pid)
    assert p.pid not in [x["pid"] for x in px.processes_named("sleep")]
    p.wait()


@posix
def test_service_install_without_systemd_points_to_supervisor(monkeypatch, capsys):
    from app import cli_manage as m
    real = os.path.isdir
    monkeypatch.setattr(os.path, "isdir", lambda p: False if p == "/run/systemd/system" else real(p))
    assert m.service(type("A", (), {"action": "install", "enable": True, "allow_other": False})()) == 1
    assert "lanflix-svc" in capsys.readouterr().out


def test_plex_direct_reports_missing_install(monkeypatch, tmp_path):
    if sys.platform == "win32":
        pytest.skip("Linux launcher")
    from app import plexm
    monkeypatch.setattr(plexm, "PMS_HOME", tmp_path)
    monkeypatch.setattr(plexm, "_pms_pids", lambda: [])
    r = plexm._direct("start")
    assert not r["ok"] and "not installed" in r["msg"]


def test_plex_local_off_never_touches_local_plex(monkeypatch):
    """Plex moved to another machine: start/stop/restart must refuse, so a
    second server with the same identity can never be started here."""
    from app import plexm
    monkeypatch.setattr(plexm, "SELFTEST", False)
    monkeypatch.setattr(plexm, "load", lambda: {"plex_local": False})
    launched = []
    monkeypatch.setattr(plexm.subprocess, "Popen", lambda *a, **k: launched.append(a))
    monkeypatch.setattr(plexm.subprocess, "run", lambda *a, **k: launched.append(a))
    for fn in (plexm.PlexManager.start, plexm.PlexManager.stop, plexm.PlexManager.restart):
        r = fn()
        assert not r["ok"] and "another server" in r["msg"]
    assert launched == []


def test_plex_local_is_a_saved_bool_setting():
    from app import config
    assert config.DEFAULTS["plex_local"] is True and "plex_local" in config._BOOL_KEYS
