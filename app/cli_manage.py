"""CLI commands that mirror the Windows dashboard pages.

Every action goes through the same managers as the GUI (RcloneManager,
PlexManager, links, remotes, config), so validation and safety rules match.
"""
from __future__ import annotations

import getpass
import os
import subprocess
import sys
import time
from pathlib import Path

from . import config, links, remotes
from .config import DATA_DIR, ROOT
from .term import BAD, OK, WARN, c, out, result, table


def _mounted(path) -> bool:
    """Mount point check that also sees a dead FUSE mount (Linux)."""
    if os.name == "nt":
        return os.path.ismount(str(path))
    from .posix import is_mounted
    return is_mounted(path)


# ── servers (Links page: REMOTE SOURCES) ────────────────────────────────
def server_list(_a) -> int:
    from .rclone import RcloneManager, remote_info
    rows = remote_info()
    if not rows:
        print("  No servers yet. Add one:  lanflix server add http NAME URL")
        return 0
    live = {m["remote"].split(":")[0] for m in RcloneManager.live_mounts()}
    table([[r["name"], r.get("type", ""), r.get("url") or r.get("host") or "",
            c("● mounted", "ok") if r["name"] in live else ""] for r in rows],
          ["NAME", "TYPE", "ENDPOINT", ""])
    return 0


def server_add(a) -> int:
    spec = {"name": a.name, "kind": a.kind, "address": a.address}
    if a.kind == "ftp":
        spec.update(port=a.port or "", tls=a.tls)
        if a.user:
            spec["user"] = a.user
            spec["password"] = (sys.stdin.readline().rstrip("\n") if a.password_stdin
                                else getpass.getpass(f"FTP password for {a.user}: "))
    print("  Testing the connection…")
    r = remotes.add_server(spec)
    rc = result(r)
    if rc == 0:
        print(c(f"\n  Next: lanflix link add {a.name} {r['remote']} ~/media-mount/{a.name}", "dim"))
    return rc


# ── mount links (Links page) ────────────────────────────────────────────
def link_list(_a) -> int:
    from .rclone import RcloneManager
    d = links.load_links()
    live = {(m["remote"], os.path.normpath(m["target"])) for m in RcloneManager.live_mounts()}
    rows = []
    for lk in d["links"]:
        on = (lk["remote"], os.path.normpath(lk["target"])) in live
        rows.append([c("★", "accent") if lk["name"] == d["active"] else " ", lk["name"],
                     lk["remote"], lk["target"], c("● mounted", "ok") if on else ""])
    table(rows, ["", "NAME", "REMOTE", "FOLDER", ""])
    if not links.LINKS_FILE.exists():
        print(c("  (default link — nothing saved yet)", "dim"))
    return 0


def _save(active: str, entries: list[dict]) -> int:
    return result(links.save_registry(active, entries))


def _saved_links() -> list[dict]:
    return links.load_links()["links"] if links.LINKS_FILE.exists() else []


def link_add(a) -> int:
    d = links.load_links()
    target = os.path.abspath(os.path.expanduser(a.target))
    keep = _saved_links()                       # never persist the in-memory seed
    if any(lk["name"] == a.name for lk in keep):
        out(BAD, f"a link named '{a.name}' exists")
        return 1
    entries = keep + [{"name": a.name, "remote": a.remote, "target": target}]
    return _save(a.name if (a.activate or not keep) else d["active"], entries)


def link_edit(a) -> int:
    d = links.load_links()
    ents = [dict(lk) for lk in d["links"]]
    hit = next((lk for lk in ents if lk["name"] == a.name), None)
    if not hit:
        out(BAD, f"no link named '{a.name}'")
        return 1
    if a.remote:
        hit["remote"] = a.remote
    if a.target:
        hit["target"] = os.path.abspath(os.path.expanduser(a.target))
    active = d["active"]
    if a.rename:
        if active == hit["name"]:
            active = a.rename                   # renaming the active link keeps it active
        hit["name"] = a.rename
    return _save(active, ents)


def link_use(a) -> int:
    """Activate a link; with --remount (default when something is mounted)
    remount onto it, exactly like ACTIVATE in the GUI."""
    from .rclone import RcloneManager
    d = links.load_links()
    if not any(lk["name"] == a.name for lk in d["links"]):
        out(BAD, f"no link named '{a.name}'")
        return 1
    if _save(a.name, d["links"]) != 0:
        return 1
    if a.no_remount or not RcloneManager.is_running():
        return 0
    print("  Remounting onto the new link…")
    return result(RcloneManager.restart())


def link_remove(a) -> int:
    d = links.load_links()
    if a.name == d["active"]:
        out(BAD, f"'{a.name}' is the active link — 'lanflix link use' another first")
        return 1
    rest = [lk for lk in d["links"] if lk["name"] != a.name]
    if len(rest) == len(d["links"]):
        out(BAD, f"no link named '{a.name}'")
        return 1
    return _save(d["active"], rest)


# ── mount (Overview: RCLONE / MOUNT stages) ─────────────────────────────
def mount(a) -> int:
    from .rclone import RcloneManager, build_mount_args, current_mount
    t = current_mount()
    why = links.protected_reason(str(t))
    if why:
        out(BAD, f"refusing to mount: {why}")
        return 1
    if a.foreground:                            # systemd: become rclone (Type=notify)
        if RcloneManager.mount_healthy():
            out(OK, f"already mounted at {t}")
            return 0
        refused = RcloneManager._clear_stale_mountpoint()   # dead mount / files present
        if refused:
            out(BAD, refused)
            return 1
        t.mkdir(parents=True, exist_ok=True)
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        args = build_mount_args() + (["--allow-other"] if a.allow_other else [])
        os.execvp(args[0], args)
    if a.allow_other:
        os.environ["LANFLIX_ALLOW_OTHER"] = "1"
    print(f"  Mounting {links.active()['remote']} at {t}…")
    return result(RcloneManager.start(timeout=a.timeout))


def unmount(_a) -> int:
    from .rclone import RcloneManager, current_mount
    t = current_mount()
    if not RcloneManager.mount_processes() and not _mounted(t):
        out(OK, f"{t} is not mounted")
        return 0
    RcloneManager.stop()
    if _mounted(t) or RcloneManager.mount_processes():
        out(BAD, f"{t} is still mounted (busy? close programs using it)")
        return 1
    out(OK, f"unmounted {t}")
    return 0


def remount(a) -> int:
    from .rclone import RcloneManager
    print("  Remounting…")
    return result(RcloneManager.restart(timeout=a.timeout))


# ── Plex (Overview: PLEX stage + Libraries page) ────────────────────────
def plex(a) -> int:
    from .plexm import PlexManager, plex_base_url
    act = a.action
    if act in ("start", "stop", "restart"):
        print(f"  Plex {act}…")
        return result(getattr(PlexManager, act)())
    if act == "libraries":
        libs = PlexManager.libraries()
        if not libs:
            out(BAD, "no libraries (Plex not reachable, or no token: set LANFLIX_PLEX_TOKEN)")
            return 1
        rows = []
        for lb in libs:
            miss = [p for p in lb.get("paths", []) if not os.path.isdir(p)]
            cnt = "—" if lb.get("count") is None else f"{int(lb['count']):,}"
            rows.append([lb["key"], lb["title"], lb["type"], cnt,
                         c(f"⚠ {len(miss)} missing", "warn") if miss else c("✓", "ok"),
                         ", ".join(lb.get("paths", []))[:60]])
        table(rows, ["KEY", "TITLE", "TYPE", "ITEMS", "FOLDERS", "PATHS"])
        return 0
    if act == "scan":
        return result(PlexManager.scan_library(a.args[0], force=a.force) if a.args
                      else PlexManager.scan_all(force=a.force))
    if act == "add":                            # plex add NAME TYPE FOLDER [FOLDER...]
        if len(a.args) < 3:
            out(BAD, "usage: lanflix plex add NAME movie|show|artist|photo FOLDER [FOLDER…]")
            return 1
        return result(PlexManager.add_library(a.args[0], a.args[1], a.args[2:]))
    if act == "edit":                           # plex edit KEY [--name N] [--add F] [--remove F]
        if not a.args:
            out(BAD, "usage: lanflix plex edit KEY [--name N] [--add FOLDER] [--remove FOLDER]")
            return 1
        return result(PlexManager.update_library(a.args[0], name=a.name or None,
                                                 add_paths=a.add or [], remove_paths=a.remove or []))
    if act == "remove":
        if not a.args:
            out(BAD, "usage: lanflix plex remove KEY --yes")
            return 1
        if not a.yes:
            out(WARN, "this deletes the library section from Plex (not your files). Add --yes.")
            return 1
        return result(PlexManager.remove_library(a.args[0]))
    if act == "open":
        base = plex_base_url().rstrip("/")
        mid = PlexManager.machine_id()
        url = f"{base}/web/index.html#!/media/{mid}/{a.args[0]}" if (a.args and mid) else f"{base}/web"
        print(url)
        return 0
    if act == "trash":
        r = PlexManager.trash_risk()
        if not r["known"]:
            out(WARN, "could not read Plex preferences — state unknown")
            return 1
        out(BAD if r["auto_empty_trash"] else OK,
            "automatic trash emptying is ON (risky on a network mount) — fix: lanflix plex protect-trash"
            if r["auto_empty_trash"] else "automatic trash emptying is off (safe)")
        return 0
    return result(PlexManager.protect_trash())        # protect-trash


# ── settings (Settings page) ────────────────────────────────────────────
def _coerce(key: str, raw: str):
    d = config.DEFAULTS.get(key)
    if isinstance(d, bool):
        return raw.lower() in ("1", "true", "yes", "on")
    if isinstance(d, (int, float)) and not isinstance(d, bool):
        try:
            v = float(raw)
            return int(v) if isinstance(d, int) and v.is_integer() else v
        except ValueError:
            return raw
    return raw


def settings(a) -> int:
    s = config.load()
    if a.action == "show":
        preset = config.match_preset(s)
        rows = [[k, s.get(k)] for k in config.DEFAULTS if k != "links"]
        table(rows, ["KEY", "VALUE"])
        print(c(f"\n  preset: {preset or 'custom'}   file: {config.SETTINGS_FILE}", "dim"))
        return 0
    if a.action == "presets":
        cur = config.match_preset(s)
        for k, p in config.CACHE_PRESETS.items():
            mark = c("★", "accent") if k == cur else " "
            print(f"  {mark} {c(k, 'b'):<14} {p['label']} — {p['blurb']}  ({p['best_for']})")
        return 0
    if a.action == "preset":
        vals = config.preset_values(a.args[0]) if a.args else None
        if not vals:
            out(BAD, f"unknown preset; choose: {', '.join(config.CACHE_PRESETS)}")
            return 1
        config.save(vals)
        out(OK, f"preset '{a.args[0]}' applied — remount to use it: lanflix remount")
        return 0
    if len(a.args) != 2:                        # set KEY VALUE
        out(BAD, "usage: lanflix settings set KEY VALUE")
        return 1
    key, raw = a.args
    if key not in config.DEFAULTS or key == "links":
        out(BAD, f"unknown setting '{key}' (see: lanflix settings show)")
        return 1
    val = _coerce(key, raw)
    if not config._valid_value(key, val):
        allowed = config._VALUE_ENUMS.get(key) or config._RANGES.get(key)
        out(BAD, f"invalid value for {key}" + (f" (allowed: {sorted(allowed) if isinstance(allowed, set) else allowed})" if allowed else ""))
        return 1
    config.save({key: val})
    out(OK, f"{key} = {val}")
    return 0


# ── quick links (Libraries page shortcut tiles) ─────────────────────────
def quicklinks(a) -> int:
    cur = list(config.load().get("links") or [])
    if a.action == "list":
        table([[q.get("icon", ""), q.get("name", ""), q.get("url", "")] for q in cur], ["", "NAME", "URL"])
        return 0
    if a.action == "add":
        if len(a.args) != 2:
            out(BAD, "usage: lanflix quicklinks add NAME URL")
            return 1
        new = cur + [{"name": a.args[0], "url": a.args[1], "icon": a.icon or "🔗"}]
    else:
        new = [q for q in cur if q.get("name") != (a.args[0] if a.args else None)]
        if len(new) == len(cur):
            out(BAD, "no quick link with that name")
            return 1
    saved = config.save({"links": new}).get("links")
    return result({"ok": saved == new, "msg": "saved" if saved == new
                   else "rejected (max 24; URL must be http(s):// or an absolute folder)"})


# ── logs (Logs page) ────────────────────────────────────────────────────
def logs(a) -> int:
    from .engine import EVENTS_LOG
    from .plexm import PLEX_LOG
    from .rclone import RCLONE_LOG
    from .util import tail_lines
    path = {"rclone": RCLONE_LOG, "plex": PLEX_LOG, "events": EVENTS_LOG}[a.source]
    sev = {"all": (), "warn": ("warn", "notice", "error", "critical", "fatal", "fail"),
           "error": ("error", "critical", "fatal", "fail")}[a.level]

    def keep(ln: str) -> bool:
        low = ln.lower()
        return (not sev or any(s in low for s in sev)) and (not a.grep or a.grep.lower() in low)

    def show(ln: str):
        low = ln.lower()
        sty = ("bad" if any(s in low for s in ("error", "critical", "fatal", "failed"))
               else "warn" if any(s in low for s in ("warn", "notice")) else "")
        print(c(ln, sty) if sty else ln)

    if not Path(path).exists():
        out(WARN, f"no log yet: {path}")
        return 0
    for ln in [x for x in tail_lines(Path(path), max_bytes=262_144) if keep(x)][-a.lines:]:
        show(ln)
    if a.follow:
        with open(path, encoding="utf-8", errors="replace") as f:
            f.seek(0, 2)
            try:
                while True:
                    ln = f.readline()
                    if not ln:
                        time.sleep(0.5)
                        continue
                    if keep(ln):
                        show(ln.rstrip("\n"))
            except KeyboardInterrupt:
                pass
    return 0


# ── background watcher + systemd service ───────────────────────────────
def watch(a) -> int:
    """Headless engine: mount on start (if asked), then auto-heal, Plex
    watchdog and trash guard forever. What the systemd service runs."""
    from .engine import Engine
    from .rclone import RcloneManager
    eng = Engine(heal=True, on_event=print)
    eng.event(f"watch started (pid {os.getpid()})")
    if a.mount and not RcloneManager.mount_healthy():
        if a.allow_other:
            os.environ["LANFLIX_ALLOW_OTHER"] = "1"
        r = RcloneManager.start(timeout=120)
        eng.event(f"startup mount: {r.get('msg')}")
    if getattr(a, "plex", False):
        # Start Plex only once the mount answers (start() refuses otherwise),
        # so the library never sees empty folders.
        from .plexm import PlexManager
        for _ in range(60):
            if RcloneManager.mount_healthy():
                break
            time.sleep(2)
        if not PlexManager.reachable():
            r = PlexManager.start()
            eng.event(f"startup Plex: {r.get('msg')}")
    interval = float(config.load().get("poll_interval", 2.5))
    try:
        while True:
            st = eng.status()
            eng.tick(st)
            time.sleep(max(2.0, interval))
    except KeyboardInterrupt:
        eng.event("watch stopped")
        return 0


UNIT_NAME = "lanflix.service"


def _unit_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "systemd" / "user" / UNIT_NAME


def unit_text(allow_other: bool) -> str:
    launcher = ROOT / "lanflix"
    flag = " --allow-other" if allow_other else ""
    return f"""[Unit]
Description=LANflix: keep the media mount up and Plex safe
Documentation=https://github.com/tanvirbinzahid/LanFlix
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
Environment=LANFLIX_HOME={DATA_DIR}
Environment=PYTHONUNBUFFERED=1
ExecStart={sys.executable} {launcher} watch --mount{flag}
ExecStopPost={sys.executable} {launcher} unmount
Restart=on-failure
RestartSec=15

[Install]
WantedBy=default.target
"""


def service(a) -> int:
    if os.name == "nt":
        out(BAD, "the service is Linux-only; on Windows the installer handles autostart")
        return 1
    if not os.path.isdir("/run/systemd/system"):
        out(WARN, "no systemd here (chroot / container) — use the bundled supervisor instead:")
        print(c("    lanflix-svc start | stop | status | logs      (installed by install-linux.sh)", "accent"))
        return 1
    path = _unit_path()
    sc = ["systemctl", "--user"]
    if a.action == "status":
        r = subprocess.run(sc + ["status", "--no-pager", "-n", "5", UNIT_NAME],
                           capture_output=True, text=True, timeout=20)
        print(r.stdout or r.stderr)
        return r.returncode
    if a.action == "install":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(unit_text(a.allow_other))
        out(OK, f"wrote {path}")
        if a.enable:
            for cmd in (sc + ["daemon-reload"], sc + ["enable", "--now", UNIT_NAME]):
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
                if r.returncode != 0:
                    out(BAD, f"{' '.join(cmd)}: {(r.stderr or '').strip()}")
                    return 1
            out(OK, f"enabled and started {UNIT_NAME}")
        else:
            print(c(f"  Start it: systemctl --user daemon-reload && systemctl --user enable --now {UNIT_NAME}", "dim"))
        print(c("  Run at boot without logging in: sudo loginctl enable-linger $USER", "dim"))
        return 0
    subprocess.run(sc + ["disable", "--now", UNIT_NAME], capture_output=True, timeout=60)
    if path.exists():
        path.unlink()
    subprocess.run(sc + ["daemon-reload"], capture_output=True, timeout=60)
    out(OK, f"removed {UNIT_NAME}")
    return 0
