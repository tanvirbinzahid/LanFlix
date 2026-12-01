"""System tray icon with quick-action menu."""
from __future__ import annotations

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import (QAction, QColor, QIcon, QPainter, QPixmap,
                           QLinearGradient, QPen)
from PySide6.QtWidgets import QMenu, QSystemTrayIcon


def app_icon() -> QIcon:
    """Painted brand mark — cyan diamond on dark rounded square. No assets needed."""
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    # rounded backdrop
    grad = QLinearGradient(0, 0, 0, 64)
    grad.setColorAt(0.0, QColor("#0d1a2e"))
    grad.setColorAt(1.0, QColor("#05070d"))
    p.setBrush(grad)
    p.setPen(QPen(QColor("#00c8e8"), 2))
    p.drawRoundedRect(3, 3, 58, 58, 14, 14)
    # diamond
    d = QPen(QColor("#00c8e8"), 4)
    d.setCapStyle(Qt.RoundCap)
    p.setPen(d)
    p.drawLine(32, 16, 48, 32)      # top-right edge
    p.drawLine(48, 32, 32, 48)
    p.drawLine(32, 48, 16, 32)
    p.drawLine(16, 32, 32, 16)
    # play triangle core
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#14e085"))
    pts = [ (27, 24), (41, 32), (27, 40) ]
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QPolygonF
    p.drawPolygon(QPolygonF([QPointF(*pt) for pt in pts]))
    p.end()
    return QIcon(pm)


class TrayController(QObject):
    """Owns QSystemTrayIcon; routes menu actions to backend.requestAction."""

    def __init__(self, window, backend, parent=None):
        super().__init__(parent)
        self.window = window
        self.backend = backend

        self.tray = QSystemTrayIcon(app_icon(), self)
        self.tray.setToolTip("LANflix — Local ISP Plex Server")

        # Keep an explicit reference: Qt does not own the menu, so a parentless
        # QMenu held only by this local would be garbage-collected.
        menu = QMenu()
        self._menu = menu
        self._add(menu, "Show / Hide", self._toggle_window)

        menu.addSeparator()
        rc = menu.addMenu("rclone")
        self._add(rc, "Start", lambda: backend.requestAction("start_rclone"))
        self._add(rc, "Remount", lambda: backend.requestAction("remount"))
        self._add(rc, "Stop", lambda: backend.requestAction("stop_rclone"))

        pl = menu.addMenu("Plex")
        self._add(pl, "Start", lambda: backend.requestAction("start_plex"))
        self._add(pl, "Restart", lambda: backend.requestAction("restart_plex"))
        self._add(pl, "Stop", lambda: backend.requestAction("stop_plex"))

        # Quick links (mirrors the Library page; rebuilt when they change)
        self._links_menu = menu.addMenu("Links")
        self._rebuild_links_menu()
        backend.linksChanged.connect(lambda _payload: self._rebuild_links_menu())

        menu.addSeparator()
        self._add(menu, "Quit", backend.quitApp)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_activated)

        backend.toastRequested.connect(self._on_toast)
        self.tray.show()

    @staticmethod
    def _add(menu, label, fn):
        act = QAction(label, menu)
        act.triggered.connect(fn)
        menu.addAction(act)
        return act

    def _rebuild_links_menu(self):
        from . import config
        m = self._links_menu
        m.clear()
        try:
            links = config.load().get("links") or []
        except Exception:
            links = []
        if not links:
            m.setEnabled(False)
            empty = QAction("(no links configured)", m)
            empty.setEnabled(False)
            m.addAction(empty)
            return
        m.setEnabled(True)
        for item in links:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            url = str(item.get("url", "")).strip()
            if not name or not url:
                continue
            icon = str(item.get("icon", "")).strip()
            label = f"{icon} {name}".strip()
            self._add(m, label, lambda checked=False, u=url: self.backend.openLink(u))

    def _on_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self._toggle_window()

    def _toggle_window(self):
        if self.window.isVisible():
            self.window.hide()
        else:
            self.window.showNormal()   # also un-minimizes
            self.window.raise_()
            self.window.requestActivate()

    def _on_toast(self, kind, title, msg):
        # Balloon only when the main window is hidden; in-app toasts cover the rest.
        if not self.window.isVisible():
            icons = {
                0: QSystemTrayIcon.Information,
                1: QSystemTrayIcon.Information,
                2: QSystemTrayIcon.Warning,
                3: QSystemTrayIcon.Critical,
            }
            try:
                self.tray.showMessage(title, msg, icons.get(kind, QSystemTrayIcon.Information), 4000)
            except Exception:
                pass
