"""CLI tests: argument parsing everywhere, Linux path rules on POSIX."""
import os

import pytest

from app import cli, links


def test_parser_has_all_commands():
    p = cli.build_parser()
    for argv in (["doctor"], ["status", "--json"], ["server", "list"],
                 ["server", "add", "ftp", "Circle", "ftp://10.0.0.1/Movies", "--user", "u"],
                 ["link", "add", "a", "A:", "/srv/media/a"], ["link", "use", "a"],
                 ["mount", "--allow-other"], ["unmount", "--lazy"], ["plex", "scan", "3"],
                 ["service", "install", "--enable"]):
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
def test_unit_text_runs_mount_in_foreground():
    u = cli.unit_text(allow_other=True)
    assert "Type=notify" in u and "mount --foreground --allow-other" in u and "unmount --lazy" in u
