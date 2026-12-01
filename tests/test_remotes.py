"""Unit tests for adding HTTP/FTP servers (app/remotes.py input parsing)."""
import pytest

from app import remotes


def parse(**kw):
    return remotes.parse_server(kw)


def test_http_gets_scheme_and_trailing_slash():
    srv, err = parse(name="Flix14", kind="http", address="172.16.50.14/DHAKA-FLIX-14")
    assert err == "" and srv["url"] == "http://172.16.50.14/DHAKA-FLIX-14/"


def test_ftp_url_with_port_and_folder():
    srv, _ = parse(name="Circle", kind="ftp", address="ftp://10.16.100.244:2121/Movies/")
    assert (srv["host"], srv["port"], srv["path"]) == ("10.16.100.244", 2121, "Movies")


def test_ftp_defaults_to_anonymous_on_port_21():
    srv, _ = parse(name="Anon", kind="ftp", address="ftp.example.com")
    assert srv["port"] == 21 and srv["user"] == "anonymous" and srv["password"]


def test_ftp_login_kept_and_ftps_flag():
    srv, _ = parse(name="Mine", kind="ftp", address="ftps://h.local", user="u", password="p:,w")
    assert srv["user"] == "u" and srv["password"] == "p:,w" and srv["tls"] is True


@pytest.mark.parametrize("kw", [
    dict(name="has space", kind="ftp", address="h"),
    dict(name="-dash", kind="ftp", address="h"),
    dict(name="ok", kind="smb", address="h"),
    dict(name="ok", kind="ftp", address=""),
    dict(name="ok", kind="ftp", address="bad host!"),
    dict(name="ok", kind="ftp", address="h", port="99999"),
    dict(name="ok", kind="http", address="http:///nohost"),
])
def test_invalid_input_rejected(kw):
    srv, err = remotes.parse_server(kw)
    assert srv is None and err


def test_selftest_mode_never_calls_rclone(monkeypatch):
    monkeypatch.setattr(remotes, "SELFTEST", True)
    monkeypatch.setattr(remotes, "_rclone", lambda: (_ for _ in ()).throw(AssertionError("rclone called")))
    r = remotes.add_server({"name": "X", "kind": "ftp", "address": "ftp://h/Movies"})
    assert r["ok"] and r["remote"] == "X:/Movies"
