"""LANflix (Local ISP Plex Server) — app package.

Layout:
    config.py   settings persistence (atomic writes, defaults merge)
    util.py     process/PowerShell/log-tail/system-stat helpers
    stats.py    rolling history store
    rclone.py   RcloneManager (mount lifecycle + health)
    plexm.py    PlexManager (service lifecycle + HTTP API)
    health.py   media-pipeline health model (classification + diagnostics)
    links.py    mount-link registry (mount-links.json)
    setup.py    first-run read-only setup probes (detect-and-confirm)
    bridge.py   QmlBackend — Qt bridge exposing everything to QML
    tray.py     system-tray controller
    main.py     entry point
"""

__version__ = "2.2.0"
