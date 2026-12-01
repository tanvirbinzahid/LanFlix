#!/usr/bin/env python3
"""plex-controller.pyw — thin launcher for the modernized controller.

The application lives in the app/ package (backend managers, QML bridge,
tray, Main.qml). This shim only bootstraps sys.path so the existing boot
chain (launch-controller.vbs -> start-rclone-mount.ps1 -> this file) keeps
working unchanged. Run with python.exe for console debugging.

The pre-modernization single-file version is preserved at
"old scripts/plex-controller.pyw.bak-20260825-monolith".
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

if __name__ == "__main__":
    from app.main import run
    run()
