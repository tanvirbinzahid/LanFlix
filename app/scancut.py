"""Library scans that a mount reset or a network outage cut off.

Plex stamps such a scan as finished (`scannedAt`) although it skipped the folders it could not
read: the TV library on 2026-12-25, cut off at 18:30:22 and stamped 18:30:57, while Plex's own log
said "did not complete" for five of its six server folders. The watcher notes the cut here, on
disk, so a restart does not lose it.
"""
from __future__ import annotations

import json
import time

from .config import DATA_DIR

STATE = DATA_DIR / "scan-cut.json"        # {library key: wall time of the cut}


def load() -> dict[str, float]:
    try:
        return {str(k): float(t) for k, t in json.loads(STATE.read_text(encoding="utf-8")).items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def save(cut: dict[str, float]) -> None:
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cut), encoding="utf-8")
        tmp.replace(STATE)
    except OSError:
        pass


def note(sections) -> None:
    if sections:
        now = time.time()
        save({**load(), **{str(s): now for s in sections}})


def still_open(stamps: dict[str, float], grace: float) -> dict[str, float]:
    """Cut-off libraries with no real scan since: Plex's stamp comes within `grace` seconds of the
    cut, a later one belongs to a new scan. Finished ones are dropped from the note."""
    known = load()
    cut = {k: t for k, t in known.items() if k in stamps and stamps[k] <= t + grace}
    if cut != known:
        save(cut)
    return cut
