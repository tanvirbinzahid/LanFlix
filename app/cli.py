"""LANflix command line — everything the Windows dashboard does, from a terminal.

    lanflix dashboard            live terminal dashboard (health, pipeline, libraries, logs)
    lanflix status | health      one-shot overview / detailed mount health
    lanflix setup | doctor       first-run wizard / environment check
    lanflix server ...           HTTP (h5ai) or FTP servers as rclone remotes
    lanflix link ...             which server mounts to which folder
    lanflix mount|unmount|remount
    lanflix plex ...             start/stop/restart, libraries, scan, add/edit/remove, trash guard
    lanflix settings ...         mount/cache settings and presets
    lanflix quicklinks ...       shortcut links
    lanflix logs [rclone|plex|events] [-f]
    lanflix watch | service ...  background auto-heal + Plex watchdog (systemd --user)

Standard library only. State in ~/.config/lanflix (override: $LANFLIX_HOME).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys

from . import __version__, links
from . import cli_manage as m
from .config import DATA_DIR
from .term import BAD, OK, WARN, c, header, out, table

unit_text = m.unit_text          # re-exported (tests, docs)
_STY = {"ok": "ok", "slow": "warn", "degraded": "warn", "disconnected": "bad"}


def _ago(s) -> str:
    if s is None:
        return "—"
    s = int(s)
    return f"{s}s" if s < 120 else (f"{s // 60} min" if s < 7200 else f"{s // 3600} h")


# ── status / health ─────────────────────────────────────────────────────
def cmd_status(a) -> int:
    from .engine import Engine, recent_events
    from .tui import stages
    st = Engine(heal=False).status()
    if a.json:
        print(json.dumps(st, indent=2, default=str))
        return 0 if st["mount"]["healthy"] else 1
    h = st["health"]
    print(c(f"\n  ● {h.get('title')}", _STY.get(h["state"], "accent")) + c(f"   {h.get('why', '')}", "dim"))
    print("\n  " + c("  ──▶  ", "dim").join(c("● " + n, s) for n, s in stages(st)))
    lk = st["link"]
    header("MOUNT", f"{lk['remote']} → {lk['target']}")
    lat, cache, cnt = h.get("latency_ms"), h.get("cache"), h.get("listing_count")
    table([["listing", f"{cnt if cnt is not None else '—'} folders",
            "latency", f"{lat:.0f} ms" if lat is not None else "—"],
           ["rclone up", _ago(h.get("rclone_uptime_s")), "remote errors (5 min)", h.get("remote_errors", 0)],
           ["cache", f"{cache['used_gb']} / {cache['limit_gb']} GB" if cache else "—",
            "last healthy", f"{_ago(h.get('last_ok_ago_s'))} ago" if h.get("last_ok_ago_s") is not None else "—"]])
    p = st["plex"]
    header("PLEX", "reachable" if p["reachable"] else "not reachable")
    from .util import library_folder_report
    rep = library_folder_report(p["libraries"]) if st["mount"].get("healthy") else {}
    for lb in p["libraries"]:
        r = rep.get(lb["title"], {})
        miss = r.get("missing", [])
        n = "—" if lb.get("count") is None else f"{int(lb['count']):,}"
        mark = (c(f"⚠ {len(miss)} folder(s) missing", "warn") if miss
                else c("? folders not checked (mount slow)", "dim") if r.get("unknown") or not rep
                else c("✓", "ok"))
        print(f"    {lb['title']:<26} {n:>8}  " + mark)
    sysi = st["system"]
    header("SYSTEM", sysi["hostname"])
    print(f"    CPU {sysi['cpu_pct']}%   RAM {sysi['memory'].get('used_pct', '—')}%   "
          f"uptime {sysi['uptime_hours']:.0f} h")
    ev = recent_events(5)
    if ev:
        header("RECENT EVENTS")
        for e in ev:
            print(c("    " + e, "dim"))
    print()
    return 0 if st["mount"]["healthy"] else 1


def cmd_health(_a) -> int:
    from .health import HealthModel
    d = HealthModel().diagnostics()
    print(c(f"\n  {d['state'].upper()} — {d.get('title')}", _STY.get(d["state"], "accent")))
    print(f"  {d.get('why', '')}\n")
    table([[k, v if v is not None else "—"] for k, v in (
        ("listing count", d.get("listing_count")), ("latency ms", d.get("latency_ms")),
        ("remote errors (5 min)", d.get("remote_errors")), ("rclone uptime", _ago(d.get("rclone_uptime_s"))),
        ("cache", d.get("cache")), ("suggested", ", ".join(d.get("actions") or []) or "—"))])
    return 0 if d["state"] in ("ok", "slow") else 1


# ── doctor / setup ──────────────────────────────────────────────────────
def cmd_doctor(_a) -> int:
    from .config import load
    from .plexm import PlexManager, _read_token, plex_base_url
    from .rclone import RcloneManager, detect_rclone
    problems = 0
    print(c(f"\n  LANflix {__version__} doctor", "title") + c(f"   config: {DATA_DIR}", "dim"))
    v = sys.version_info
    out(OK if v >= (3, 10) else BAD, f"Python {v.major}.{v.minor}" + ("" if v >= (3, 10) else " — need 3.10+"))
    problems += v < (3, 10)
    ver = RcloneManager.version()
    if ver != "unknown":
        out(OK, f"{ver}  ({detect_rclone()})")
    else:
        out(BAD, "rclone not found — curl https://rclone.org/install.sh | sudo bash")
        problems += 1
    if os.name != "nt":
        fm = shutil.which("fusermount3") or shutil.which("fusermount")
        if os.path.exists("/dev/fuse") and fm:
            out(OK, f"FUSE available ({fm})")
        else:
            out(BAD, "FUSE missing — sudo apt install fuse3")
            problems += 1
        try:
            allow = "user_allow_other" in [ln.strip() for ln in open("/etc/fuse.conf")]
        except OSError:
            allow = False
        if not allow:
            out(WARN, "user_allow_other is off — Plex (user 'plex') can't read the mount. "
                      "Fix: echo user_allow_other | sudo tee -a /etc/fuse.conf")
        elif not load().get("allow_other"):
            out(WARN, "user_allow_other is on but unused — lanflix settings set allow_other true")
        else:
            out(OK, "mount is shared with other users (allow_other)")
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        out(OK, f"config folder writable: {DATA_DIR}")
    except OSError as e:
        out(BAD, f"cannot create {DATA_DIR}: {e}")
        problems += 1
    act = links.active()
    why = links.protected_reason(act["target"])
    out(BAD if why else OK,
        f"active link '{act['name']}': {act['remote']} → {act['target']}" + (f" — {why}" if why else ""))
    problems += bool(why)
    if act["remote"].split(":")[0] not in RcloneManager.list_remotes():
        out(WARN, f"remote '{act['remote']}' is not configured — lanflix server add …")
    from . import plexhealth as ph
    if PlexManager.reachable():
        out(OK, f"Plex reachable at {plex_base_url()}")
        if not _read_token():
            out(WARN, "no Plex token — set LANFLIX_PLEX_TOKEN for library commands")
        else:
            smp = ph.probe()
            state = ph.classify(smp)
            acts = ph.activities()
            busy = ph.summarize(acts) if acts is not None else "unknown"
            out({"fast": OK, "busy": WARN, "stalled": BAD}.get(state, WARN),
                f"Plex responsiveness: {state} (database {smp.get('db_ms')} ms) — running: {busy}")
            if state in ("busy", "stalled") and acts:
                print(c("    Busy is normal during scans/artwork downloads; a restart would only lose the "
                        "work. Too many scans? lanflix plex tune", "dim"))
            tail = ph.LogTail(max_bytes=262144)
            tail.pos, tail.ino = 0, None                # read the recent end of the log once
            blocked = ph.recent_write_blocked(tail.read_new(), minutes=15)
            out(BAD if blocked else OK,
                "Plex database writes (playback start, watch progress): "
                + (f"FAILING - {blocked}x 'busy database' in the last 15 min; the watcher pauses "
                   "the background refresh (or: lanflix plex refresh --cancel)" if blocked else "ok"))
            problems += bool(blocked)
            m = ph.refresh_marker()
            if m:
                hours = load().get("plex_heavy_hours", "1-7")
                out(OK, "metadata/artwork refresh: " + (
                    f"paused so playback works; continues {hours}h when nobody is watching"
                    if m.get("paused") else "running (it pauses itself when someone watches)"))
            hours = {"6h": 6, "12h": 12, "24h": 24}.get(str(load().get("plex_scan_interval", "12h")), 12)
            targets = ph.tuning_targets(hours * 3600)
            plan = ph.tuning_plan(ph.read_prefs(set(targets)), targets)
            if plan and ph.libraries_on_mount():
                out(WARN, f"Plex settings not tuned for a network library ({', '.join(plan)}) — "
                          "lanflix plex tune --apply")
            elif not plan:
                out(OK, "Plex settings tuned for a network library")
            # A Plex app can switch this on ("Disable video stream transcoding"); then
            # every file the player can't take as-is fails with "This server is not
            # powerful enough to convert video". Reported, never silently overridden.
            remux = ph.read_prefs({"TranscoderCanOnlyRemuxVideo"}).get("TranscoderCanOnlyRemuxVideo", {})
            if remux.get("value") == "1":
                out(OK, "Plex video conversion: off (direct play only) - files a player can't take as-is "
                        "show 'not powerful enough to convert video'; lanflix plex convert on|off")
    else:
        out(WARN, f"Plex not reachable at {plex_base_url()}")
        cause = ph.crash_cause()
        if cause:
            print(c(f"    last Plex error: {cause}", "dim"))
    if ph.user_stopped():
        out(WARN, "Plex was stopped on purpose — the watcher will not restart it (lanflix plex start)")
    pr = ph.pressure()
    if pr:
        prob = ph.pressure_problem(pr)
        out(WARN if prob else OK,
            prob or f"memory: {pr.get('mem_avail_mb')} MB available of {pr.get('mem_total_mb')} MB, "
                    f"swap {pr.get('swap_used_mb')}/{pr.get('swap_total_mb')} MB, "
                    f"disk wait {(pr.get('io') or {}).get('some', 0):.0f}%")
    if os.name != "nt" and shutil.which("systemctl"):
        r = subprocess.run(["systemctl", "--user", "is-system-running"],
                           capture_output=True, text=True, timeout=10)
        state = (r.stdout or "").strip() or "unavailable"
        out(OK if state in ("running", "degraded") else WARN, f"systemd --user: {state}")
    print("\n  " + (c("All good.", "ok") if not problems else c(f"{problems} problem(s) found.", "bad")))
    return 0 if not problems else 1


def _ask(prompt: str, default: str = "") -> str:
    v = input(f"  {prompt}" + (c(f" [{default}]", "dim") if default else "") + ": ").strip()
    return v or default


def cmd_setup(_a) -> int:
    """Interactive first-run wizard: check → server → folder → Plex → save."""
    import getpass

    from . import config, remotes, setup
    from .rclone import RcloneManager
    print(c("\n  LANflix setup", "title") + c("   Ctrl+C to quit at any time", "dim"))
    header("1 · SYSTEM CHECK")
    for r in setup.probe_all().get("rows", []):
        out(OK if r.get("ok") else WARN, f"{r['label']:<16} {r['detail']}")
    header("2 · MEDIA SERVER")
    names = RcloneManager.list_remotes()
    if names:
        print("  Configured: " + ", ".join(names))
    remote = _ask("Server to mount (name, or 'new')", names[0] if names else "new")
    if remote == "new":
        spec = {"kind": _ask("Type: http or ftp", "http"), "name": _ask("Name (no spaces)", "MyServer")}
        spec["address"] = _ask("Address (e.g. http://172.16.50.14/DHAKA-FLIX-14/ or ftp://10.0.0.5/)")
        if spec["kind"] == "ftp" and _ask("Login needed? y/n", "n").lower().startswith("y"):
            spec["user"] = _ask("Username")
            spec["password"] = getpass.getpass("  Password: ")
        print("  Testing…")
        r = remotes.add_server(spec)
        out(OK if r["ok"] else BAD, r["msg"])
        if not r["ok"]:
            return 1
        remote = r["remote"]
    elif ":" not in remote:
        remote += ":"
    header("3 · MOUNT FOLDER")
    target = os.path.abspath(os.path.expanduser(_ask("Folder Plex will scan", str(links.DEFAULT_TARGET))))
    why = links.protected_reason(target)
    try:
        busy = os.path.isdir(target) and bool(os.listdir(target)) and not m._mounted(target)
    except OSError:                               # e.g. a dead mount left by a crash
        busy = False
    if why or busy:
        out(BAD, why or f"{target} already has files — choose an empty or new folder")
        return 1
    header("4 · PLEX")
    plex_url = _ask("Plex address", config.load().get("plex_base_url") or "http://127.0.0.1:32400")
    keep = [lk for lk in (links.load_links()["links"] if links.LINKS_FILE.exists() else [])
            if lk["name"] != "main"]                     # merge, never wipe other links
    r = links.save_registry("main", keep + [{"name": "main", "remote": remote, "target": target}])
    out(OK if r["ok"] else BAD, r["msg"])
    if not r["ok"]:
        return 1
    config.save({"plex_base_url": plex_url, "first_run_done": True})
    out(OK, "settings saved")
    print(c("\n  Next:  lanflix mount  →  lanflix service install --enable  →  lanflix dashboard\n", "accent"))
    return 0


def cmd_dashboard(a) -> int:
    from . import tui
    if a.once:
        from .engine import Engine
        print(tui.render_text(Engine(heal=False).status(), shutil.get_terminal_size((100, 30)).columns))
        return 0
    try:
        import curses  # noqa: F401
    except ImportError:
        print("The live dashboard needs curses (Linux/macOS). Use: lanflix dashboard --once")
        return 1
    return tui.run(heal=a.heal, interval=a.interval)   # None = heal while no watcher runs


# ── parser ──────────────────────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="lanflix",
                                description="Turn your local ISP server into your own Plex library.")
    p.add_argument("--version", action="version", version=f"LANflix {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    def cmd(name, fn, help_):
        sp = sub.add_parser(name, help=help_)
        sp.set_defaults(fn=fn)
        return sp

    d = cmd("dashboard", cmd_dashboard, "live terminal dashboard")
    hg = d.add_mutually_exclusive_group()
    hg.add_argument("--heal", dest="heal", action="store_const", const=True, default=None,
                    help="always auto-heal (default: heal only while no `lanflix watch` runs)")
    hg.add_argument("--no-heal", dest="heal", action="store_const", const=False,
                    help="only watch, never heal")
    d.add_argument("--interval", type=float, default=2.5)
    d.add_argument("--once", action="store_true", help="print one snapshot and exit")
    cmd("status", cmd_status, "overview: pipeline, mount, Plex, system").add_argument("--json", action="store_true")
    cmd("health", cmd_health, "detailed mount health verdict")
    cmd("doctor", cmd_doctor, "check rclone, FUSE, Plex and config")
    cmd("setup", cmd_setup, "interactive first-run wizard")

    srv = sub.add_parser("server", help="media servers (rclone remotes)").add_subparsers(dest="sub", required=True)
    srv.add_parser("list").set_defaults(fn=m.server_list)
    sa = srv.add_parser("add", help="add an HTTP (h5ai) or FTP server")
    sa.add_argument("kind", choices=["http", "ftp"])
    sa.add_argument("name")
    sa.add_argument("address")
    sa.add_argument("--port", type=int)
    sa.add_argument("--user", help="FTP username (default anonymous); password is prompted")
    sa.add_argument("--password-stdin", action="store_true")
    sa.add_argument("--tls", action="store_true", help="explicit FTPS")
    sa.set_defaults(fn=m.server_add)
    se = srv.add_parser("edit", help="point an http/ftp server at a new address (tested first)")
    se.add_argument("name")
    se.add_argument("address")
    se.add_argument("--port", type=int)
    se.add_argument("--user")
    se.add_argument("--password-stdin", action="store_true")
    se.add_argument("--tls", action="store_true")
    se.set_defaults(fn=m.server_edit)
    srv.add_parser("remove", help="delete a server (taken out of the mount first)").add_argument("name")
    srv.choices["remove"].set_defaults(fn=m.server_remove)
    st_ = srv.add_parser("test", help="check that servers answer (all if none named)")
    st_.add_argument("names", nargs="*")
    st_.set_defaults(fn=m.server_test)
    for verb in ("include", "exclude"):
        sx = srv.add_parser(verb, help=("add a server to" if verb == "include" else "take a server out of")
                            + " the mounted union (remount to apply)")
        sx.add_argument("name")
        sx.add_argument("--group", help="union/combine remote (default: the active link's remote)")
        sx.set_defaults(fn=m.server_include if verb == "include" else m.server_exclude)

    lk = sub.add_parser("link", help="which server mounts to which folder").add_subparsers(dest="sub", required=True)
    lk.add_parser("list").set_defaults(fn=m.link_list)
    la = lk.add_parser("add")
    for x in ("name", "remote", "target"):
        la.add_argument(x)
    la.add_argument("--activate", action="store_true")
    la.set_defaults(fn=m.link_add)
    le = lk.add_parser("edit")
    le.add_argument("name")
    le.add_argument("--remote")
    le.add_argument("--target")
    le.add_argument("--rename")
    le.set_defaults(fn=m.link_edit)
    lu = lk.add_parser("use", help="activate a link (remounts if mounted)")
    lu.add_argument("name")
    lu.add_argument("--no-remount", action="store_true")
    lu.set_defaults(fn=m.link_use)
    lr = lk.add_parser("remove")
    lr.add_argument("name")
    lr.set_defaults(fn=m.link_remove)

    mo = cmd("mount", m.mount, "mount the active link")
    mo.add_argument("--foreground", action="store_true", help=argparse.SUPPRESS)
    mo.add_argument("--allow-other", action="store_true", help="let other users (Plex) read the mount")
    mo.add_argument("--timeout", type=int, default=60)
    cmd("unmount", m.unmount, "unmount the active link")
    cmd("remount", m.remount, "unmount + mount (applies new settings)").add_argument("--timeout", type=int, default=60)
    cmd("streams", m.streams, "what Plex is playing and how far ahead the cache is")

    px = cmd("plex", m.plex, "Plex: start/stop/restart, libraries, scan, refresh, tune, add/edit/remove, "
                             "open, trash")
    px.add_argument("action", choices=["start", "stop", "restart", "libraries", "scan", "refresh", "tune", "convert",
                                       "artwork", "hidden", "add", "edit", "remove", "open", "trash", "protect-trash"])
    px.add_argument("--start", action="store_true",
                    help="artwork: download every missing poster/background (runs in the background)")
    px.add_argument("--stop", action="store_true", help="artwork: stop the download")
    px.add_argument("--shrink", action="store_true",
                    help="artwork: compress the pictures already on disk to the size Plex shows them")
    px.add_argument("--clean", action="store_true",
                    help="artwork: show the garbage on the artwork disk (pictures no item uses, folders of "
                         "removed items); with --yes remove it")
    px.add_argument("--run", action="store_true", help=argparse.SUPPRESS)   # the background worker
    px.add_argument("--metadata", action="store_true",
                    help="refresh: re-fetch ALL metadata/artwork (resumed automatically after restarts)")
    px.add_argument("--pause", action="store_true",
                    help="refresh: stop the running refresh now, continue it in plex_heavy_hours")
    px.add_argument("--cancel", action="store_true", help="refresh: stop it and forget it")
    px.add_argument("--apply", action="store_true", help="tune: write the network-friendly settings")
    px.add_argument("args", nargs="*")
    px.add_argument("--name")
    px.add_argument("--add", action="append")
    px.add_argument("--remove", action="append")
    px.add_argument("--force", action="store_true", help="scan even if the mount looks unhealthy")
    px.add_argument("--yes", action="store_true")

    lo = cmd("local", m.local, "local folders for Plex (phone storage, disks): list, show, add, attach")
    lo.add_argument("action", nargs="?", default="list", choices=["list", "show", "add", "attach"])
    lo.add_argument("args", nargs="*")

    ca = cmd("cache", m.cache, "rclone cache: size limit and how long files stay")
    ca.add_argument("--size", help="max cache size, e.g. 500M, 20G, 1T")
    ca.add_argument("--age", help="delete files unused this long, e.g. 12h, 3d, 2w")
    ca.add_argument("--mode", choices=["off", "minimal", "writes", "full"])

    se = cmd("settings", m.settings, "show/set settings, cache presets")
    se.add_argument("action", choices=["show", "set", "presets", "preset"])
    se.add_argument("args", nargs="*")
    ql = cmd("quicklinks", m.quicklinks, "shortcut links")
    ql.add_argument("action", choices=["list", "add", "remove"])
    ql.add_argument("args", nargs="*")
    ql.add_argument("--icon")

    lg = cmd("logs", m.logs, "rclone / plex / events log")
    lg.add_argument("source", nargs="?", default="events", choices=["rclone", "plex", "events"])
    lg.add_argument("-n", "--lines", type=int, default=40)
    lg.add_argument("-f", "--follow", action="store_true")
    lg.add_argument("--level", choices=["all", "warn", "error"], default="all")
    lg.add_argument("--grep")

    sc = cmd("schedule", m.schedule, "restart the mount/Plex on a timetable: daily or weekly, at set times")
    sc.add_argument("action", nargs="?", default="show", choices=["show", "set", "off"])
    sc.add_argument("args", nargs="*", help="daily 06:00 | weekly sun,wed 04:30 (several times: 06:00,18:00)")
    sc.add_argument("--what", choices=["all", "plex", "mount"], help="what to restart (default: all = mount + Plex)")
    sc.add_argument("--wait", choices=["0", "30", "60", "120", "240"],
                    help="minutes to wait while someone watches, then skip (0 = restart anyway)")

    w = cmd("watch", m.watch, "auto-heal + Plex watchdog + trash guard (foreground)")
    w.add_argument("--mount", action="store_true", help="mount at start if not mounted")
    w.add_argument("--allow-other", action="store_true")
    w.add_argument("--plex", action="store_true", help="start Plex once the mount is healthy (no-systemd setups)")
    sv = cmd("service", m.service, "systemd --user service running `lanflix watch --mount`")
    sv.add_argument("action", choices=["install", "uninstall", "status"])
    sv.add_argument("--enable", action="store_true")
    sv.add_argument("--allow-other", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        return int(a.fn(a) or 0)
    except KeyboardInterrupt:
        print()
        return 130


if __name__ == "__main__":
    sys.exit(main())
