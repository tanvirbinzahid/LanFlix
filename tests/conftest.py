"""Shared pytest setup: make the app package and bundled PySide6 importable."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT / "pyside6_deps", ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _scan_cut_file(tmp_path, monkeypatch):
    """The watcher's note of cut-off scans must never land in the real settings folder."""
    from app import scancut
    monkeypatch.setattr(scancut, "STATE", tmp_path / "scan-cut.json")
