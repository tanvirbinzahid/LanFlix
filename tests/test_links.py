"""Unit tests for the mount-link registry (app/links.py).

These run in milliseconds and never touch the real mount-links.json:
LINKS_FILE is pointed at a temp folder for every test.
"""
import json
import os

import pytest

from app import links


@pytest.fixture
def registry(tmp_path, monkeypatch):
    f = tmp_path / "mount-links.json"
    monkeypatch.setattr(links, "LINKS_FILE", f)
    monkeypatch.setattr(links, "SELFTEST", False)
    return f


def test_missing_file_gives_in_memory_seed(registry):
    d = links.load_links()
    assert d["active"] == "main"
    assert not registry.exists()          # loading never creates the file


MEDIA = r"D:\mnt\media" if os.name == "nt" else "/srv/mnt/media"


def test_save_and_reload_roundtrip(registry):
    entries = [
        {"name": "Plex Media", "remote": "DhakaFlixAll:", "target": MEDIA},
        {"name": "main", "remote": "DhakaFlix:", "target": MEDIA},
    ]
    assert links.save_registry("Plex Media", entries)["ok"]
    assert json.loads(registry.read_text())["active"] == "Plex Media"
    assert [l["name"] for l in links.load_links()["links"]] == ["Plex Media", "main"]


@pytest.mark.parametrize("bad", [
    {"name": "", "remote": "X:", "target": r"D:\x"},          # empty name
    {"name": "a", "remote": "no-colon", "target": r"D:\x"},   # not rclone syntax
    {"name": "a", "remote": "X:", "target": "relative"},      # not absolute
    {"name": "a", "remote": "X:", "target": "C:\\"},          # drive root
    {"name": "a", "remote": "X:", "target": r"C:\Windows"},   # system folder
])
def test_invalid_entries_are_rejected(registry, bad):
    assert not links.save_registry("a", [bad])["ok"]
    assert not registry.exists()


def test_active_must_exist(registry):
    e = [{"name": "main", "remote": "X:", "target": r"D:\x"}]
    assert not links.save_registry("ghost", e)["ok"]


@pytest.mark.skipif(os.name != "nt", reason="Windows path rules (Linux: tests/test_cli.py)")
@pytest.mark.parametrize("target,refused", [
    ("C:\\", True),
    (r"C:\Windows\Temp\m", True),
    (r"D:\Media\mount", False),
])
def test_protected_reason(target, refused):
    assert (links.protected_reason(target) is not None) == refused
