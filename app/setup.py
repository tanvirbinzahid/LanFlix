"""First-run setup probes (release-plan §5, detect-and-confirm scope).

Read-only: every value in probe_all() comes from a real probe built on the
existing detection chains (detect_rclone / RcloneManager / remote_info /
mount_healthy / PlexManager / PLEX_DATA). Nothing here writes to disk,
downloads anything, or starts a process. A failed probe yields an honest
failure row (chip + failure text, optional guidance link) — never a fake
tick.

The only first-run state the app persists is `first_run_done` in
settings.json, written exclusively by QmlBackend.completeSetup() via
config.save() (the single sanctioned save path).
"""
from __future__ import annotations

import platform
import sys
from pathlib import Path

from . import config
from . import links
from .rclone import SELFTEST

# Guidance links are the ONLY install pointers the UI may offer (plan §3/§4):
# open in the browser, never download or execute.
RCLONE_DL_URL = "https://rclone.org/downloads/"
PLEX_DL_URL = "https://www.plex.tv/media-server-downloads/"

_ROW_LABELS = ("PYTHON RUNTIME", "RCLONE", "REMOTE SOURCE",
               "MEDIA MOUNT", "PLEX MEDIA SERVER", "EXISTING CONFIG")


def _row(label: str, ok: bool, chip: str, detail: str,
         hint: str | None = None, link: str | None = None) -> dict:
    row = {"label": label, "ok": bool(ok), "chip": chip, "detail": detail}
    if hint:
        row["hint"] = hint
    if link:
        row["link"] = link
    return row


def _probe_python() -> dict:
    return _row("PYTHON RUNTIME", True, "OK",
                f"Python {platform.python_version()} · {sys.executable}")


def _probe_rclone() -> dict:
    from .rclone import detect_rclone, RcloneManager
    path = detect_rclone()
    version = RcloneManager.version()
    if version != "unknown":
        return _row("RCLONE", True, "OK", f"{version} · {path}")
    return _row("RCLONE", False, "NOT FOUND",
                "no working rclone was found on this machine",
                hint="Install rclone from the official page, then press Re-check.",
                link=RCLONE_DL_URL)


def _probe_remote() -> dict:
    from .rclone import remote_info
    infos = remote_info()
    active_remote = links.active_remote()
    if not infos:
        return _row("REMOTE SOURCE", False, "NONE",
                    f"no rclone remotes are configured (active link points at {active_remote})",
                    hint="Create one with `rclone config` in a terminal, then press Re-check.")
    names = [str(i.get("name", "?")) for i in infos]
    act = next((i for i in infos if str(i.get("name", "")) == active_remote.rstrip(":")), None)
    kind = act.get("type") if act else None
    detail = (f"{len(names)} remote(s) configured · "
              f"active link points at {active_remote}"
              + (f" ({kind})" if kind else ""))
    return _row("REMOTE SOURCE", True, "OK", detail)


def _probe_mount() -> dict:
    from .rclone import RcloneManager
    act = links.active()
    if RcloneManager.mount_healthy():
        return _row("MEDIA MOUNT", True, "OK",
                    f"active link “{act['name']}” → {act['remote']} "
                    f"mounted at {act['target']}")
    return _row("MEDIA MOUNT", False, "NOT MOUNTED",
                f"active link “{act['name']}” ({act['remote']} → {act['target']}) "
                f"is not currently mounted — start it from the dashboard")


def _probe_plex() -> dict:
    from .plexm import (PlexManager, PLEX_DATA, detect_plex_exe,
                        plex_base_url)
    exe = detect_plex_exe()
    exe_found = Path(exe).exists() if exe else False
    procs = len(PlexManager.processes())
    api = PlexManager.reachable() if procs else False
    data_dir = PLEX_DATA.exists()
    base = plex_base_url()
    if exe_found and procs and api:
        # The one fact a fresh install MUST know: Plex's default is to empty
        # its trash after every scan, which turns a transient mount error into
        # permanently dropped library items. Report the live value, never an
        # assumption — "unknown" is honest, "protected" is not.
        detail = f"running · {procs} process(es) · API at {base}"
        try:
            risk = PlexManager.trash_risk()
        except Exception:
            risk = {"known": False}
        if not risk.get("known"):
            return _row("PLEX MEDIA SERVER", True, "OK", detail)
        if risk.get("risky"):
            return _row("PLEX MEDIA SERVER", False, "TRASH RISK",
                        detail + " · empty trash after scan is ON",
                        hint="A failed scan can then permanently drop library "
                             "items. The dashboard turns this off on its next "
                             "start — or turn it off now in Plex → Settings → "
                             "Library, then press Re-check.")
        return _row("PLEX MEDIA SERVER", True, "OK",
                    detail + " · trash emptying off (protected)")
    if exe_found and procs:
        return _row("PLEX MEDIA SERVER", False, "API DOWN",
                    "a Plex Media Server process is up but the local API "
                    f"({base}) is not answering yet")
    if exe_found:
        return _row("PLEX MEDIA SERVER", False, "STOPPED",
                    "Plex Media Server is installed but not running — "
                    "start it from the dashboard",
                    hint="The dashboard's Plex card starts it once the mount is healthy.")
    if data_dir:
        return _row("PLEX MEDIA SERVER", False, "NOT SET UP",
                    "no Plex Media Server install found (data dir exists at "
                    f"{PLEX_DATA})")
    return _row("PLEX MEDIA SERVER", False, "NOT INSTALLED",
                "no Plex Media Server install or data dir was found",
                hint="Install it from Plex, then press Re-check.",
                link=PLEX_DL_URL)


def _probe_config() -> dict:
    s_exists = config.SETTINGS_FILE.exists()
    l_exists = links.LINKS_FILE.exists()
    if s_exists and l_exists:
        preset = config.match_preset()
        label = ("custom" if preset is None
                 else config.CACHE_PRESETS[preset]["label"].lower())
        return _row("EXISTING CONFIG", True, "OK",
                    f"settings.json + mount-links.json present · cache profile: {label}")
    if s_exists or l_exists:
        missing = "mount-links.json" if s_exists else "settings.json"
        return _row("EXISTING CONFIG", True, "PARTIAL",
                    f"found {'settings.json' if s_exists else 'mount-links.json'} — "
                    f"missing {missing} (created on first save)")
    return _row("EXISTING CONFIG", False, "NONE",
                "no existing settings.json or mount-links.json — "
                "this looks like a fresh install")


def _selftest_fixture() -> dict:
    """Deterministic probe result for the sandbox (PLEXCTRL_SELFTEST).

    The production UI renders whatever JSON this returns — identical code
    path, but the sandbox runs no subprocess/HTTP/network. Values are fixed
    so selftest assertions stay stable; every row reports ok=True so the
    happy-path layout is exercised (failure rows share the same shape and
    are covered by the row-shape unit checks)."""
    return {
        "selftest": True,
        "rows": [
            _row("PYTHON RUNTIME", True, "OK",
                 f"Python {platform.python_version()} · selftest sandbox"),
            _row("RCLONE", True, "OK",
                 "rclone v1.74.4 · <app>/rclone/rclone.exe"),
            _row("REMOTE SOURCE", True, "OK",
                 "1 remote configured (http) · active link points at DhakaFlixAll:"),
            _row("MEDIA MOUNT", True, "OK",
                 "active link “main” → DhakaFlixAll: mounted at M:\\PLEX\\media-mount"),
            _row("PLEX MEDIA SERVER", True, "OK",
                 "running · 1 process(es) · API at http://127.0.0.1:32400"),
            _row("EXISTING CONFIG", True, "OK",
                 "settings.json + mount-links.json present · cache profile: balanced"),
        ],
    }


def probe_all() -> dict:
    """Run every setup probe and return {"rows": [...]} (JSON-serialisable).

    Each builder is wrapped so one unexpected failure degrades to an honest
    failure row instead of killing the whole probe."""
    if SELFTEST:
        return _selftest_fixture()

    builders = (_probe_python, _probe_rclone, _probe_remote,
                _probe_mount, _probe_plex, _probe_config)
    rows = []
    for i, b in enumerate(builders):
        label = _ROW_LABELS[i]
        try:
            rows.append(b())
        except Exception as e:  # honest failure, never a fake tick
            rows.append(_row(label, False, "ERROR", f"probe failed: {e}"))
    return {"selftest": False, "rows": rows}
