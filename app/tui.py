"""`lanflix dashboard` — live terminal dashboard (curses, Linux).

Layout is produced by render(snapshot, ...) as plain (text, style) segments,
so it is testable without a terminal; curses only paints it. Data comes from
app.engine.Engine on a worker thread, so a slow mount never freezes the UI.
"""
from __future__ import annotations

import threading
import time

from . import __version__
from .engine import Engine, recent_events

STAGES = ("REMOTE", "RCLONE", "MOUNT", "PLEX", "STREAM")
SPARK = "▁▂▃▄▅▆▇█"
KEYS = ("[m]ount [u]nmount [r]emount  [p]lex start [P]lex restart  [s]can all  "
        "[t]rash guard  [a]uto-heal  [l]ogs  [q]uit")
STATE_STYLE = {"ok": "ok", "slow": "warn", "degraded": "warn", "reconnecting": "accent",
               "disconnected": "bad", "unknown": "dim"}


def _bar(pct: float, width: int = 12) -> str:
    n = max(0, min(width, round((pct or 0) / 100 * width)))
    return "█" * n + "░" * (width - n)


def _spark(vals, width: int = 16) -> str:
    v = list(vals)[-width:]
    if not v:
        return ""
    return "".join(SPARK[min(7, int(x / 100 * 7.99))] for x in v)


def _ago(s) -> str:
    if s is None:
        return "-"
    s = int(s)
    return f"{s}s" if s < 120 else (f"{s // 60}m" if s < 7200 else f"{s // 3600}h")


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


def render(st: dict | None, width: int, events: list[str], flash: str = "",
           heal: bool = True, busy: bool = False) -> list[list[tuple[str, str]]]:
    W = max(60, width)
    rows: list[list[tuple[str, str]]] = []
    now = time.strftime("%H:%M:%S")
    host = (st or {}).get("system", {}).get("hostname", "")
    mode = ("AUTO-HEAL ON" if heal else "monitor only") + ("  · working…" if busy else "")
    left = f" LANflix {__version__}  ·  {host}"
    rows.append([(left, "title"), (" " * max(1, W - len(left) - len(mode) - len(now) - 4), ""),
                 (mode, "accent" if heal else "dim"), ("  " + now + " ", "dim")])
    if not st:
        rows.append([("  collecting status…", "dim")])
        return rows
    h = st["health"]
    state = h.get("state", "unknown")
    sty = STATE_STYLE.get(state, "dim")
    rows.append([])
    rows.append([("  ● " + h.get("title", state.upper()), sty + "_b")])
    rows.append([("    " + h.get("why", ""), "")])
    rows.append([])
    seg: list[tuple[str, str]] = [("  ", "")]
    for i, (name, s) in enumerate(stages(st)):
        seg += [("● " + name, s)] + ([("  ──▶  ", "dim")] if i < 4 else [])
    rows.append(seg)
    rows.append([])
    lk = st["link"]
    lat = h.get("latency_ms")
    rows.append([("  Link    ", "dim"), (f"{lk['remote']}  →  {lk['target']}", "")])
    rows.append([("  Mount   ", "dim"),
                 (f"latency {lat:.0f} ms" if lat is not None else "latency -", ""),
                 (f"   folders {h.get('listing_count') if h.get('listing_count') is not None else '-'}", ""),
                 (f"   rclone up {_ago(h.get('rclone_uptime_s'))}", ""),
                 (f"   last ok {_ago(h.get('last_ok_ago_s'))} ago", "dim"),
                 (f"   remote errors {h.get('remote_errors', 0)}",
                  "warn" if h.get("remote_errors") else "dim")])
    sysi, mem = st["system"], st["system"].get("memory", {})
    cache = h.get("cache") or {}
    hist = st.get("_history", {})
    rows.append([("  CPU     ", "dim"), (_bar(sysi["cpu_pct"]), "accent"), (f" {sysi['cpu_pct']:>3}%  ", ""),
                 (_spark(hist.get("cpu", [])), "dim"),
                 ("    RAM ", "dim"), (_bar(mem.get("used_pct", 0)), "accent"),
                 (f" {mem.get('used_pct', 0):>3}%", "")])
    disk = st.get("disk") or {}
    rows.append([("  Disk    ", "dim"), (_bar(disk.get("used_pct", 0)), "accent"),
                 (f" {disk.get('used_pct', '-'):>3}%  free {disk.get('free_gb', '-')} GB", ""),
                 ("    Cache ", "dim"),
                 (f"{cache.get('used_gb', '-')}/{cache.get('limit_gb', '-')} GB"
                  + (f" ({cache['pct']}%)" if cache.get("pct") is not None else ""),
                  "warn" if (cache.get("pct") or 0) >= 90 else ""),
                 (f"    up {sysi.get('uptime_hours', 0):.0f}h", "dim")])
    rows.append([])
    half = (W - 4) // 2
    libs = st["plex"].get("libraries", [])
    plex_t = "PLEX LIBRARIES" if st["plex"]["reachable"] else "PLEX  (not reachable)"
    rows.append([("  " + plex_t.ljust(half), "head"), ("RECENT EVENTS", "head")])
    import os
    lines_l: list[tuple[str, str]] = []
    for lb in libs[:10]:
        miss = [p for p in lb.get("paths", []) if not os.path.isdir(p)]
        cnt = lb.get("count")
        cnt = "?" if cnt is None else f"{int(cnt):,}" if str(cnt).isdigit() else str(cnt)
        txt = f"{lb.get('title', '')[:22]:<22} {cnt:>8}"
        lines_l.append((txt + (f"  ⚠ {len(miss)} missing" if miss else "  ✓"), "warn" if miss else ""))
    ev = [e[11:] if len(e) > 11 and e[4] == "-" else e for e in events[-10:]]
    for i in range(max(len(lines_l), len(ev), 1)):
        l_txt, l_sty = lines_l[i] if i < len(lines_l) else ("", "")
        e = ev[i] if i < len(ev) else ""
        e_sty = "bad" if any(k in e for k in ("FAILED", "unavailable", "disconnected")) else "dim"
        rows.append([("  " + l_txt[:half].ljust(half), l_sty), (e[:W - half - 4], e_sty)])
    rows.append([])
    if flash:
        rows.append([("  " + flash, "accent")])
    rows.append([("  " + KEYS, "dim")])
    return rows


def render_text(st: dict | None, width: int = 100) -> str:
    """Plain-text snapshot (for `dashboard --once`, pipes and tests)."""
    return "\n".join("".join(t for t, _ in row)
                     for row in render(st, width, recent_events(10), heal=False))


class Dashboard:
    def __init__(self, heal: bool, interval: float):
        self.engine = Engine(heal=heal)
        self.interval = interval
        self.snapshot: dict | None = None
        self.flash = ""
        self.flash_until = 0.0
        self.view = "main"
        self.log_tab = 0
        self._stop = threading.Event()

    def poll(self):
        while not self._stop.is_set():
            try:
                st = self.engine.status()
                st["_history"] = {k: list(v) for k, v in self.engine.history.items()}
                self.engine.tick(st)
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
               "accent": curses.COLOR_CYAN, "title": curses.COLOR_MAGENTA, "head": curses.COLOR_BLUE}
        attr = {"": curses.A_NORMAL, "dim": curses.A_DIM}
        for i, (k, c) in enumerate(pal.items(), start=1):
            curses.init_pair(i, c, -1)
            attr[k] = curses.color_pair(i) | (curses.A_BOLD if k in ("title", "head") else 0)
            attr[k + "_b"] = curses.color_pair(i) | curses.A_BOLD | curses.A_REVERSE
        threading.Thread(target=self.poll, daemon=True).start()
        while True:
            h, w = stdscr.getmaxyx()
            stdscr.erase()
            flash = self.flash if time.monotonic() < self.flash_until else ""
            if self.view == "main":
                rows = render(self.snapshot, w - 1, recent_events(10), flash,
                              self.engine.heal, self.engine.busy)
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
