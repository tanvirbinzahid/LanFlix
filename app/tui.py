"""`lanflix dashboard` — live terminal dashboard (curses, Linux / Termux).

Layout is produced by render(snapshot, ...) as plain (text, style) segments,
so it is testable without a terminal; curses only paints it. Data comes from
app.engine.Engine on a worker thread, so a slow mount never freezes the UI —
render() itself never touches the disk or the network.

Panels (two columns when the terminal is >= 100 wide, one column on a phone
held upright): MOUNT · PLEX · NOW PLAYING · SYSTEM · EVENTS.
"""
from __future__ import annotations

import textwrap
import threading
import time

from . import __version__
from .engine import Engine, recent_events

STAGES = ("REMOTE", "RCLONE", "MOUNT", "PLEX", "STREAM")
SPARK = "▁▂▃▄▅▆▇█"
KEYS = ("[m]ount [u]nmount [r]emount · [p]lex [P] restart · [s]can · [t]rash guard · "
        "[a]uto-heal · [l]ogs · [q]uit")
KEYS_SHORT = "m/u/r mount  p/P plex  s scan  l logs  q quit"
NAV = "1-7 / Tab: screens · : actions · ? help · q quit"
OVERVIEW_KEYS = "Enter actions · m/u/r mount · p/P plex · s scan · a auto-heal · l logs"
STATE_STYLE = {"ok": "ok", "slow": "warn", "degraded": "warn", "reconnecting": "accent",
               "disconnected": "bad", "jammed": "bad", "unknown": "dim"}
TWO_COL = 100            # columns needed for the side-by-side layout
WAITING_WARN = 200       # unanswered FUSE requests worth a yellow mark (jam = 1000)

Seg = tuple[str, str]
Row = list[Seg]


# ── small formatters ──────────────────────────────────────────────────────
def _bar(pct: float, width: int = 12) -> str:
    n = max(0, min(width, round((pct or 0) / 100 * width)))
    return "█" * n + "░" * (width - n)


def _spark(vals, width: int = 16) -> str:
    v = list(vals)[-width:]
    if not v:
        return ""
    return "".join(SPARK[min(7, int(max(0, x) / 100 * 7.99))] for x in v)


def _ago(s) -> str:
    if s is None:
        return "-"
    s = int(s)
    return f"{s}s" if s < 120 else (f"{s // 60}m" if s < 7200 else f"{s // 3600}h")


def _mb(n) -> str:
    n = float(n or 0)
    return f"{n / 1024 ** 3:.1f} GB" if n >= 1024 ** 3 else f"{n / 1024 ** 2:.0f} MB"


def _rate(bps) -> str:
    return f"{float(bps or 0) / 1024 ** 2:.2f} MB/s"


def _pct_style(p, warn=75, bad=90) -> str:
    p = p or 0
    return "bad" if p >= bad else "warn" if p >= warn else "accent"


def _len(row: Row) -> int:
    return sum(len(t) for t, _ in row)


def _fit(row: Row, width: int) -> Row:
    """Cut a row to *width* characters, then pad it to exactly that width."""
    out: Row = []
    room = width
    for t, s in row:
        if room <= 0:
            break
        if len(t) > room:
            t = t[: max(0, room - 1)] + "…" if room > 1 else t[:room]
        out.append((t, s))
        room -= len(t)
    if room > 0:
        out.append((" " * room, ""))
    return out


def box(title: str, body: list[Row], width: int, style: str = "head",
        note: str = "", note_style: str = "dim") -> list[Row]:
    """A framed panel exactly *width* characters wide."""
    width = max(20, width)
    inner = width - 4
    head = f" {title} "
    tail = f" {note} " if note else ""
    fill = max(1, width - 3 - len(head) - len(tail) - 1)
    rows: list[Row] = [[("╭─", "frame"), (head, style), ("─" * fill, "frame"),
                        (tail, note_style), ("─╮", "frame")]]
    if not body:
        body = [[("—", "dim")]]
    for r in body:
        rows.append([("│ ", "frame")] + _fit(r, inner) + [(" │", "frame")])
    rows.append([("╰" + "─" * (width - 2) + "╯", "frame")])
    return rows


def side_by_side(left: list[Row], right: list[Row], lw: int, rw: int, gap: int = 1) -> list[Row]:
    out: list[Row] = []
    for i in range(max(len(left), len(right))):
        lrow = left[i] if i < len(left) else [(" " * lw, "")]
        rrow = right[i] if i < len(right) else [(" " * rw, "")]
        out.append(_fit(lrow, lw) + [(" " * gap, "")] + rrow)
    return out


# ── pipeline ──────────────────────────────────────────────────────────────
def stages(st: dict) -> list[tuple[str, str]]:
    """(name, style) for the 5-stage pipeline REMOTE→RCLONE→MOUNT→PLEX→STREAM."""
    h = st.get("health", {})
    state = h.get("state", "unknown")
    remote_ok = state in ("ok", "slow") or (state == "degraded" and not h.get("remote_errors"))
    rclone = st.get("rclone", {}).get("running")
    mount = st.get("mount", {}).get("healthy")
    plex = st.get("plex", {}).get("reachable")
    out = [("REMOTE", "ok" if remote_ok else ("warn" if rclone else "bad")),
           ("RCLONE", "ok" if rclone else "bad"),
           ("MOUNT", STATE_STYLE.get(state, "dim") if rclone else "bad"),
           ("PLEX", "ok" if plex else ("warn" if st.get("plex", {}).get("running") else "bad"))]
    out.append(("STREAM", "ok" if all(s == "ok" for _, s in out) else
                ("warn" if mount and plex else "bad")))
    return out


def _pipeline(st: dict, width: int) -> Row:
    sep, dot = ("  ──▶  ", "● ") if width >= 70 else (" ▸ ", "● ") if width >= 56 else (" ", "●")
    seg: Row = [("  ", "")]
    for i, (name, s) in enumerate(stages(st)):
        seg += [(dot + name, s)] + ([(sep, "dim")] if i < 4 else [])
    return seg


def _cut(row: Row, width: int) -> Row:
    """Never draw past the screen edge (curses would wrap or drop the line)."""
    out: Row = []
    room = width
    for t, s in row:
        if room <= 0:
            break
        out.append((t[:room], s))
        room -= len(t[:room])
    return out


# ── panels ────────────────────────────────────────────────────────────────
def _mount_panel(st: dict, w: int) -> list[Row]:
    h = st["health"]
    lk = st.get("link", {})
    lat = h.get("latency_ms")
    waiting = h.get("fuse_waiting")
    cache = h.get("cache") or {}
    errs = h.get("remote_errors", 0) or 0
    body: list[Row] = [
        [(f"{lk.get('remote', '')} → {lk.get('target', '')}", "")],
        [("latency ", "dim"), (f"{lat:.0f} ms" if lat is not None else "-",
                               "warn" if (lat or 0) > 2000 else ""),
         ("   folders ", "dim"), (str(h.get("listing_count") if h.get("listing_count") is not None else "-"), "")],
        [("rclone up ", "dim"), (_ago(h.get("rclone_uptime_s")), ""),
         ("   errors 5m ", "dim"), (str(errs), "warn" if errs else "")],
    ]
    if waiting is not None:
        body.append([("waiting requests ", "dim"),
                     (f"{waiting:,}", "bad" if h.get("state") == "jammed"
                      else "warn" if waiting >= WAITING_WARN else "ok"),
                     ("  (stuck if thousands)" if waiting >= WAITING_WARN else "", "dim")])
    if cache:
        pct = cache.get("pct")
        body.append([("cache ", "dim"), (_bar(pct or 0, 10), _pct_style(pct, 90, 98)),
                     (f" {cache.get('used_gb', '-')}/{cache.get('limit_gb', '-')} GB", "")])
    note = h.get("state", "unknown")
    return box("MOUNT", body, w, note=note, note_style=STATE_STYLE.get(note, "dim"))


def _plex_panel(st: dict, w: int) -> list[Row]:
    p = st.get("plex", {})
    perf = p.get("perf") or {}
    rep = st.get("_folders") or {}
    body: list[Row] = []
    if p.get("reachable"):
        state = perf.get("state") or "ok"
        ms = perf.get("db_ms")
        body.append([("database ", "dim"),
                     (f"{state}" + (f" ({ms} ms)" if ms is not None else ""),
                      {"fast": "ok", "busy": "warn", "stalled": "bad"}.get(state, ""))])
        if perf.get("busy_with") and perf.get("busy_with") not in ("idle", "unknown", ""):
            body.append([("busy with ", "dim"), (str(perf["busy_with"]), "warn")])
    libs = p.get("libraries", []) or []
    tw = max(10, w - 4 - 9 - 4)
    for lb in libs[:10]:
        cnt = lb.get("count")
        cnt = "?" if cnt is None else f"{int(cnt):,}" if str(cnt).isdigit() else str(cnt)
        r = rep.get(lb.get("title", ""), {})
        if r.get("missing"):
            mark, ms = f" ⚠{len(r['missing'])}", "warn"
        elif r.get("unknown") or not rep:
            mark, ms = "  ·", "dim"
        else:
            mark, ms = "  ✓", "ok"
        body.append([(f"{str(lb.get('title', ''))[:tw]:<{tw}}", ""), (f"{cnt:>9}", "accent"), (mark, ms)])
    if not libs and p.get("reachable"):
        body.append([("no libraries", "dim")])
    note = "online" if p.get("reachable") else ("starting" if p.get("running") else "offline")
    return box("PLEX", body, w, note=note,
               note_style="ok" if p.get("reachable") else "warn" if p.get("running") else "bad")


def _playing_panel(st: dict, w: int) -> list[Row]:
    pf = st.get("_prefetch") or {}
    fresh = time.time() - float(pf.get("t") or 0) < 120
    streams = (pf.get("streams") or []) if fresh else []
    body: list[Row] = []
    for s in streams[:4]:
        ahead = max(0, int(s.get("cached_to") or 0) - int(s.get("pos") or 0))
        need, speed = s.get("need_bps") or 0, s.get("speed_bps")
        secs = ahead / need if need else None
        slow = bool(s.get("slow"))
        body.append([("▶ ", "accent"), (str(s.get("title", "?")), "")])
        row: Row = [("  buffered ", "dim"), (_mb(ahead), "ok" if (secs or 0) >= 60 else "warn")]
        if secs is not None:
            row.append((f" ≈ {int(secs // 60)}m{int(secs % 60):02d}s", "dim"))
        body.append(row)
        if speed is not None:
            body.append([("  source ", "dim"), (_rate(speed), "bad" if slow else "ok"),
                         (f"  needs {_rate(need)}", "dim")])
    if not streams:
        body.append([("nothing playing", "dim")])
    return box("NOW PLAYING", body, w, note=f"{len(streams)} stream" + ("s" if len(streams) != 1 else ""))


def _system_panel(st: dict, w: int) -> list[Row]:
    sysi = st.get("system", {})
    mem = sysi.get("memory", {}) or {}
    hist = st.get("_history", {})
    pres = sysi.get("pressure") or {}
    disk = st.get("disk") or {}
    sw = max(0, min(16, w - 4 - 22))
    cpu, ram = sysi.get("cpu_pct", 0) or 0, mem.get("used_pct", 0) or 0
    body: list[Row] = [
        [("CPU  ", "dim"), (_bar(cpu, 10), _pct_style(cpu)), (f" {cpu:>3}% ", ""),
         (_spark(hist.get("cpu", []), sw), "dim")],
        [("RAM  ", "dim"), (_bar(ram, 10), _pct_style(ram, 85, 95)), (f" {ram:>3}% ", ""),
         (_spark(hist.get("ram", []), sw), "dim")],
    ]
    if pres:
        mp = (pres.get("memory") or {}).get("some")
        io = (pres.get("io") or {}).get("some")
        row: Row = []
        if mp is not None:
            row += [("mem stall ", "dim"), (f"{mp:.0f}%", "bad" if mp >= 20 else "warn" if mp >= 5 else "ok")]
        if io is not None:
            row += [("   disk busy ", "dim"), (f"{io:.0f}%", "bad" if io >= 60 else "warn" if io >= 25 else "ok")]
        if row:
            body.append(row)
        if pres.get("swap_total_mb"):
            body.append([("swap ", "dim"), (f"{pres.get('swap_used_mb', 0):,}/{pres['swap_total_mb']:,} MB", ""),
                         ("   free RAM ", "dim"), (f"{pres.get('mem_avail_mb', 0):,} MB", "")])
    if disk:
        body.append([("disk ", "dim"), (_bar(disk.get("used_pct", 0), 10), _pct_style(disk.get("used_pct"))),
                     (f" free {disk.get('free_gb', '-')} GB", "")])
    fs = sysi.get("storage")
    if fs is not None:
        n = int(fs.get("count") or 0)
        body.append([("storage ", "dim"),
                     (f"{n:,} filesystem errors on {fs.get('dev')}" if n else "no disk errors",
                      "bad" if n else "ok")])
        if n and fs.get("mount"):
            body.append([("  holds ", "dim"), (str(fs["mount"]), "warn")])
    body.append([("up ", "dim"), (f"{sysi.get('uptime_hours', 0):.0f} h", "")])
    return box("SYSTEM", body, w, note=str(sysi.get("hostname", "")))


_BAD = ("FAILED", "unavailable", "disconnected", "stuck", "damaged", "Storage:", "too slow",
        "could not", "not answering", "hung")
_WARN = ("slow", "paused", "Paused", "thrashing", "busy", "retry", "Tried")
_GOOD = ("online", "finished", "restored", "again", "Mount reset:", "continued", "healthy")


def event_style(e: str) -> str:
    if any(k in e for k in _BAD):
        return "bad"
    if any(k in e for k in _WARN):
        return "warn"
    if any(k in e for k in _GOOD):
        return "ok"
    return ""


def _events_panel(events: list[str], w: int, n: int) -> list[Row]:
    body: list[Row] = []
    inner = w - 4
    for e in events[-n:]:
        ts, msg = (e[11:19], e[19:].strip()) if len(e) > 19 and e[4] == "-" else ("", e)
        sty = event_style(msg)
        lines = textwrap.wrap(msg, max(10, inner - 10)) or [""]
        if len(lines) > 2:                         # at most 2 lines per event
            lines = [lines[0], textwrap.shorten(" ".join(lines[1:]), max(10, inner - 10), placeholder=" …")]
        for i, ln in enumerate(lines):
            body.append([(f"{ts:<8}  " if i == 0 else " " * 10, "dim"), (ln, sty)])
    return box("EVENTS", body[-(n * 2):], w)


# ── whole screen ──────────────────────────────────────────────────────────
def header(st: dict | None, W: int, heal: bool, busy: bool, mode: str | None = None) -> Row:
    now = time.strftime("%H:%M:%S")
    host = (st or {}).get("system", {}).get("hostname", "")
    mode = (mode or ("AUTO-HEAL" if heal else "monitor")) + (" · working…" if busy else "")
    left = f" ▶ LANflix {__version__}" + (f" · {host}" if host and W >= 60 else "")
    right = f"{mode}  {now} "
    return [(left, "bar"), (" " * max(1, W - len(left) - len(right)), "bar"), (right, "bar")]


TABS = (("overview", "Overview", "Home"), ("services", "Services", "Svc"), ("sources", "Sources", "Src"),
        ("browse", "Browse", "Files"), ("plex", "Plex", "Plex"), ("links", "Links", "Links"),
        ("logs", "Logs", "Logs"))
SIDEWAYS = ("overview", "services", "sources", "plex", "links")   # ←/→ switch screens here


def tab_bar(active: str, W: int) -> Row:
    long_ = sum(len(t[1]) + 4 for t in TABS) + 2 <= W
    mid = sum(len(t[2]) + 4 for t in TABS) + 2 <= W
    row: Row = [(" ", "")]
    for i, (key, lng, short) in enumerate(TABS, start=1):
        label = f" {i} {lng if long_ else short} " if (long_ or mid) else f" {i}{short[:2]} "
        row.append((label, "accent_b" if key == active else "dim"))
        row.append((" " if long_ else "", ""))
    return row


def render(st: dict | None, width: int, events: list[str], flash: str = "",
           heal: bool = True, busy: bool = False, chrome: bool = True) -> list[Row]:
    W = max(40, width)
    rows: list[Row] = [header(st, W, heal, busy)]
    if not st:
        rows.append([])
        rows.append([("  collecting status…", "dim")])
        return rows
    h = st["health"]
    state = h.get("state", "unknown")
    sty = STATE_STYLE.get(state, "dim")
    rows.append([])
    title = f" ● {h.get('title', state.upper())} "
    rows.append([("  ", ""), (title, sty + "_b"),
                 ("  " + textwrap.shorten(h.get("why", ""), max(10, W - len(title) - 5), placeholder=" …"), "")]
                if W >= 90 else
                [("  ", ""), (f" ● {h.get('title', state.upper())} ", sty + "_b")])
    if W < 90 and h.get("why"):
        for ln in textwrap.wrap(h.get("why", ""), W - 4):
            rows.append([("  " + ln, "dim")])
    rows.append(_pipeline(st, W))
    rows.append([])
    if W >= TWO_COL:
        lw = (W - 1) // 2
        rw = W - 1 - lw
        left_col = _mount_panel(st, lw) + _plex_panel(st, lw)
        right_col = _playing_panel(st, rw) + _system_panel(st, rw)
        rows += side_by_side(left_col, right_col, lw, rw)
        rows += _events_panel(events, W, 8)
    else:
        for panel in (_mount_panel, _playing_panel, _plex_panel, _system_panel):
            rows += panel(st, W)
        rows += _events_panel(events, W, 6)
    if flash:
        rows.append([("  " + flash, "accent")])
    if chrome:
        rows.append([("  " + (KEYS if W >= len(KEYS) + 2 else KEYS_SHORT), "dim")])
    else:
        rows = rows[1:]                              # the live dashboard draws its own header
    return [_cut(r, W) for r in rows]


def enrich(st: dict) -> dict:
    """Add the slow-to-collect extras render() shows (folder checks with a time
    limit, prefetch state). Runs on the worker thread, never while drawing."""
    from .prefetch import read_state
    from .util import library_folder_report
    try:
        st["_prefetch"] = read_state()
    except Exception:
        st["_prefetch"] = {}
    libs = st.get("plex", {}).get("libraries") or []
    if libs and st.get("mount", {}).get("healthy") and st.get("health", {}).get("state") != "jammed":
        st["_folders"] = library_folder_report(libs, timeout=3.0)
    _sys_extras(st, _storage_now())
    return st


def _storage_now():
    import os
    if os.name == "nt":
        return None
    from .posix import fs_errors
    return fs_errors()


def render_text(st: dict | None, width: int = 100) -> str:
    """Plain-text snapshot (for `dashboard --once`, pipes and tests)."""
    if st:
        enrich(st)
    return "\n".join("".join(t for t, _ in row)
                     for row in render(st, width, recent_events(10), heal=False))


def _sys_extras(st: dict, storage) -> None:
    """Memory/disk pressure + storage errors for the SYSTEM panel. Read-only:
    the monitor-only dashboard doesn't run the watcher's perf loop, which is
    where these normally come from."""
    sysi = st.setdefault("system", {})
    if not sysi.get("pressure"):
        try:
            from .plexhealth import pressure
            sysi["pressure"] = pressure()
        except Exception:
            pass
    if sysi.get("storage") is None and storage is not None:
        sysi["storage"] = storage


def norm_key(k, keymap: dict) -> str | None:
    """curses get_wch() result -> "UP" / "ENTER" / "a" … (None = ignore)."""
    if isinstance(k, str):
        if k in ("\n", "\r"):
            return "ENTER"
        if k == "\t":
            return "TAB"
        if k == "\x1b":
            return "ESC"
        if k in ("\x7f", "\x08"):
            return "BACK"
        return k if k.isprintable() else None
    return keymap.get(k)


class Dashboard:
    FOLDER_EVERY_S = 60.0          # library folder checks: once a minute is plenty
    STORAGE_EVERY_S = 600.0        # kernel-log scan for disk errors
    WATCHER_EVERY_S = 15.0         # is a watcher running? (auto-heal hand-over)
    LOGS = (("rclone", "rclone"), ("plex", "Plex"), ("events", "events"), ("watcher", "watcher"))

    def __init__(self, heal: bool | None, interval: float):
        """heal: True/False = forced; None = automatic - the dashboard heals
        only while no watcher (`lanflix watch`) runs, so the two never fight."""
        from .tui_views import BrowseView, LinksView, PlexView, ServicesView, SourcesView
        self.auto_heal = heal is None
        self.watcher = False
        if self.auto_heal:
            try:
                from .services import watcher_running
                self.watcher = watcher_running()
            except Exception:
                self.watcher = False
            heal = not self.watcher
        self.engine = Engine(heal=bool(heal))
        if self.auto_heal and self.engine.heal:
            self.engine.event("Dashboard: no watcher running - the dashboard heals the mount and Plex "
                              "while it is open")
        self.interval = interval
        self.snapshot: dict | None = None
        self.flash = ""
        self.flash_until = 0.0
        self.tab = "overview"
        self.log_tab = 2
        self.modal = None                # a Form / Confirm / Menu / Info on top of the screen
        self.scroll = 0
        self.views = {v.name: v for v in (ServicesView(), SourcesView(), BrowseView(), PlexView(), LinksView())}
        self._folders: dict = {}
        self._folders_at = 0.0
        self._storage = None
        self._storage_at = -1e18
        self._watcher_at = time.monotonic()
        self._layout: dict = {}
        self._errors: list[float] = []
        self._stop = threading.Event()

    # ── background status + auto-heal hand-over ──
    def poll(self):
        from .prefetch import read_state
        from .util import library_folder_report
        while not self._stop.is_set():
            try:
                self.check_watcher()
                st = self.engine.status()
                st["_history"] = {k: list(v) for k, v in self.engine.history.items()}
                self.engine.tick(st)
                try:
                    st["_prefetch"] = read_state()
                except Exception:
                    st["_prefetch"] = {}
                libs = st.get("plex", {}).get("libraries") or []
                ok = st.get("mount", {}).get("healthy") and st["health"].get("state") != "jammed"
                if libs and ok and time.monotonic() - self._folders_at >= self.FOLDER_EVERY_S:
                    self._folders = library_folder_report(libs, timeout=3.0)
                    self._folders_at = time.monotonic()
                st["_folders"] = self._folders if ok else {}
                if time.monotonic() - self._storage_at >= self.STORAGE_EVERY_S:
                    self._storage_at = time.monotonic()
                    self._storage = _storage_now()
                _sys_extras(st, self._storage)
                self.snapshot = st
            except Exception as e:      # never let a probe error kill the UI
                self.say(f"status error: {e}")
            self._stop.wait(self.interval)

    def check_watcher(self, force: bool = False):
        """Auto mode: heal while no watcher runs; hand back when one appears."""
        if not force and time.monotonic() - self._watcher_at < self.WATCHER_EVERY_S:
            return
        self._watcher_at = time.monotonic()
        from .services import watcher_running
        self.watcher = watcher_running()
        if not self.auto_heal:
            return
        want = not self.watcher
        if want != self.engine.heal:
            self.engine.heal = want
            self.engine.event("Dashboard: no watcher running - the dashboard heals the mount and Plex "
                              "while it is open" if want else
                              "Dashboard: a watcher is running - it heals; the dashboard only watches")

    def mode_text(self) -> str:
        if self.engine.heal:
            return "AUTO-HEAL" + ("" if self.auto_heal else " (forced)")
        if self.watcher:
            return "watcher heals"
        return "heal OFF"

    def toggle_heal(self):
        self.auto_heal = False
        self.engine.heal = not self.engine.heal
        if self.engine.heal and self.watcher:
            self.say("auto-heal ON here too - the watcher heals as well; both may act")
        else:
            self.say("auto-heal " + ("ON" if self.engine.heal else
                                     "OFF (" + ("the watcher still heals)" if self.watcher else "nothing heals now)")))

    # ── the `ui` interface the views use ──
    def say(self, msg: str):
        self.flash, self.flash_until = msg, time.monotonic() + 8

    def act(self, name: str, fn, then=None) -> bool:
        def done(r):
            if then:
                then(r)
            else:
                self.say(f"{name}: {r.get('msg', '')}")
        if self.engine.run_action(name, fn, done):
            self.say(f"{name}…")
            return True
        self.say("another action is still running - try again in a moment")
        return False

    def ask(self, form):
        self.modal = form

    def confirm(self, msg: str, yes, title: str = "CONFIRM"):
        from .tui_views import Confirm
        self.modal = Confirm(msg, yes, title)

    def goto(self, tab: str, **kw):
        self.tab, self.scroll = tab, 0
        v = self.views.get(tab)
        if tab == "browse" and kw:
            v.open(self, **kw)
        elif v:
            v.on_show(self)

    def show_log(self, name: str):
        self.log_tab = [k for k, _ in self.LOGS].index(name) if name in [k for k, _ in self.LOGS] else 2
        self.goto("logs")

    def after_remount(self, r: dict):
        self.say(f"remount: {r.get('msg', '')}")
        if r.get("ok"):
            self.views["sources"].pending = False
            self.views["sources"].tree.refresh()

    def streams(self) -> int:
        pf = (self.snapshot or {}).get("_prefetch") or {}
        if time.time() - float(pf.get("t") or 0) > 120:
            return 0
        return len(pf.get("streams") or [])

    def careful(self, what: str, yes, title: str):
        """Ask first when it interrupts someone watching; otherwise just do it."""
        n = self.streams()
        if n:
            self.confirm(f"{n} film{'s are' if n != 1 else ' is'} playing - {what} interrupts "
                         "playback for a few seconds. Go ahead?", yes, title=title)
        else:
            yes()

    # ── actions menu + help ──
    def actions_menu(self):
        from . import services
        from .plexm import PlexManager
        from .rclone import RcloneManager
        from .tui_views import Menu

        def svc(key, action, label):
            return lambda: self.act(label, lambda: services.run(key, action),
                                    lambda r: (self.say(f"{label}: {r.get('msg', '')}"),
                                               self.views["services"].loader.refresh(self.snapshot)))

        items = [
            ("Restart Plex", "stop + start Plex Media Server",
             lambda: self.careful("restarting Plex", svc("plex", "restart", "restart Plex"), "RESTART PLEX")),
            ("Remount the library", "restart rclone (fixes most 'film won't start')",
             lambda: self.careful("remounting", svc("rclone", "restart", "remount"), "REMOUNT")),
            ("Restart the watcher", "the background healer (lanflix watch)", svc("watcher", "restart", "restart watcher")),
            ("Scheduled restart…", self._schedule_hint(), self.schedule_form),
            ("Scan all Plex libraries", "look for new films now",
             lambda: self.act("scan all", PlexManager.scan_all)),
            ("Test all sources", "check every server answers",
             lambda: (self.goto("sources"), self.views["sources"].key(self, "T"))),
            ("Auto-heal: " + ("turn OFF" if self.engine.heal else "turn ON"), self.mode_text(), self.toggle_heal),
            ("Start the mount", "if it was stopped", lambda: self.act("mount", RcloneManager.start)),
            ("Services", "what runs, restart any part", lambda: self.goto("services")),
            ("Logs", "rclone · Plex · events · watcher", lambda: self.goto("logs")),
            ("Quit", "leave the dashboard (healing goes on in the watcher)", lambda: setattr(self, "_quit", True)),
        ]
        self.modal = Menu("ACTIONS", items, note="↑↓ + Enter, a number, or tap · Esc closes")

    @staticmethod
    def _schedule_hint() -> str:
        from . import schedule as sc
        from .config import load as load_settings
        c = load_settings(refresh=True)
        return "off - set daily / weekly" if sc.parse(c.get("restart_schedule", "off")) in (None, {"kind": "off"}) \
            else sc.normalize(c["restart_schedule"]) + " · " + sc.WHAT.get(c.get("restart_what", "all"), "")

    def schedule_form(self):
        """Edit the scheduled restart (daily / weekly, times, what, waiting)."""
        from . import schedule as sc
        from .config import load as load_settings
        from .config import save as save_settings
        from .tui_views import Form
        cfg = load_settings(refresh=True)
        p = sc.parse(cfg.get("restart_schedule", "off")) or {"kind": "off"}
        times = ",".join(f"{h:02d}:{m:02d}" for h, m in p.get("times", [(6, 0)]))
        days = ",".join(sc.DAYS[d] for d in p.get("days", [6])) if p["kind"] == "weekly" else "sun"
        waits = {"0": "don't wait", "30": "30 min", "60": "1 hour", "120": "2 hours", "240": "4 hours"}
        wl = list(waits.values())

        def submit(v):
            if v["when"] == "off":
                spec = "off"
            else:
                spec = sc.normalize(f"{v['when']} {v['days']} {v['time']}" if v["when"] == "weekly"
                                    else f"daily {v['time']}")
                if spec is None:
                    return ("time like 06:00 (several: 06:00,18:00)" if v["when"] == "daily" else
                            "days like sun,wed and a time like 04:30")
            upd = {"restart_schedule": spec, "restart_what": v["what"].split()[0],
                   "restart_wait": next(k for k, t in waits.items() if t == v["wait"])}
            cfg2 = save_settings(upd)
            if any(cfg2.get(k) != x for k, x in upd.items()):
                return "could not save (settings file unreadable?)"
            self.say("scheduled restart: " + sc.describe(spec, upd["restart_what"], upd["restart_wait"]))
            self.views["services"].loader.refresh(self.snapshot)
            return None

        weekly = lambda v: v["when"] == "weekly"   # noqa: E731
        on = lambda v: v["when"] != "off"          # noqa: E731
        whats = ["all (mount + Plex)", "plex", "mount"]
        self.modal = Form("SCHEDULED RESTART", [
            {"key": "when", "label": "Repeat", "kind": "choice", "choices": ["daily", "weekly", "off"],
             "value": "daily" if p["kind"] == "off" else p["kind"], "hint": "←→ to choose"},
            {"key": "days", "label": "Days", "value": days, "when": weekly,
             "hint": "mon,tue,wed,thu,fri,sat,sun - comma separated"},
            {"key": "time", "label": "Time", "value": times, "when": on,
             "hint": "24 h clock, phone's time zone; several: 06:00,18:00"},
            {"key": "what", "label": "Restart", "kind": "choice", "choices": whats, "when": on,
             "value": next((w for w in whats if w.split()[0] == cfg.get("restart_what", "all")), whats[0]),
             "hint": "the mount restart also frees reads stuck on it"},
            {"key": "wait", "label": "If watching", "kind": "choice", "choices": wl, "when": on,
             "value": waits.get(str(cfg.get("restart_wait", "120")), "2 hours"),
             "hint": "wait this long for viewers to stop, then skip that day"},
        ], submit, note="Runs inside the watcher (lanflix watch). Parts stopped on purpose are left alone.")

    def help(self):
        from .tui_views import Info
        v = self.views.get(self.tab)
        here = {"overview": KEYS, "logs": "←→ / [ ] log source · l / Esc back"}.get(self.tab, v.help if v else "")
        lines = [("THIS SCREEN", "head"), (here, ""), ("", ""), ("EVERYWHERE", "head"),
                 ("1-7 or Tab / Shift+Tab: switch screens   ←/→ also switch on lists without folders", ""),
                 (": or Enter on Overview: actions menu (restart Plex, remount, restart the watcher …)", ""),
                 ("tap / click a tab or a row; tap a selected row again = Enter; wheel scrolls", ""),
                 ("Esc: back to Overview · ?: this help · q: quit", ""),
                 ("", ""), ("AUTO-HEAL", "head"),
                 (f"now: {self.mode_text()}. The watcher (lanflix watch) heals around the clock; this dashboard "
                  "heals too while no watcher runs. Failed heals are retried every 30 min, a hung watcher is "
                  "restarted by its keep-alive.", "dim")]
        self.modal = Info("HELP", lines)

    # ── keys ──
    def overview_key(self, key: str):
        from .plexm import PlexManager
        from .rclone import RcloneManager
        acts = {"m": ("mount", lambda: RcloneManager.start()),
                "u": ("unmount", lambda: (RcloneManager.stop(), {"ok": True, "msg": "stopped"})[1]),
                "r": ("remount", lambda: RcloneManager.restart()),
                "p": ("plex start", PlexManager.start),
                "P": ("plex restart", PlexManager.restart),
                "s": ("scan all", PlexManager.scan_all),
                "t": ("trash guard", PlexManager.protect_trash)}
        if key == "a":
            self.toggle_heal()
        elif key == "l":
            self.goto("logs")
        elif key in (" ", "ENTER"):
            self.actions_menu()
        elif key in acts:
            self.act(*acts[key])

    def key(self, k: str) -> bool:
        """Handle one key. False = quit."""
        if self.modal is not None:
            m = self.modal
            if m.key(k) in ("done", "cancel") and self.modal is m:
                self.modal = None              # unless the choice opened another (a confirm)
            return not getattr(self, "_quit", False)
        names = [t[0] for t in TABS]
        if k == "q":
            return False
        if len(k) == 1 and k in "1234567":
            self.goto(names[int(k) - 1])
        elif k in ("TAB", "BTAB") or (k in ("LEFT", "RIGHT") and self.tab in SIDEWAYS):
            i = names.index(self.tab) + (1 if k in ("TAB", "RIGHT") else -1)
            self.goto(names[i % len(names)])
        elif k == ":":
            self.actions_menu()
        elif k == "?":
            self.help()
        elif k == "ESC":
            self.goto("overview")
        elif self.tab == "overview":
            if k in ("DOWN", "j"):
                self.scroll += 1
            elif k in ("UP", "k"):
                self.scroll = max(0, self.scroll - 1)
            else:
                self.overview_key(k)
        elif self.tab == "logs":
            if k in ("RIGHT", "LEFT", "]", "["):
                self.log_tab = (self.log_tab + (1 if k in ("RIGHT", "]") else -1)) % len(self.LOGS)
            elif k == "l":
                self.goto("overview")
        else:
            self.views[self.tab].key(self, k)
        return not getattr(self, "_quit", False)

    def click(self, x: int, y: int, what: str = "click"):
        """A tap/click/wheel at screen cell (x, y), using the last drawn layout."""
        L = self._layout
        if what in ("up", "down"):
            k = "UP" if what == "up" else "DOWN"
            for _ in range(3):
                if self.modal is not None:
                    self.modal.key(k)
                elif self.tab in self.views:
                    self.views[self.tab].key(self, k)
                elif self.tab == "overview":
                    self.key(k)
            return
        if self.modal is not None:
            m = self.modal
            hit = getattr(m, "click", None)
            if hit and y >= L.get("modal_y0", 10 ** 6):
                if hit(y - L["modal_y0"]) in ("done", "cancel") and self.modal is m:
                    self.modal = None
            return
        for x0, x1, tab in L.get("tabs", []):
            if y == 1 and x0 <= x < x1:
                self.goto(tab)
                return
        vrow = L.get("body", {}).get(y)
        v = self.views.get(self.tab)
        if vrow is None or v is None:
            return
        idx = getattr(v, "rowmap", {}).get(vrow)
        if idx is None:
            return
        if v.cur == idx:
            v.key(self, "ENTER")
        else:
            v.cur = idx

    # ── drawing ──
    def screen(self, w: int, h: int) -> list[Row]:
        """Everything on screen, h rows max (header + tabs + body + footer)."""
        W = max(40, w)
        flash = self.flash if time.monotonic() < self.flash_until else ""
        tabs = tab_bar(self.tab, W)
        top = [header(self.snapshot, W, self.engine.heal, self.engine.busy, self.mode_text()), tabs]
        focus = None
        if self.tab == "overview":
            body = render(self.snapshot, W, recent_events(12), "", self.engine.heal, self.engine.busy,
                          chrome=False)
            help_ = OVERVIEW_KEYS
        elif self.tab == "logs":
            body = self.log_rows(W, h)[1:]
            help_ = "←→ log source · l / Esc back"
        else:
            v = self.views[self.tab]
            v.rowmap = {}
            body, focus = v.rows(self, W, h)
            help_ = v.help
        foot: list[Row] = []
        if flash:
            foot += [[("  " + ln, "accent")] for ln in textwrap.wrap(flash, W - 2)[:2]]
        foot += [[("  " + ln, "dim")] for ln in textwrap.wrap(help_ + " · " + NAV, W - 2)]
        modal = self.modal.rows(W) if self.modal is not None else []
        room = max(1, h - len(top) - len(foot) - len(modal))
        if focus is not None:                        # keep the selected line in view
            if focus < self.scroll:
                self.scroll = focus
            elif focus >= self.scroll + room:
                self.scroll = focus - room + 1
        self.scroll = max(0, min(self.scroll, max(0, len(body) - room)))
        shown = body[self.scroll:self.scroll + room]
        shown += [[]] * (room - len(shown)) if modal else []
        # where things are, for taps/clicks
        spans, x = [], 0
        names = iter(t[0] for t in TABS)
        for text, sty in tabs:
            if sty in ("accent_b", "dim") and text.strip():
                spans.append((x, x + len(text), next(names)))
            x += len(text)
        self._layout = {"tabs": spans, "modal_y0": len(top) + len(shown),
                        "body": {len(top) + i: self.scroll + i for i in range(min(room, len(body) - self.scroll))}}
        return [_cut(r, W) for r in top + shown + modal + foot][:h]

    def ui_error(self, e: Exception):
        """A drawing/key bug must not close the dashboard: log it, say it,
        carry on. Endless errors (50 in a minute) do end it."""
        import traceback
        now = time.monotonic()
        self._errors = [t for t in self._errors if now - t < 60] + [now]
        try:
            from .config import DATA_DIR
            with open(DATA_DIR / "dashboard-errors.log", "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S  ") + "".join(
                    traceback.format_exception(type(e), e, e.__traceback__)) + "\n")
        except OSError:
            pass
        self.say(f"display error (logged, carrying on): {type(e).__name__}: {e}")
        if len(self._errors) >= 50:
            raise e

    def run(self, stdscr):
        import curses
        curses.curs_set(0)
        stdscr.timeout(400)
        stdscr.keypad(True)
        curses.start_color()
        curses.use_default_colors()
        try:
            curses.mousemask(curses.ALL_MOUSE_EVENTS)
            curses.mouseinterval(0)
        except curses.error:
            pass
        pal = {"ok": curses.COLOR_GREEN, "warn": curses.COLOR_YELLOW, "bad": curses.COLOR_RED,
               "accent": curses.COLOR_CYAN, "title": curses.COLOR_MAGENTA, "head": curses.COLOR_CYAN,
               "frame": curses.COLOR_BLUE}
        attr = {"": curses.A_NORMAL, "dim": curses.A_DIM, "sel": curses.A_REVERSE}
        for i, (k, c) in enumerate(pal.items(), start=1):
            curses.init_pair(i, c, -1)
            attr[k] = curses.color_pair(i) | (curses.A_BOLD if k in ("title", "head") else 0)
            attr[k + "_b"] = curses.color_pair(i) | curses.A_BOLD | curses.A_REVERSE
        n = len(pal) + 1
        curses.init_pair(n, curses.COLOR_BLACK, curses.COLOR_CYAN)
        attr["bar"] = curses.color_pair(n) | curses.A_BOLD
        attr["dim_b"] = curses.A_REVERSE
        keymap = {curses.KEY_UP: "UP", curses.KEY_DOWN: "DOWN", curses.KEY_LEFT: "LEFT",
                  curses.KEY_RIGHT: "RIGHT", curses.KEY_ENTER: "ENTER", curses.KEY_BACKSPACE: "BACK",
                  curses.KEY_BTAB: "BTAB", curses.KEY_PPAGE: "PGUP", curses.KEY_NPAGE: "PGDN",
                  curses.KEY_HOME: "HOME", curses.KEY_END: "END", curses.KEY_DC: "BACK"}
        b1 = curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED
        wheel_up = getattr(curses, "BUTTON4_PRESSED", 0x80000)
        wheel_down = getattr(curses, "BUTTON5_PRESSED", 0x200000)
        threading.Thread(target=self.poll, daemon=True).start()
        while True:
            try:
                h, w = stdscr.getmaxyx()
                stdscr.erase()
                for y, row in enumerate(self.screen(w - 1, h)):
                    x = 0
                    for text, sty in row:
                        if x >= w - 1:
                            break
                        try:
                            stdscr.addstr(y, x, text[: w - 1 - x], attr.get(sty, 0))
                        except curses.error:
                            pass
                        x += len(text)
                stdscr.refresh()
            except Exception as e:
                self.ui_error(e)
            try:
                raw = stdscr.get_wch()
            except curses.error:
                continue                              # timeout: redraw
            except KeyboardInterrupt:
                break
            try:
                if raw == curses.KEY_MOUSE:
                    try:
                        _, mx, my, _, bs = curses.getmouse()
                    except curses.error:
                        continue
                    if bs & wheel_up:
                        self.click(mx, my, "up")
                    elif bs & wheel_down:
                        self.click(mx, my, "down")
                    elif bs & b1:
                        self.click(mx, my)
                    if getattr(self, "_quit", False):
                        break
                    continue
                k = norm_key(raw, keymap)
                if k and not self.key(k):
                    break
            except Exception as e:
                self.ui_error(e)
        self._stop.set()

    def log_rows(self, width: int, height: int):
        from .plexm import PLEX_LOG
        from .rclone import RCLONE_LOG
        from .services import WATCH_LOG
        from .util import tail_lines
        key = self.LOGS[self.log_tab][0]
        src = {"rclone": RCLONE_LOG, "plex": PLEX_LOG, "watcher": WATCH_LOG}.get(key)
        lines = (recent_events(height) if src is None
                 else tail_lines(src, max_bytes=65_536, max_lines=height))
        head = [("  LOGS  ", "title")] + [(f" {n} ", "accent_b" if i == self.log_tab else "dim")
                                          for i, (_, n) in enumerate(self.LOGS)]
        rows = [[], head, []]
        for ln in lines[-(height - 8):]:
            low = ln.lower()
            sty = ("bad" if any(x in low for x in ("error", "critical", "fatal", "failed", "hung"))
                   else "warn" if any(x in low for x in ("warn", "notice")) else "")
            rows.append([("  " + ln[: width - 2], sty)])
        return rows


def run(heal: bool | None = None, interval: float = 2.5) -> int:
    """heal None = automatic (heal while no watcher runs)."""
    import curses
    import os
    os.environ.setdefault("ESCDELAY", "40")         # Esc reacts at once (default waits 1 s)
    crashes: list[float] = []
    while True:
        d = Dashboard(heal=heal, interval=interval)
        try:
            curses.wrapper(d.run)
            return 0
        except KeyboardInterrupt:
            return 0
        except Exception as e:                       # the whole UI fell over: start it again
            d._stop.set()
            now = time.monotonic()
            crashes = [t for t in crashes if now - t < 60] + [now]
            print(f"dashboard crashed ({type(e).__name__}: {e}) - "
                  + ("restarting it" if len(crashes) < 3 else "giving up after 3 crashes in a minute"))
            if len(crashes) >= 3:
                raise
            time.sleep(1)
