"""Shared pytest setup: make the app package and bundled PySide6 importable."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT / "pyside6_deps", ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
