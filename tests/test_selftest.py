"""Runs the full offscreen GUI harness (tests/selftest.py) as one pytest test.

The harness loads every QML page against fixtures, clicks through dialogs and
the setup wizard, writes screenshots to .selftest/ and must report 0 QML
warnings. It never touches Plex, rclone, settings.json or mount-links.json.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(os.name != "nt", reason="Qt dashboard + bundled PySide6 are Windows-only")
def test_gui_selftest_passes():
    r = subprocess.run(
        [sys.executable, str(ROOT / "tests" / "selftest.py")],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=600, cwd=ROOT, creationflags=0x08000000,  # CREATE_NO_WINDOW
    )
    out = r.stdout + r.stderr
    failures = [line for line in out.splitlines() if line.startswith("FAIL")]
    assert r.returncode == 0 and "SELFTEST PASSED" in out, (
        "selftest failed:\n" + "\n".join(failures[:30]) + "\n...\n" + out[-2000:]
    )
