"""Management screens of `lanflix dashboard`: Sources · Browse · Plex · Links.

Pure state + rendering: every view turns keys (normalised strings such as
"UP", "ENTER", "a") into actions and returns rows of (text, style) segments,
so it is testable without a terminal. Anything slow (rclone, Plex, listing a
folder on the mount) runs on a background thread through a Loader or the
engine's single action slot - drawing never waits on the disk or network.

The `ui` object handed to every view (tui.Dashboard) provides:
    ui.say(msg)                          one-line message under the panels
    ui.act(name, fn, then=None) -> bool  run fn() in the action slot; then(result)
    ui.ask(Form) / ui.confirm(msg, yes)  open a form / a yes-no question
    ui.goto(tab, **kw)                   switch tab (e.g. browse a folder)
    ui.snapshot                          latest engine status (or None)
"""
from __future__ import annotations

import os
import threading
import time

from .tui import Row, _fit, _mb, box

LIB_TYPES = ("movie", "show", "artist", "photo")


# ── background loading ────────────────────────────────────────────────────
class Loader:
    """Runs fn on a thread; never starts a second run while one is pending
    (a listing stuck on a jammed mount must not pile up more stuck threads)."""

    def __init__(self, fn):
        self.fn = fn
        self.data = None
        self.err = ""
        self.at = 0.0
        self.started = 0.0
        self._t: threading.Thread | None = None

    @property
    def loading(self) -> bool:
        return bool(self._t and self._t.is_alive())

    def refresh(self, *args) -> bool:
        if self.loading:
            return False
        self.started = time.monotonic()

        def run():
            try:
                self.data, self.err = self.fn(*args), ""
            except Exception as e:          # a probe error must never kill the UI
                self.err = str(e) or type(e).__name__
            self.at = time.monotonic()

        self._t = threading.Thread(target=run, daemon=True)
        self._t.start()
        return True

    def wait(self, timeout: float = 5.0):          # tests
        if self._t:
            self._t.join(timeout)


# ── modal widgets ─────────────────────────────────────────────────────────
class Form:
    """Fields: {key, label, value, kind: text|secret|choice|check, choices,
    hint, when(values)->bool}. Enter moves on; Enter on the last field calls
    submit(values) -> error text or None (None closes the form)."""

    def __init__(self, title: str, fields: list[dict], submit, note: str = ""):
        self.title, self.submit, self.note = title, submit, note
        self.fields = [{"kind": "text", "value": "", **f} for f in fields]
        for f in self.fields:
            if f["kind"] == "choice" and f["value"] not in f["choices"]:
                f["value"] = f["choices"][0]
            if f["kind"] == "check":
                f["value"] = bool(f["value"])
        self.i = 0
        self.err = ""

    def values(self) -> dict:
        return {f["key"]: f["value"] for f in self.fields}

    def visible(self) -> list[dict]:
        v = self.values()
        return [f for f in self.fields if not f.get("when") or f["when"](v)]

    def key(self, k: str) -> str | None:
        vis = self.visible()
        self.i = min(self.i, len(vis) - 1)
        f = vis[self.i]
        if k == "ESC":
            return "cancel"
        if k in ("DOWN", "TAB"):
            self.i = min(self.i + 1, len(vis) - 1)
        elif k in ("UP", "BTAB"):
            self.i = max(self.i - 1, 0)
        elif k == "ENTER":
            if self.i < len(vis) - 1:
                self.i += 1
            else:
                err = self.submit(self.values())
                if not err:
                    return "done"
                self.err = err
        elif f["kind"] == "choice" and k in ("LEFT", "RIGHT", " "):
            ch = f["choices"]
            f["value"] = ch[(ch.index(f["value"]) + (-1 if k == "LEFT" else 1)) % len(ch)]
        elif f["kind"] == "check" and k in ("LEFT", "RIGHT", " "):
            f["value"] = not f["value"]
        elif f["kind"] in ("text", "secret"):
            if k == "BACK":
                f["value"] = f["value"][:-1]
            elif len(k) == 1 and k.isprintable():
                f["value"] += k
        self.i = min(self.i, len(self.visible()) - 1)
        return None

    def rows(self, width: int) -> list[Row]:
        w = min(width, 76)
        lw = max(len(f["label"]) for f in self.fields) + 1
        body: list[Row] = []
        if self.note:
            body.append([(self.note, "dim")])
        for n, f in enumerate(self.visible()):
            on = n == self.i
            v = f["value"]
            if f["kind"] == "secret":
                shown = "•" * len(v)
            elif f["kind"] == "choice":
                shown = "◂ " + v + " ▸" if on else v
            elif f["kind"] == "check":
                shown = "[x] yes" if v else "[ ] no"
            else:
                shown = v
            if on and f["kind"] in ("text", "secret"):
                room = w - 4 - lw - 2
                shown = (shown[-(room - 1):] if len(shown) >= room else shown) + "▏"
            body.append([(f"{f['label']:<{lw}} ", "accent" if on else "dim"),
                         (shown, "sel" if on else "")])
            if on and f.get("hint"):
                hw = w - 4 - lw - 1
                ind = lw + 1 if hw >= 24 else 2
                body += [[(" " * ind + ln, "dim")] for ln in _wrap(f["hint"], w - 4 - ind)]
        if self.err:
            for ln in _wrap(self.err, w - 4):
                body.append([(ln, "bad")])
        body += [[(ln, "dim")] for ln in _wrap("Enter = next / save · ↑↓ field · ←→ choose · Esc cancel", w - 4)]
        return box(self.title, body, w, style="title")


class Confirm:
    def __init__(self, msg: str, yes, title: str = "CONFIRM"):
        self.msg, self.yes, self.title = msg, yes, title

    def key(self, k: str) -> str | None:
        if k in ("y", "Y", "ENTER"):
            self.yes()
            return "done"
        if k in ("n", "N", "ESC", "q"):
            return "cancel"
        return None

    def rows(self, width: int) -> list[Row]:
        w = min(width, 76)
        body: list[Row] = [[(ln, "")] for ln in _wrap(self.msg, w - 4)]
        self._yes_row = len(body) + 1                       # +1: the box's top border
        body.append([(" YES (y / Enter) ", "ok_b"), ("   ", ""), (" NO (n / Esc) ", "bad_b")])
        return box(self.title, body, w, style="warn")

    def click(self, row: int) -> str | None:
        if row == getattr(self, "_yes_row", -1):
            return self.key("y")
        return None


class Menu:
    """A list of choices: ↑↓ + Enter, a number key, or a tap. items:
    [(label, hint, fn)]; fn runs after the menu closed (it may open a confirm)."""

    def __init__(self, title: str, items: list[tuple], note: str = ""):
        self.title, self.items, self.note = title, items, note
        self.cur = 0
        self._row0 = 1

    def key(self, k: str) -> str | None:
        n = len(self.items)
        if k in ("ESC", "q"):
            return "cancel"
        if k in ("UP", "k"):
            self.cur = (self.cur - 1) % n
        elif k in ("DOWN", "j", "TAB"):
            self.cur = (self.cur + 1) % n
        elif k == "HOME":
            self.cur = 0
        elif k == "END":
            self.cur = n - 1
        elif len(k) == 1 and k.isdigit() and 1 <= int(k) <= min(9, n):
            self.cur = int(k) - 1
            return self._run()
        elif k in ("ENTER", " "):
            return self._run()
        return None

    def _run(self) -> str:
        fn = self.items[self.cur][2]
        fn()
        return "done"

    def click(self, row: int) -> str | None:
        i = row - self._row0
        if 0 <= i < len(self.items):
            self.cur = i
            return self._run()
        return None

    def rows(self, width: int) -> list[Row]:
        w = min(width, 76)
        body: list[Row] = []
        lw = min(28, max(len(it[0]) for it in self.items) + 1)
        self._row0 = 1
        for i, (label, hint, _fn) in enumerate(self.items):
            on = i == self.cur
            num = f"{i + 1}" if i < 9 else " "
            room = w - 4 - lw - 5
            row: Row = [(f"{num} ", "accent"), ("▸ " if on else "  ", "accent"),
                        (f"{label[:lw]:<{lw}}", "sel" if on else "")]
            if room >= 12:
                row.append((" " + _short(hint, room), "dim"))
            body.append(row)
        if self.note:
            body += [[(ln, "dim")] for ln in _wrap(self.note, w - 4)]
        return box(self.title, body, w, style="title")


class Info:
    """Read-only text (help). Any key closes it."""

    def __init__(self, title: str, lines: list[tuple[str, str]]):
        self.title, self.lines = title, lines

    def key(self, k: str) -> str | None:
        return "done"

    def click(self, row: int) -> str | None:
        return "done"

    def rows(self, width: int) -> list[Row]:
        w = min(width, 90)
        body: list[Row] = []
        for text, sty in self.lines:
            body += [[(ln, sty)] for ln in (_wrap(text, w - 4) if text else [""])]
        body.append([("any key closes", "dim")])
        return box(self.title, body, w, style="title")


def _short(s: str, n: int) -> str:
    return s if len(s) <= n else s[: max(1, n - 1)] + "…"


def _wrap(text: str, width: int) -> list[str]:
    import textwrap
    out: list[str] = []
    for para in str(text).split("\n"):
        out += textwrap.wrap(para, max(10, width), break_on_hyphens=False) or [""]
    return out


# ── list helper ───────────────────────────────────────────────────────────
class View:
    name = ""
    title = ""
    help = ""
    help_short = ""

    def __init__(self):
        self.cur = 0
        self.rowmap: dict[int, int] = {}       # drawn row -> item (taps / clicks)

    def on_show(self, ui):
        pass

    def move(self, k: str, n: int) -> bool:
        step = {"UP": -1, "k": -1, "DOWN": 1, "j": 1, "PGUP": -10, "PGDN": 10}.get(k)
        if k == "HOME":
            self.cur = 0
        elif k == "END":
            self.cur = max(0, n - 1)
        elif step is None:
            return False
        else:
            self.cur += step
        self.cur = max(0, min(self.cur, max(0, n - 1)))
        return True


def _sel(row: Row, on: bool) -> Row:
    if not on:
        return row
    return [(t, "sel" if s in ("", "dim", "frame") else s + "_b") for t, s in row]


def _status(loader: Loader, what: str) -> Row | None:
    if loader.err:
        return [(f"  {what}: {loader.err}", "bad")]
    if loader.data is None:
        wait = time.monotonic() - loader.started if loader.started else 0
        return [(f"  loading {what}…" + (f" ({wait:.0f} s, not answering)" if wait > 10 else ""),
                 "warn" if wait > 10 else "dim")]
    return None


def _snap_target(ui) -> str:
    from . import links
    return links.active_target()


def _streams(ui) -> int:
    pf = (ui.snapshot or {}).get("_prefetch") or {}
    if time.time() - float(pf.get("t") or 0) > 120:
        return 0
    return len(pf.get("streams") or [])


def _remount(ui):
    from .rclone import RcloneManager
    n = _streams(ui)
    warn = (f"{n} film{'s are' if n != 1 else ' is'} playing - "
            "playback stalls for ~10 s while the mount restarts. " if n else "")
    ui.confirm(warn + "Remount now so the change takes effect?",
               lambda: ui.act("remount", RcloneManager.restart, lambda r: ui.after_remount(r)),
               title="APPLY: REMOUNT")


# ── Sources: the servers the mount is made of ─────────────────────────────
class SourcesView(View):
    name, title = "sources", "Sources"
    help = ("↑↓ select · Enter browse · t test · T test all · a add · e edit · "
            "space in/out of mount · d delete · R remount · r reload")
    help_short = "Enter browse t/T test a add e edit spc in/out d del R remount"

    def __init__(self):
        super().__init__()
        self.tree = Loader(self._load)
        self.tests: dict[str, dict] = {}
        self.pending = False              # membership changed, remount not done yet
        self.test_all = False             # T pressed before the list had loaded

    @staticmethod
    def _load():
        from . import links, remotes
        return remotes.source_tree(links.active_remote())

    def on_show(self, ui):
        self.tree.refresh()

    def items(self) -> list[dict]:
        d = self.tree.data or {}
        return list(d.get("rows", [])) + list(d.get("others", []))

    def _test_all(self) -> int:
        from . import remotes
        leaves = [i["name"] for i in self.items() if i["type"] not in remotes.GROUP_TYPES + ("missing",)]
        self._test(leaves)
        self.test_all = False
        return len(leaves)

    def _test(self, names: list[str]):
        from . import remotes
        sem = threading.Semaphore(4)

        def one(n):
            with sem:
                self.tests[n] = remotes.check_server(n)

        for n in names:
            self.tests[n] = {"testing": True}
            threading.Thread(target=one, args=(n,), daemon=True).start()

    def key(self, ui, k: str) -> bool:
        from . import remotes
        its = self.items()
        if self.move(k, len(its)):
            return True
        it = its[self.cur] if its else None
        root = (self.tree.data or {}).get("root", "")
        is_group = (self.tree.data or {}).get("type") in remotes.GROUP_TYPES
        if k == "r":
            self.tree.refresh()
        elif k == "T":
            if self.tree.data is None:
                self.test_all = True          # run as soon as the list arrives
                ui.say("testing all sources once the list has loaded…")
            else:
                ui.say(f"testing {self._test_all()} sources…")
        elif k == "R":
            _remount(ui)
        elif k == "a":
            ui.ask(self._add_form(ui, root, is_group))
        elif it is None:
            return False
        elif k == "t":
            if it["type"] in remotes.GROUP_TYPES:
                ui.say(f"{it['name']} is a group - test its members (T tests all)")
            else:
                self._test([it["name"]])
        elif k in ("ENTER", "b"):
            ui.goto("browse", remote=it["name"] + ":")
        elif k == "e":
            if it["type"] not in remotes.KINDS:
                ui.say(f"only http/ftp sources can be edited here ({it['name']} is {it['type']})")
            else:
                ui.ask(self._edit_form(ui, it))
        elif k in (" ", "x"):
            self._toggle(ui, it, root, is_group)
        elif k == "d":
            ui.confirm(f"Delete source '{it['name']}'?  It is taken out of the mount and its rclone "
                       "settings are deleted. No films or files are touched.",
                       lambda: ui.act(f"delete {it['name']}", lambda: remotes.remove_server(it["name"]),
                                      lambda r: self._done(ui, r)),
                       title="DELETE SOURCE")
        else:
            return False
        return True

    def _done(self, ui, r: dict):
        ui.say(r.get("msg", ""))
        if r.get("ok") and r.get("remount"):
            self.pending = True
        self.tree.refresh()

    def _toggle(self, ui, it, root, is_group):
        from . import remotes
        if it["member"]:
            grp = it["parent"]
            ui.confirm(f"Take '{it['name']}' out of {grp}?  Its films disappear from the mount (and "
                       "from Plex at the next scan) after a remount. The source stays saved - "
                       "space adds it back.",
                       lambda: ui.act(f"exclude {it['name']}",
                                      lambda: remotes.set_member(grp, it["name"], False),
                                      lambda r: self._done(ui, r)),
                       title="TAKE OUT OF MOUNT")
        elif not is_group:
            ui.say(f"the mount uses only {root}: - make a union remote to merge several sources")
        else:
            ui.act(f"include {it['name']}", lambda: remotes.set_member(root, it["name"], True),
                   lambda r: self._done(ui, r))

    def _add_form(self, ui, root, is_group) -> Form:
        from . import remotes

        def submit(v):
            spec = {"name": v["name"].strip(), "kind": v["kind"], "address": v["address"].strip()}
            if v["kind"] == "ftp":
                spec.update(port=v["port"].strip(), user=v["user"].strip(),
                            password=v["password"], tls=v["tls"])
            srv, err = remotes.parse_server(spec)
            if srv is None:
                return err

            def job():
                r = remotes.add_server(spec)
                if r.get("ok") and v.get("include") and is_group:
                    m = remotes.set_member(root, srv["name"], True)
                    r = {**m, "msg": r["msg"] + (" " + m["msg"] if m.get("ok") else " - but: " + m["msg"])}
                return r

            ui.act(f"add {srv['name']}", job, lambda r: self._done(ui, r))
            ui.say(f"testing {srv['name']}, then saving…")
            return None

        fields = [{"key": "kind", "label": "Type", "kind": "choice", "choices": ["http", "ftp"],
                   "hint": "http = a web folder index (h5ai / Apache)"},
                  {"key": "name", "label": "Name", "hint": "letters/digits, e.g. DhakaFlix9"},
                  {"key": "address", "label": "Address", "hint": "e.g. http://172.16.50.9/DHAKA-FLIX-9/"},
                  {"key": "port", "label": "Port", "when": lambda v: v["kind"] == "ftp", "hint": "empty = 21"},
                  {"key": "user", "label": "User", "when": lambda v: v["kind"] == "ftp",
                   "hint": "empty = anonymous"},
                  {"key": "password", "label": "Password", "kind": "secret",
                   "when": lambda v: v["kind"] == "ftp" and bool(v["user"].strip())},
                  {"key": "tls", "label": "FTPS (TLS)", "kind": "check", "when": lambda v: v["kind"] == "ftp"}]
        if is_group:
            fields.append({"key": "include", "label": f"Add to {root}", "kind": "check", "value": True,
                           "hint": "its films appear in the mount after a remount"})
        return Form("ADD SOURCE", fields, submit, note="The connection is tested before anything is saved.")

    def _edit_form(self, ui, it) -> Form:
        from . import remotes

        def submit(v):
            spec = {"address": v["address"].strip()}
            if it["type"] == "ftp":
                spec.update(port=v["port"].strip(), user=v["user"].strip(), password=v["password"],
                            tls=v["tls"])
            ui.act(f"edit {it['name']}", lambda: remotes.edit_server(it["name"], spec),
                   lambda r: self._done(ui, r))
            ui.say(f"testing the new address of {it['name']}…")
            return None

        fields = [{"key": "address", "label": "Address", "value": it.get("url", "")}]
        if it["type"] == "ftp":
            fields += [{"key": "port", "label": "Port"}, {"key": "user", "label": "User"},
                       {"key": "password", "label": "Password", "kind": "secret",
                        "hint": "empty = keep the saved password"},
                       {"key": "tls", "label": "FTPS (TLS)", "kind": "check"}]
        return Form(f"EDIT {it['name']}", fields, submit,
                    note="The new address is tested first; nothing changes if it fails.")

    def rows(self, ui, width: int, height: int) -> tuple[list[Row], int | None]:
        from . import remotes
        rows: list[Row] = []
        d = self.tree.data or {}
        st = _status(self.tree, "sources")
        if st:
            return [st], None
        if self.test_all:
            self._test_all()
        rows.append([("  mount ", "dim"), (f"{d.get('root')}: ", "accent"), (f"({d.get('type')})", "dim"),
                     ("  →  " + _snap_target(ui), "dim")])
        if self.pending:
            rows.append([("  ⚠ changes saved - press R to remount and apply them", "warn")])
        rows.append([])
        its = self.items()
        focus = None
        n_mem = len(d.get("rows", []))
        if not n_mem and d.get("type") not in remotes.GROUP_TYPES:
            rows.append([("  the mount is a single source (not a union) - its files: Enter", "dim")])
        url_w = max(0, width - 46)
        for i, it in enumerate(its):
            if i == n_mem:
                rows.append([])
                rows.append([("  NOT IN THE MOUNT  (space adds one)", "head")])
            t = self.tests.get(it["name"], {})
            if it["type"] in remotes.GROUP_TYPES:
                res, rs = f"group of {sum(1 for r in its if r['parent'] == it['name'])}", "dim"
            elif t.get("testing"):
                res, rs = "testing…", "dim"
            elif "ok" in t:
                res, rs = (f"✓ {t['ms']} ms", "ok") if t["ok"] else ("✗ " + str(t["msg"])[:30], "bad")
            elif it["type"] == "missing":
                res, rs = "✗ not configured", "bad"
            else:
                res, rs = "", "dim"
            mark, ms = ("●", {True: "ok", False: "bad"}.get(t.get("ok"), "accent")) if it["member"] \
                else ("○", "dim")
            ind = "   " * it["depth"]
            name_w = max(10, 18 - len(ind))
            row: Row = [("  " + ind, ""), (mark + " ", ms), (f"{it['name'][:name_w]:<{name_w}}", ""),
                        (f" {it['type']:<7}", "dim"), (f" {res:<16}", rs)]
            if url_w > 12:
                row.append((" " + it.get("url", "")[:url_w], "dim"))
            self.rowmap[len(rows)] = i
            if i == self.cur:
                focus = len(rows)
            rows.append(_sel(row, i == self.cur))
        if its:
            it = its[min(self.cur, len(its) - 1)]
            t = self.tests.get(it["name"], {})
            body = [[("address ", "dim"), (it.get("url") or "-", "")],
                    [("in mount ", "dim"), (f"yes - member of {it['parent']}" if it["member"] else "no",
                                            "ok" if it["member"] else "dim")]]
            if "ok" in t:
                body.append([("last test ", "dim"), (("reachable, " if t["ok"] else "FAILED: ") + str(t["msg"])
                                                     + (f" ({t['ms']} ms)" if t.get("ms") is not None else ""),
                                                     "ok" if t["ok"] else "bad")])
                if t.get("detail"):
                    body += [[(ln, "dim")] for ln in _wrap(t["detail"], width - 4)[:3]]
            rows.append([])
            rows += box(it["name"], body, width)
        return rows, focus


# ── Browse: walk the mount (or one source) ────────────────────────────────
def scan_folder(path: str, budget: float = 4.0, cap: int = 5000) -> list[dict]:
    """[{name, dir, size}] of one folder. Sizes stop after *budget* seconds
    (each one is a request to rclone); a huge folder is cut at *cap*."""
    out: list[dict] = []
    t0 = time.monotonic()
    with os.scandir(path) as it:
        for e in it:
            try:
                d = e.is_dir()
            except OSError:
                d = False
            size = None
            if not d and time.monotonic() - t0 < budget:
                try:
                    size = e.stat().st_size
                except OSError:
                    pass
            out.append({"name": e.name, "dir": d, "size": size})
            if len(out) >= cap:
                break
    return out


class BrowseView(View):
    name, title = "browse", "Browse"
    help = ("↑↓ select · Enter open · ← / Backspace up · / filter · g mount root · "
            "n new Plex library here · A add folder to a library · r reload")
    help_short = "Enter open ←/Bksp up / filter g root n new lib A add to lib"

    def __init__(self):
        super().__init__()
        self.remote = ""                 # "" = the mount, else "Name:" (one source)
        self.root = ""
        self.rel: list[str] = []
        self.filter = ""
        self.loader = Loader(self._load)
        self._pos: dict[tuple, int] = {}

    def _load(self, remote, root, rel):
        if remote:
            from .remotes import list_dir
            items, err = list_dir(remote, "/".join(rel))
            if items is None:
                raise RuntimeError(err)
        else:
            items = scan_folder(os.path.join(root, *rel))
        items.sort(key=lambda i: (not i["dir"], i["name"].lower()))
        return items

    def path(self) -> str:
        if self.remote:
            return self.remote + "/".join(self.rel)
        return os.path.join(self.root, *self.rel)

    def open(self, ui, remote: str = "", path: str = ""):
        from . import links
        self.remote = remote
        if remote:
            self.root, self.rel = "", []
        else:
            target = links.active_target()
            p = os.path.normpath(path) if path else target
            if p == target or p.startswith(target.rstrip("/\\") + os.sep):
                self.root = target
                self.rel = [x for x in os.path.relpath(p, target).split(os.sep) if x and x != "."]
            else:
                self.root, self.rel = p, []
        self.cur, self.filter = 0, ""
        self.reload(ui)

    def on_show(self, ui):
        if not self.root and not self.remote:
            self.open(ui)

    def reload(self, ui):
        state = ((ui.snapshot or {}).get("health") or {}).get("state")
        if not self.remote and state == "jammed":
            self.loader.data, self.loader.err = None, "the mount is stuck (MOUNT STUCK) - not listing it"
            return
        self.loader.data, self.loader.err = None, ""
        if not self.loader.refresh(self.remote, self.root, list(self.rel)):
            self.loader.err = "the previous listing is still waiting for the mount"

    def items(self) -> list[dict]:
        its = self.loader.data or []
        if self.filter:
            f = self.filter.lower()
            its = [i for i in its if f in i["name"].lower()]
        return its

    def _go(self, ui, rel: list[str]):
        self._pos[tuple(self.rel)] = self.cur
        self.rel = rel
        self.cur, self.filter = self._pos.get(tuple(rel), 0), ""
        self.reload(ui)

    def key(self, ui, k: str) -> bool:
        its = self.items()
        if self.move(k, len(its)):
            return True
        it = its[self.cur] if its else None
        if k in ("ENTER", "RIGHT", "l") and it:
            if it["dir"]:
                self._go(ui, self.rel + [it["name"]])
            else:
                ui.say(f"{it['name']}  ·  {_mb(it['size']) if it['size'] is not None else '? MB'}")
        elif k in ("BACK", "LEFT", "h"):
            if self.filter:
                self.filter = ""
            elif self.rel:
                self._go(ui, self.rel[:-1])
            else:
                ui.say("already at the top")
        elif k == "r":
            self.reload(ui)
        elif k == "g":
            self.open(ui)
        elif k == "/":
            def setf(v):
                self.filter, self.cur = v["q"].strip(), 0
            ui.ask(Form("FILTER", [{"key": "q", "label": "Name contains", "value": self.filter}], setf))
        elif k in ("n", "A"):
            if self.remote:
                ui.say("Plex reads the mount, not single sources - press g to browse the mount")
                return True
            folder = os.path.join(self.path(), it["name"]) if it and it["dir"] else self.path()
            ui.ask(PlexView.add_form(ui, folder) if k == "n" else PlexView.attach_form(ui, folder))
        else:
            return False
        return True

    def rows(self, ui, width: int, height: int) -> tuple[list[Row], int | None]:
        where = ("source " + self.remote) if self.remote else "mount"
        crumbs = " › ".join([self.root or self.remote] + self.rel) if not self.remote else \
            " › ".join([self.remote] + self.rel)
        rows: list[Row] = [[(f"  {where}: ", "dim"), (crumbs[-(width - 12):], "accent")]]
        st = _status(self.loader, "folder")
        if st:
            return rows + [st], None
        its = self.items()
        all_ = self.loader.data or []
        nd = sum(1 for i in all_ if i["dir"])
        info = f"  {nd} folders · {len(all_) - nd} files"
        if self.filter:
            info += f"   filter '{self.filter}': {len(its)} shown (Backspace clears)"
        rows += [[(info, "dim")], []]
        if not its:
            rows.append([("  (empty)", "dim")])
        focus = None
        nw = max(10, width - 16)
        for i, it in enumerate(its):
            if it["dir"]:
                row: Row = [("  ▸ ", "accent"), (_short(it["name"], width - 6), "")]
            else:
                size = _mb(it["size"]) if it["size"] is not None else ""
                row = [("    ", ""), (f"{_short(it['name'], nw - 1):<{nw - 1}}", ""), (f" {size:>9}", "dim")]
            self.rowmap[len(rows)] = i
            if i == self.cur:
                focus = len(rows)
            rows.append(_sel(row, i == self.cur))
        return rows, focus


# ── Plex libraries ────────────────────────────────────────────────────────
def _libs():
    from .plexm import PlexManager
    libs = PlexManager.libraries(refresh=True)
    if libs is None:
        raise RuntimeError("Plex is not answering")
    return libs


class PlexView(View):
    name, title = "plex", "Plex"
    help = "↑↓ select · Enter browse its folder · s scan · S scan all · a add · e edit · d delete · r reload"
    help_short = "Enter browse s scan S all a add e edit d delete r reload"
    shared = Loader(_libs)

    def on_show(self, ui):
        self.shared.refresh()

    def key(self, ui, k: str) -> bool:
        from .plexm import PlexManager
        libs = self.shared.data or []
        if self.move(k, len(libs)):
            return True
        lib = libs[self.cur] if libs else None
        if k == "r":
            self.shared.refresh()
        elif k == "a":
            ui.ask(self.add_form(ui, ""))
        elif k == "S":
            ui.act("scan all", PlexManager.scan_all, lambda r: ui.say(f"scan all: {r.get('msg', '')}"))
        elif lib is None:
            return False
        elif k == "s":
            ui.act(f"scan {lib['title']}", lambda: PlexManager.scan_library(lib["key"]),
                   lambda r: ui.say(f"scan {lib['title']}: {r.get('msg', '')}"))
        elif k == "e":
            ui.ask(self.edit_form(ui, lib))
        elif k == "d":
            ui.confirm(f"Delete the Plex library '{lib['title']}' ({lib.get('count') or '?'} items)?  "
                       "Plex forgets it, its watch history and artwork. Your films are NOT deleted.",
                       lambda: ui.act(f"delete {lib['title']}", lambda: PlexManager.remove_library(lib["key"]),
                                      lambda r: (ui.say(r.get("msg", "")), self.shared.refresh())),
                       title="DELETE LIBRARY")
        elif k in ("ENTER", "b"):
            here = [p for p in lib.get("paths", []) if os.path.isabs(p) and not (os.name != "nt" and ":\\" in p)]
            if not here:
                ui.say(f"{lib['title']}'s folders are not on this computer: " + ", ".join(lib.get("paths", [])))
            else:
                ui.goto("browse", path=here[0])
        else:
            return False
        return True

    @staticmethod
    def _run(ui, name, fn):
        ui.act(name, fn, lambda r: (ui.say(f"{name}: {r.get('msg', '')}"), PlexView.shared.refresh()))

    @staticmethod
    def add_form(ui, folder: str) -> Form:
        from .cli_manage import check_folders
        from .plexm import PlexManager

        def submit(v):
            if not v["name"].strip():
                return "Give the library a name"
            good, why = check_folders([v["folder"]])
            if not good:
                return why or "Enter a folder"
            PlexView._run(ui, f"add library {v['name'].strip()}",
                          lambda: PlexManager.add_library(v["name"].strip(), v["type"], good))
            return None

        base = os.path.basename(folder.rstrip("/\\")) if folder else ""
        return Form("NEW PLEX LIBRARY",
                    [{"key": "name", "label": "Name", "value": base},
                     {"key": "type", "label": "Type", "kind": "choice", "choices": list(LIB_TYPES),
                      "hint": "movie = films · show = TV series · artist = music"},
                     {"key": "folder", "label": "Folder", "value": folder,
                      "hint": "a folder on the mount (or a local one)"}],
                    submit, note="Plex scans it right after it is created.")

    @staticmethod
    def attach_form(ui, folder: str) -> Form:
        from .cli_manage import check_folders
        from .plexm import PlexManager
        libs = PlexView.shared.data or []
        if not libs:
            PlexView.shared.refresh()
            return Form("ADD FOLDER TO A LIBRARY", [{"key": "x", "label": "Library", "kind": "choice",
                                                    "choices": ["(Plex libraries still loading - Esc)"]}],
                        lambda v: "Plex libraries are still loading - try again in a moment")
        names = [f"{lb['title']} ({lb['type']})" for lb in libs]

        def submit(v):
            good, why = check_folders([v["folder"]])
            if not good:
                return why or "Enter a folder"
            lib = libs[names.index(v["lib"])]
            PlexView._run(ui, f"add folder to {lib['title']}",
                          lambda: PlexManager.update_library(lib["key"], add_paths=good))
            return None

        return Form("ADD FOLDER TO A LIBRARY",
                    [{"key": "lib", "label": "Library", "kind": "choice", "choices": names},
                     {"key": "folder", "label": "Folder", "value": folder}], submit)

    @staticmethod
    def edit_form(ui, lib: dict) -> Form:
        from .cli_manage import check_folders
        from .plexm import PlexManager
        keep = "(keep all folders)"

        def submit(v):
            name = v["name"].strip()
            adds: list[str] = []
            if v["add"].strip():
                good, why = check_folders([v["add"]])
                if not good:
                    return why
                adds = good
            rem = [] if v["remove"] == keep else [v["remove"]]
            if len(rem) and len(lib.get("paths", [])) - 1 + len(adds) < 1:
                return "A library needs at least one folder - add the new one first"
            if name == lib["title"] and not adds and not rem:
                return "Nothing changed"
            PlexView._run(ui, f"edit {lib['title']}",
                          lambda: PlexManager.update_library(lib["key"], name=name if name != lib["title"] else None,
                                                             add_paths=adds, remove_paths=rem))
            return None

        return Form(f"EDIT LIBRARY {lib['title']}",
                    [{"key": "name", "label": "Name", "value": lib["title"]},
                     {"key": "add", "label": "Add folder", "hint": "empty = none"},
                     {"key": "remove", "label": "Remove folder", "kind": "choice",
                      "choices": [keep] + list(lib.get("paths", []))}],
                    submit)

    def rows(self, ui, width: int, height: int) -> tuple[list[Row], int | None]:
        st = _status(self.shared, "Plex libraries")
        if st:
            return [st], None
        libs = self.shared.data or []
        rows: list[Row] = [[(f"  {len(libs)} libraries", "dim")], []]
        tw = max(10, width - 30)
        focus = None
        for i, lb in enumerate(libs):
            cnt = lb.get("count")
            cnt = f"{int(cnt):,}" if str(cnt or "").isdigit() else "?"
            row: Row = [("  ", ""), (f"{lb['title'][:tw]:<{tw}}", ""), (f" {lb.get('type', ''):<7}", "dim"),
                        (f"{cnt:>9}", "accent")]
            self.rowmap[len(rows)] = i
            if i == self.cur:
                focus = len(rows)
            rows.append(_sel(row, i == self.cur))
        if libs:
            lb = libs[min(self.cur, len(libs) - 1)]
            body: list[Row] = [[("folders", "dim")]]
            body += [[("  " + p, "")] for p in lb.get("paths", [])] or [[("  (none)", "warn")]]
            ls = lb.get("last_scanned") or 0
            if ls:
                ls = ls / 1000 if ls > 1e11 else ls
                body.append([("last scan ", "dim"), (time.strftime("%Y-%m-%d %H:%M", time.localtime(ls)), "")])
            body.append([("key ", "dim"), (str(lb.get("key")), "")])
            rows.append([])
            rows += box(lb["title"], body, width)
        return rows, focus


# ── Links: which remote mounts to which folder ────────────────────────────
def _links_state():
    from . import links
    from .rclone import RcloneManager
    d = links.load_links()
    live = {(m["remote"], os.path.normpath(m["target"])) for m in RcloneManager.live_mounts()}
    d["mounted"] = [lk["name"] for lk in d["links"] if (lk["remote"], os.path.normpath(lk["target"])) in live]
    d["saved"] = links.LINKS_FILE.exists()
    d["remotes"] = RcloneManager.list_remotes()
    return d


class LinksView(View):
    name, title = "links", "Links"
    help = "↑↓ select · Enter make active (remounts) · b browse · a add · e edit · d delete · r reload"
    help_short = "Enter activate b browse a add e edit d delete"

    def __init__(self):
        super().__init__()
        self.loader = Loader(_links_state)

    def on_show(self, ui):
        self.loader.refresh()

    def _save(self, ui, active: str, entries: list[dict], then_remount: bool = False):
        from . import links
        from .rclone import RcloneManager

        def job():
            r = links.save_registry(active, entries)
            if r.get("ok") and then_remount and RcloneManager.is_running():
                r2 = RcloneManager.restart()
                r = {**r2, "msg": "saved; " + str(r2.get("msg", ""))}
            return r

        ui.act("save links", job, lambda r: (ui.say(r.get("msg", "")), self.loader.refresh()))

    def key(self, ui, k: str) -> bool:
        d = self.loader.data or {}
        lks = d.get("links", [])
        if self.move(k, len(lks)):
            return True
        lk = lks[self.cur] if lks else None
        saved = [dict(x) for x in lks] if d.get("saved") else []
        if k == "r":
            self.loader.refresh()
        elif k == "a":
            ui.ask(self._form(ui, None, d, saved))
        elif lk is None:
            return False
        elif k == "e":
            ui.ask(self._form(ui, lk, d, [dict(x) for x in lks]))
        elif k == "ENTER":
            if lk["name"] == d.get("active"):
                ui.say(f"'{lk['name']}' is already the active link")
            else:
                ui.confirm(f"Make '{lk['name']}' the active link?  The mount moves to {lk['target']} "
                           f"({lk['remote']}); playing films stall while it remounts.",
                           lambda: self._save(ui, lk["name"], lks, then_remount=True), title="ACTIVATE LINK")
        elif k == "b":
            ui.goto("browse", path=lk["target"])
        elif k == "d":
            if lk["name"] == d.get("active"):
                ui.say("that is the active link - activate another one first")
            else:
                ui.confirm(f"Delete the link '{lk['name']}'?  Only the link is removed - no files.",
                           lambda: self._save(ui, d["active"], [x for x in lks if x["name"] != lk["name"]]),
                           title="DELETE LINK")
        else:
            return False
        return True

    def _form(self, ui, lk, d, entries) -> Form:
        from . import links
        rem = [r + ":" for r in d.get("remotes", [])] or [links.DEFAULT_REMOTE]
        cur_remote = lk["remote"] if lk else rem[0]
        if cur_remote not in rem:
            rem = [cur_remote] + rem

        def submit(v):
            name = v["name"].strip()
            target = os.path.abspath(os.path.expanduser(v["target"].strip())) if v["target"].strip() else ""
            new = {"name": name, "remote": v["remote"], "target": target}
            if lk is None:
                ents = entries + [new]
                err = links.validate_entry(new, entries)
                active = d.get("active") if entries else name
            else:
                ents = [new if x["name"] == lk["name"] else x for x in entries]
                err = links.validate_entry(new, [x for x in ents if x is not new])
                active = name if d.get("active") == lk["name"] else d.get("active")
            if err:
                return err
            remount = lk is not None and d.get("active") == lk["name"] and (
                new["remote"] != lk["remote"] or new["target"] != lk["target"])
            self._save(ui, active, ents, then_remount=remount)
            return None

        dflt = os.path.join(os.path.expanduser("~"), "media-mount", "new")
        return Form("EDIT LINK" if lk else "ADD LINK",
                    [{"key": "name", "label": "Name", "value": lk["name"] if lk else ""},
                     {"key": "remote", "label": "Remote", "kind": "choice", "choices": rem, "value": cur_remote,
                      "hint": "the server (or union of servers) to mount"},
                     {"key": "target", "label": "Folder", "value": lk["target"] if lk else dflt,
                      "hint": "where it appears on this computer"}],
                    submit, note="Editing the active link remounts it.")

    def rows(self, ui, width: int, height: int) -> tuple[list[Row], int | None]:
        st = _status(self.loader, "links")
        if st:
            return [st], None
        d = self.loader.data or {}
        rows: list[Row] = [[("  ★ active (what LANflix mounts) · ● mounted now", "dim")], []]
        focus = None
        for i, lk in enumerate(d.get("links", [])):
            on = lk["name"] in d.get("mounted", [])
            row: Row = [("  ", ""), ("★" if lk["name"] == d.get("active") else " ", "accent"),
                        ("● " if on else "○ ", "ok" if on else "dim"),
                        (f"{lk['name'][:14]:<14}", ""), (f" {lk['remote']}", "accent"),
                        (" → " + lk["target"], "dim")]
            self.rowmap[len(rows)] = i
            if i == self.cur:
                focus = len(rows)
            rows.append(_sel(_fit(row, width), i == self.cur))
        if not d.get("saved"):
            rows += [[], [("  (built-in default link - nothing saved yet; adding one saves the list)", "dim")]]
        return rows, focus


# ── Services: what runs, restart any part ─────────────────────────────────
STATE_WORD = {"ok": ("running", "ok"), "warn": ("check", "warn"), "bad": ("PROBLEM", "bad"),
              "off": ("stopped", "dim")}


class ServicesView(View):
    name, title = "services", "Services"
    help = "↑↓ select · Enter/r restart · s start · x stop · l its log · t scheduled restart · R refresh"
    help_short = "Enter restart s start x stop l log t schedule"
    REFRESH_S = 4.0

    def __init__(self):
        super().__init__()
        self.loader = Loader(self._load)

    @staticmethod
    def _load(snap):
        from .services import list_services
        return list_services(snap)

    def on_show(self, ui):
        self.loader.refresh(ui.snapshot)

    def _do(self, ui, it, action):
        from . import services
        label = f"{action} {it['name']}"

        def go():
            ui.act(label, lambda: services.run(it["key"], action),
                   lambda r: (ui.say(f"{label}: {r.get('msg', '')}"), self.loader.refresh(ui.snapshot)))

        if action == "stop":
            what = {"rclone": "Films stop playing and Plex sees empty folders until you start it again "
                              "(the watcher will NOT remount it on its own).",
                    "plex": "Nobody can watch until it is started again (the watcher will not restart it)."}
            ui.confirm(f"Stop {it['name']}? {what.get(it['key'], '')}", go, title="STOP")
        elif action == "restart" and it["key"] in ("plex", "rclone") and hasattr(ui, "careful"):
            ui.careful(f"restarting {it['name']}", go, title="RESTART")
        else:
            go()

    def key(self, ui, k: str) -> bool:
        its = self.loader.data or []
        if self.move(k, len(its)):
            return True
        if k == "R":
            self.loader.refresh(ui.snapshot)
            return True
        if k == "t" and hasattr(ui, "schedule_form"):
            ui.schedule_form()
            return True
        if not its:
            return False
        it = its[self.cur]
        acts = it.get("actions", ())
        if k in ("ENTER", "r"):
            if "restart" in acts:
                self._do(ui, it, "restart")
            elif "start" in acts:
                self._do(ui, it, "start")
            else:
                ui.say(f"{it['name']}: nothing to restart from here")
        elif k == "s":
            self._do(ui, it, "start") if "start" in acts else ui.say(f"{it['name']} is already running")
        elif k == "x":
            self._do(ui, it, "stop") if "stop" in acts else ui.say(f"{it['name']} can't be stopped from here")
        elif k == "l":
            log = {"rclone": "rclone", "plex": "plex", "watcher": "watcher"}.get(it["key"], "events")
            if hasattr(ui, "show_log"):
                ui.show_log(log)
        else:
            return False
        return True

    def rows(self, ui, width: int, height: int) -> tuple[list[Row], int | None]:
        from .services import fmt_age
        if not self.loader.loading and time.monotonic() - self.loader.at > self.REFRESH_S:
            self.loader.refresh(ui.snapshot)
        st = _status(self.loader, "services")
        if st and self.loader.data is None:
            return [st], None
        its = self.loader.data or []
        heal = ui.mode_text() if hasattr(ui, "mode_text") else ""
        from . import schedule as sc
        from .config import load as load_settings
        c = load_settings()
        sched = sc.describe(c.get("restart_schedule", "off"), c.get("restart_what", "all"), c.get("restart_wait", "120"))
        rows: list[Row] = [[("  healing: ", "dim"), (heal, "accent"),
                            ("  · failed heals retried every 30 min · hung watcher restarted", "dim")],
                           [("  scheduled restart: ", "dim"), (sched[: max(10, width - 24)], "accent" if sched != "off" else "dim"),
                            ("  (t to change)", "dim")], []]
        focus = None
        nw = 18 if width >= 60 else 14
        for i, it in enumerate(its):
            word, sty = STATE_WORD.get(it["state"], ("?", "dim"))
            up = f"up {fmt_age(it['up'])}" if it.get("up") is not None else ""
            row: Row = [("  ", ""), ("● ", sty), (f"{it['name'][:nw]:<{nw}}", ""), (f" {word:<8}", sty)]
            if width >= 54:
                row.append((f" {up:<13}", "dim"))
            if width >= 70 and it.get("pid"):
                row.append((f" pid {it['pid']}", "dim"))
            self.rowmap[len(rows)] = i
            if i == self.cur:
                focus = len(rows)
            rows.append(_sel(row, i == self.cur))
        if its:
            it = its[min(self.cur, len(its) - 1)]
            body: list[Row] = [[(ln, "")] for ln in _wrap(it.get("detail", ""), width - 4)]
            acts = it.get("actions", ())
            keys = [k for k, a in (("Enter restart", "restart"), ("s start", "start"), ("x stop", "stop")) if a in acts]
            body.append([("  ".join(keys + ["l log"]) if keys else "status only · l log", "accent")])
            rows.append([])
            rows += box(it["name"], body, width)
        return rows, focus
