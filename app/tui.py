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
def render(st: dict | None, width: int, events: list[str], flash: str = "",
           heal: bool = True, busy: bool = False) -> list[Row]:
    W = max(40, width)
    rows: list[Row] = []
    now = time.strftime("%H:%M:%S")
    host = (st or {}).get("system", {}).get("hostname", "")
    mode = ("AUTO-HEAL" if heal else "monitor") + (" · working…" if busy else "")
    left = f" ▶ LANflix {__version__}" + (f" · {host}" if host and W >= 60 else "")
    right = f"{mode}  {now} "
    rows.append([(left, "bar"), (" " * max(1, W - len(left) - len(right)), "bar"), (right, "bar")])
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
    rows.append([("  " + (KEYS if W >= len(KEYS) + 2 else KEYS_SHORT), "dim")])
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


class Dashboard:
    FOLDER_EVERY_S = 60.0          # library folder checks: once a minute is plenty
    STORAGE_EVERY_S = 600.0        # kernel-log scan for disk errors

    def __init__(self, heal: bool, interval: float):
        self.engine = Engine(heal=heal)
        self.interval = interval
        self.snapshot: dict | None = None
        self.flash = ""
        self.flash_until = 0.0
        self.view = "main"
        self.log_tab = 0
        self._folders: dict = {}
        self._folders_at = 0.0
        self._storage = None
        self._storage_at = -1e18
        self._stop = threading.Event()

    def poll(self):
        from .prefetch import read_state
        from .util import library_folder_report
        while not self._stop.is_set():
            try:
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

    def say(self, msg: str):
        self.flash, self.flash_until = msg, time.monotonic() + 6

    def act(self, key: str):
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
            self.engine.heal = not self.engine.heal
            self.say("auto-heal " + ("ON" if self.engine.heal else "OFF (monitor only)"))
        elif key in acts:
            name, fn = acts[key]
            if self.engine.run_action(name, fn, lambda r: self.say(f"{name}: {r.get('msg', '')}")):
                self.say(f"{name}…")
            else:
                self.say("another action is still running")

    def run(self, stdscr):
        import curses
        curses.curs_set(0)
        stdscr.timeout(400)
        curses.start_color()
        curses.use_default_colors()
        pal = {"ok": curses.COLOR_GREEN, "warn": curses.COLOR_YELLOW, "bad": curses.COLOR_RED,
               "accent": curses.COLOR_CYAN, "title": curses.COLOR_MAGENTA, "head": curses.COLOR_CYAN,
               "frame": curses.COLOR_BLUE}
        attr = {"": curses.A_NORMAL, "dim": curses.A_DIM}
        for i, (k, c) in enumerate(pal.items(), start=1):
            curses.init_pair(i, c, -1)
            attr[k] = curses.color_pair(i) | (curses.A_BOLD if k in ("title", "head") else 0)
            attr[k + "_b"] = curses.color_pair(i) | curses.A_BOLD | curses.A_REVERSE
        n = len(pal) + 1
        curses.init_pair(n, curses.COLOR_BLACK, curses.COLOR_CYAN)
        attr["bar"] = curses.color_pair(n) | curses.A_BOLD
        attr["dim_b"] = curses.A_REVERSE
        threading.Thread(target=self.poll, daemon=True).start()
        scroll = 0
        while True:
            h, w = stdscr.getmaxyx()
            stdscr.erase()
            flash = self.flash if time.monotonic() < self.flash_until else ""
            if self.view == "main":
                rows = render(self.snapshot, w - 1, recent_events(12), flash,
                              self.engine.heal, self.engine.busy)
                scroll = max(0, min(scroll, len(rows) - (h - 1)))
                rows = rows[:1] + rows[1 + scroll:]          # header stays, the rest scrolls
            else:
                rows = self.log_rows(w - 1, h)
            for y, row in enumerate(rows[: h - 1]):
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
            k = stdscr.getch()
            if k in (ord("q"), 27):
                if self.view == "logs" and k == 27:
                    self.view = "main"
                    continue
                break
            if k == ord("l"):
                self.view = "logs" if self.view == "main" else "main"
            elif k == 9 and self.view == "logs":          # Tab cycles log sources
                self.log_tab = (self.log_tab + 1) % 3
            elif k in (curses.KEY_DOWN, ord("j")):          # small screens: scroll the panels
                scroll += 1
            elif k in (curses.KEY_UP, ord("k")):
                scroll = max(0, scroll - 1)
            elif 0 < k < 256:
                self.act(chr(k))
        self._stop.set()

    def log_rows(self, width: int, height: int):
        from .plexm import PLEX_LOG
        from .rclone import RCLONE_LOG
        from .util import tail_lines
        names = ("rclone", "plex", "events")
        src = [RCLONE_LOG, PLEX_LOG, None][self.log_tab]
        lines = (recent_events(height) if src is None
                 else tail_lines(src, max_bytes=65_536, max_lines=height))
        head = [("  LOGS  ", "title")] + [(f" {n} ", "accent_b" if i == self.log_tab else "dim")
                                          for i, n in enumerate(names)]
        rows = [head + [("    Tab: switch · l/Esc: back · q: quit", "dim")], []]
        for ln in lines[-(height - 3):]:
            low = ln.lower()
            sty = ("bad" if any(x in low for x in ("error", "critical", "fatal", "failed"))
                   else "warn" if any(x in low for x in ("warn", "notice")) else "")
            rows.append([("  " + ln[: width - 2], sty)])
        return rows


def run(heal: bool = False, interval: float = 2.5) -> int:
    import curses
    d = Dashboard(heal=heal, interval=interval)
    curses.wrapper(d.run)
    return 0
