"""Render the LANflix brand mark to assets/LANflix.ico.

The mark is ALREADY painted in code by app/tray.py::app_icon() — that is the
in-app and tray icon, and it needs no asset file. But LANflix.exe is compiled
by csc.exe with no icon resource, so Explorer, the taskbar and any shortcut
show a generic blank page icon. This script renders the SAME design at several
sizes into one .ico, which build-release.ps1 then passes to csc via
/win32icon: so the file icon and the in-app icon are the same mark.

Run (offscreen, no window):
    python tools/make_icon.py

Re-run only when the brand mark changes; the generated .ico is committed so a
build does not depend on this script having been run.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pyside6_deps"))
sys.path.insert(0, str(ROOT))

import os  # noqa: E402

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtGui import (QColor, QGuiApplication, QIcon, QLinearGradient,  # noqa: E402
                           QPainter, QPen, QPixmap, QPolygonF)

# A QGuiApplication is REQUIRED before any QPixmap: without one Qt aborts the
# process with no traceback (observed as a silent exit 0 and no output file).
_app = QGuiApplication(sys.argv)


def render(size: int) -> QPixmap:
    """The app_icon() design, scaled to `size`. Geometry is expressed in the
    original 64px space and scaled by s so every size is pixel-proportional."""
    s = size / 64.0
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)

    grad = QLinearGradient(0, 0, 0, size)
    grad.setColorAt(0.0, QColor("#0d1a2e"))
    grad.setColorAt(1.0, QColor("#05070d"))
    p.setBrush(grad)
    p.setPen(QPen(QColor("#00c8e8"), max(1.0, 2 * s)))
    p.drawRoundedRect(3 * s, 3 * s, 58 * s, 58 * s, 14 * s, 14 * s)

    d = QPen(QColor("#00c8e8"), max(1.0, 4 * s))
    d.setCapStyle(Qt.RoundCap)
    p.setPen(d)
    for x1, y1, x2, y2 in ((32, 16, 48, 32), (48, 32, 32, 48),
                           (32, 48, 16, 32), (16, 32, 32, 16)):
        p.drawLine(QPointF(x1 * s, y1 * s), QPointF(x2 * s, y2 * s))

    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#14e085"))
    p.drawPolygon(QPolygonF([QPointF(27 * s, 24 * s),
                             QPointF(41 * s, 32 * s),
                             QPointF(27 * s, 40 * s)]))
    p.end()
    return pm


def main() -> int:
    out = ROOT / "assets" / "LANflix.ico"
    out.parent.mkdir(exist_ok=True)

    # Sizes Windows actually uses: 16 (Explorer list), 32 (desktop/taskbar),
    # 48 (large icons), 64/128/256 (extra-large + shell previews).
    icon = QIcon()
    for px in (16, 32, 48, 64, 128, 256):
        icon.addPixmap(render(px))

    # QPixmap.save writes a single-image .ico; write the multi-size ICO by
    # hand so Windows can pick the right resolution (a 256px-only ico looks
    # muddy at 16px).
    pngs = {}
    for px in (16, 32, 48, 64, 128, 256):
        tmp = out.parent / f"_tmp{px}.png"
        render(px).save(str(tmp), "PNG")
        pngs[px] = tmp.read_bytes()
        tmp.unlink()

    import struct

    n = len(pngs)
    header = struct.pack("<HHH", 0, 1, n)          # reserved, type=icon, count
    entries = b""
    offset = 6 + 16 * n
    body = b""
    for px, data in pngs.items():
        w = 0 if px >= 256 else px                 # 0 means 256 in the format
        h = 0 if px >= 256 else px
        entries += struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32,
                               len(data), offset)
        offset += len(data)
        body += data
    out.write_bytes(header + entries + body)

    print(f"wrote {out}  ({out.stat().st_size:,} bytes, {n} sizes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
