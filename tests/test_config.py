"""Unit tests for settings persistence (app/config.py)."""
import json

import pytest

from app import config


@pytest.fixture
def settings(tmp_path, monkeypatch):
    f = tmp_path / "settings.json"
    monkeypatch.setattr(config, "SETTINGS_FILE", f)
    monkeypatch.setattr(config, "_cache", None)
    return f


def test_defaults_when_missing(settings):
    assert config.load(refresh=True)["poll_interval"] == config.DEFAULTS["poll_interval"]


def test_bom_file_loads(settings):
    settings.write_bytes(b'\xef\xbb\xbf{"poll_interval": 5}')   # PowerShell writes a BOM
    assert config.load(refresh=True)["poll_interval"] == 5


def test_unreadable_file_is_never_overwritten(settings):
    settings.write_bytes(b'{"poll_interval": 7, "x": "\xe9"}')  # invalid UTF-8
    config.load(refresh=True)
    before = settings.read_bytes()
    config.save({"poll_interval": 3})
    assert settings.read_bytes() == before


def test_save_keeps_valid_and_drops_invalid(settings):
    settings.write_text('{"poll_interval": 4}', encoding="utf-8")
    config.load(refresh=True)
    config.save({"poll_interval": 3, "not_a_key": 1})
    disk = json.loads(settings.read_text())
    assert disk["poll_interval"] == 3 and "not_a_key" not in disk
