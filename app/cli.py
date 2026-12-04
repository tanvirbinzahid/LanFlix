"""LANflix command-line interface (Linux; also runs on Windows for the
server/link/Plex commands).

    lanflix doctor                      check rclone, FUSE, Plex, config
    lanflix status [--json]             mount + Plex at a glance
    lanflix server list|add ...         HTTP (h5ai) or FTP servers as rclone remotes
    lanflix link list|add|use|remove    which remote mounts to which folder
    lanflix mount [--foreground]        mount the active link
    lanflix unmount [--lazy]
    lanflix plex libraries|scan|protect-trash
    lanflix service install|uninstall   systemd --user unit that keeps the mount up

Standard library only (no Qt). Shares app/links.py, app/remotes.py,
app/rclone.py and app/plexm.py with the Windows dashboard, so validation and
safety rules are identical on both platforms. State lives in
~/.config/lanflix (override with $LANFLIX_HOME).
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, links, remotes
from .config import DATA_DIR, ROOT
from .util import CREATE_NO_WINDOW, count_dir_entries

IS_TTY = sys.stdout.isatty()
OK, BAD, WARN = (
    ("\033[32m✓\033[0m", "\033[31m✗\033[0m", "\033[33m!\033[0m")
    if IS_TTY
    else ("[ok]", "[!!]", "[--]")
)
UNIT_NAME = "lanflix-mount.service"


def _out(sym: str, msg: str) -> None:
    print(f"  {sym} {msg}")


def _fusermount() -> str | None:
    return shutil.which("fusermount3") or shutil.which("fusermount")


def _active() -> dict:
    return links.active()


def _mounted(target: str) -> bool:
    return os.path.ismount(target)


def _entries(target: str) -> int:
    return count_dir_entries(Path(target), timeout=5.0)


def _rclone_ok() -> tuple[str, str]:
    from .rclone import RcloneManager, detect_rclone

    exe = detect_rclone()
    ver = RcloneManager.version() if Path(exe).exists() or shutil.which(exe) else "unknown"
    return exe, ver


# ── doctor ──────────────────────────────────────────────────────────────
def cmd_doctor(_a) -> int:
    problems = 0
    print(f"LANflix {__version__} doctor  (config: {DATA_DIR})")
    v = sys.version_info
    if v >= (3, 10):
        _out(OK, f"Python {v.major}.{v.minor}")
    else:
        _out(BAD, f"Python {v.major}.{v.minor} - need 3.10+")
        problems += 1

    exe, ver = _rclone_ok()
    if ver != "unknown":
        _out(OK, f"{ver} ({exe})")
    else:
        _out(
            BAD,
            "rclone not found - install it: sudo apt install rclone  (or https://rclone.org/install/)",
        )
        problems += 1

    if os.name != "nt":
        if os.path.exists("/dev/fuse") and _fusermount():
            _out(OK, f"FUSE available ({_fusermount()})")
        else:
            _out(BAD, "FUSE missing - sudo apt install fuse3")
            problems += 1
        try:
            allow = any(
                ln.strip() == "user_allow_other"
                for ln in Path("/etc/fuse.conf").read_text().splitlines()
            )
        except OSError:
            allow = False
        if allow:
            _out(
                OK,
                "user_allow_other is enabled (use --allow-other so the 'plex' user can read the mount)",
            )
        else:
            _out(
                WARN,
                "user_allow_other is off in /etc/fuse.conf - Plex (runs as user 'plex') "
                "will not see the mount. Fix: echo user_allow_other | sudo tee -a /etc/fuse.conf",
            )

    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        _out(OK, f"config folder writable: {DATA_DIR}")
    except OSError as e:
        _out(BAD, f"cannot create {DATA_DIR}: {e}")
        problems += 1

    act = _active()
    why = links.protected_reason(act["target"])
    if why:
        _out(BAD, f"active link '{act['name']}' target is not allowed: {why}")
        problems += 1
    else:
        _out(OK, f"active link '{act['name']}': {act['remote']} -> {act['target']}")
    if act["remote"].split(":")[0] not in _remote_names():
        _out(
            WARN,
            f"remote '{act['remote']}' is not configured - add it with: lanflix server add ...",
        )

    from .plexm import PlexManager, plex_base_url, _read_token

    if PlexManager.reachable():
        _out(OK, f"Plex reachable at {plex_base_url()}")
        if not _read_token():
            _out(WARN, "no Plex token found - set LANFLIX_PLEX_TOKEN for library commands")
    else:
        _out(
            WARN,
            f"Plex not reachable at {plex_base_url()} (install Plex Media Server, "
            "or set plex_base_url)",
        )

    if os.name != "nt" and shutil.which("systemctl"):
        r = subprocess.run(
            ["systemctl", "--user", "is-system-running"], capture_output=True, text=True, timeout=10
        )
        state = (r.stdout or "").strip() or "unavailable"
        _out(
            OK if state in ("running", "degraded") else WARN,
            f"systemd --user: {state}"
            + ("" if state in ("running", "degraded") else " (lanflix service needs it)"),
        )
    print("\n" + ("All good." if problems == 0 else f"{problems} problem(s) found."))
    return 0 if problems == 0 else 1


def _remote_names() -> list[str]:
    from .rclone import RcloneManager

    return RcloneManager.list_remotes()


# ── status ──────────────────────────────────────────────────────────────
def _status() -> dict:
    from .plexm import PlexManager
    from .rclone import RcloneManager

    act = _active()
    t = act["target"]
    mounted = _mounted(t)
    n = _entries(t) if mounted else 0
    st = {
        "link": act,
        "mounted": mounted,
        "entries": n,
        "healthy": mounted and n > 0,
        "rclone_pids": [p["pid"] for p in RcloneManager.processes()],
        "plex": {"reachable": PlexManager.reachable()},
    }
    if st["plex"]["reachable"]:
        libs = PlexManager.libraries()
        st["plex"]["libraries"] = [
            {
                "key": lb["key"],
                "title": lb["title"],
                "count": lb.get("count"),
                "missing_paths": [p for p in lb.get("paths", []) if not os.path.isdir(p)],
            }
            for lb in libs
        ]
    return st


def cmd_status(a) -> int:
    st = _status()
    if a.json:
        print(json.dumps(st, indent=2))
        return 0 if st["healthy"] else 1
    lk = st["link"]
    print(f"Link    {lk['name']}: {lk['remote']} -> {lk['target']}")
    if st["healthy"]:
        _out(OK, f"mounted, {st['entries']} top-level folders")
    elif st["mounted"]:
        _out(WARN, "mounted but empty or not answering")
    else:
        _out(BAD, "not mounted  (lanflix mount)")
    _out(
        OK if st["rclone_pids"] else WARN,
        f"rclone processes: {', '.join(map(str, st['rclone_pids'])) or 'none'}",
    )
    p = st["plex"]
    if not p["reachable"]:
        _out(WARN, "Plex not reachable")
        return 0 if st["healthy"] else 1
    _out(OK, f"Plex up, {len(p.get('libraries', []))} libraries")
    for lb in p.get("libraries", []):
        cnt = "?" if lb["count"] is None else lb["count"]
        miss = f"  {WARN} missing: {', '.join(lb['missing_paths'])}" if lb["missing_paths"] else ""
        print(f"      {lb['title']:<28} {cnt:>7} items{miss}")
    return 0 if st["healthy"] else 1


# ── servers ─────────────────────────────────────────────────────────────
def cmd_server_list(_a) -> int:
    from .rclone import remote_info

    rows = remote_info()
    if not rows:
        print("No servers yet. Add one: lanflix server add http NAME URL")
        return 0
    for r in rows:
        print(f"  {r['name']:<20} {r.get('type', ''):<7} {r.get('url') or r.get('host') or ''}")
    return 0


def cmd_server_add(a) -> int:
    spec = {"name": a.name, "kind": a.kind, "address": a.address}
    if a.kind == "ftp":
        spec.update(port=a.port or "", tls=a.tls)
        if a.user:
            spec["user"] = a.user
            spec["password"] = (
                sys.stdin.readline().rstrip("\n")
                if a.password_stdin
                else getpass.getpass(f"FTP password for {a.user}: ")
            )
    print("Testing the connection...")
    r = remotes.add_server(spec)
    print(("  " + OK + " " if r["ok"] else "  " + BAD + " ") + r["msg"])
    if r["ok"]:
        print(f"\nNext: lanflix link add {a.name} {r['remote']} ~/media-mount/{a.name}")
    return 0 if r["ok"] else 1


# ── links ───────────────────────────────────────────────────────────────
def cmd_link_list(_a) -> int:
    d = links.load_links()
    for lk in d["links"]:
        mark = "*" if lk["name"] == d["active"] else " "
        print(f" {mark} {lk['name']:<20} {lk['remote']:<28} -> {lk['target']}")
    if not links.LINKS_FILE.exists():
        print("   (default link - nothing saved yet)")
    return 0


def _save(active: str, entries: list[dict]) -> int:
    r = links.save_registry(active, entries)
    print(("  " + OK + " " if r["ok"] else "  " + BAD + " ") + r["msg"])
    return 0 if r["ok"] else 1


def cmd_link_add(a) -> int:
    d = links.load_links()
    target = os.path.abspath(os.path.expanduser(a.target))
    if any(lk["name"] == a.name for lk in d["links"]):
        print(f"  {BAD} a link named '{a.name}' exists")
        return 1
    keep = d["links"] if links.LINKS_FILE.exists() else []  # don't persist the seed
    entries = keep + [{"name": a.name, "remote": a.remote, "target": target}]
    active = a.name if (a.activate or not keep) else d["active"]
    return _save(active, entries)


def cmd_link_use(a) -> int:
    d = links.load_links()
    if not any(lk["name"] == a.name for lk in d["links"]):
        print(f"  {BAD} no link named '{a.name}'")
        return 1
    rc = _save(a.name, d["links"])
    if rc == 0 and any(_mounted(lk["target"]) for lk in d["links"]):
        print("  Remount to apply: lanflix unmount && lanflix mount")
    return rc


def cmd_link_remove(a) -> int:
    d = links.load_links()
    if a.name == d["active"]:
        print(f"  {BAD} '{a.name}' is the active link - 'lanflix link use' another first")
        return 1
    rest = [lk for lk in d["links"] if lk["name"] != a.name]
    if len(rest) == len(d["links"]):
        print(f"  {BAD} no link named '{a.name}'")
        return 1
    return _save(d["active"], rest)


# ── mount ───────────────────────────────────────────────────────────────
def _mount_args(allow_other: bool) -> list[str]:
    from .rclone import build_mount_args

    args = build_mount_args()
    if allow_other:
        args.append("--allow-other")
    return args


def cmd_mount(a) -> int:
    act = _active()
    t = act["target"]
    why = links.protected_reason(t)
    if why:
        print(f"  {BAD} refusing to mount: {why}")
        return 1
    if _mounted(t):
        print(f"  {OK} already mounted at {t}")
        return 0
    if os.path.isdir(t) and os.listdir(t):
        # rclone would mount OVER the files and hide them; never do that.
        print(f"  {BAD} {t} already contains files - point the link at an empty folder")
        return 1
    os.makedirs(t, exist_ok=True)  # FUSE needs an existing, empty dir
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    args = _mount_args(a.allow_other)
    if a.foreground:  # for systemd (Type=notify): become rclone
        os.execvp(args[0], args)
    p = subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=(os.name != "nt"),
        creationflags=CREATE_NO_WINDOW,
    )
    for waited in range(a.timeout):
        time.sleep(1)
        if p.poll() is not None:
            print(f"  {BAD} rclone exited ({p.returncode}) - see {DATA_DIR / 'rclone-mount.log'}")
            return 1
        if _mounted(t) and _entries(t) > 0:
            print(f"  {OK} mounted {act['remote']} at {t} in {waited + 1}s (rclone pid {p.pid})")
            return 0
    print(f"  {WARN} not ready after {a.timeout}s; rclone pid {p.pid} still running")
    return 1


def cmd_unmount(a) -> int:
    t = _active()["target"]
    if not _mounted(t):
        print(f"  {OK} {t} is not mounted")
        return 0
    fm = _fusermount()
    cmd = [fm, "-u"] + (["-z"] if a.lazy else []) + [t] if fm else ["umount", t]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        print(f"  {BAD} {(r.stderr or '').strip()}  (busy? close programs using it, or --lazy)")
        return 1
    for _ in range(15):  # wait for the mount AND its rclone process to go away
        if not _mounted(t) and not _mount_pids(t):
            break
        time.sleep(1)
    left = _mount_pids(t)
    print(f"  {OK} unmounted {t}" + (f" (rclone {left} still exiting)" if left else ""))
    return 0


def _mount_pids(target: str) -> list[int]:
    """rclone processes whose command line mounts *target* (Linux /proc)."""
    if os.name == "nt":
        return []
    out = []
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                with open(f"/proc/{d}/cmdline", "rb") as f:
                    argv = f.read().split(b"\0")
            except OSError:
                continue
            if (
                argv
                and argv[0].endswith(b"rclone")
                and b"mount" in argv
                and target.encode() in argv
            ):
                out.append(int(d))
    return out


# ── plex ────────────────────────────────────────────────────────────────
def cmd_plex(a) -> int:
    from .plexm import PlexManager

    if a.action == "libraries":
        libs = PlexManager.libraries()
        if not libs:
            print("  no libraries (or Plex not reachable / no token)")
            return 1
        for lb in libs:
            cnt = "?" if lb.get("count") is None else lb["count"]
            print(
                f"  {lb['key']:>3}  {lb['title']:<28} {lb['type']:<6} {cnt:>7}  "
                + ", ".join(lb.get("paths", []))
            )
        return 0
    if a.action == "scan":
        if a.key:
            r = PlexManager.scan_library(a.key)
        else:
            r = PlexManager.scan_all()
    else:  # protect-trash
        r = PlexManager.protect_trash()
    r = r if isinstance(r, dict) else {"ok": bool(r), "msg": str(r)}
    print(("  " + OK + " " if r.get("ok") else "  " + BAD + " ") + str(r.get("msg", "")))
    return 0 if r.get("ok") else 1


# ── systemd service ─────────────────────────────────────────────────────
def _unit_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "systemd" / "user" / UNIT_NAME


def unit_text(allow_other: bool) -> str:
    launcher = ROOT / "lanflix"
    mount = f"{sys.executable} {launcher} mount --foreground" + (
        " --allow-other" if allow_other else ""
    )
    return f"""[Unit]
Description=LANflix media mount (rclone)
Documentation=https://github.com/tanvirbinzahid/LanFlix
Wants=network-online.target
After=network-online.target

[Service]
Type=notify
Environment=LANFLIX_HOME={DATA_DIR}
ExecStart={mount}
ExecStop={sys.executable} {launcher} unmount --lazy
Restart=on-failure
RestartSec=15
TimeoutStartSec=120

[Install]
WantedBy=default.target
"""


def cmd_service(a) -> int:
    if os.name == "nt":
        print("  The service is Linux-only; on Windows the installer handles autostart.")
        return 1
    path = _unit_path()
    sc = ["systemctl", "--user"]
    if a.action == "install":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(unit_text(a.allow_other))
        print(f"  {OK} wrote {path}")
        if a.enable:
            for c in (sc + ["daemon-reload"], sc + ["enable", "--now", UNIT_NAME]):
                r = subprocess.run(c, capture_output=True, text=True, timeout=120)
                if r.returncode != 0:
                    print(f"  {BAD} {' '.join(c)}: {(r.stderr or '').strip()}")
                    return 1
            print(f"  {OK} enabled and started {UNIT_NAME}")
        else:
            print(
                f"  Start it: systemctl --user daemon-reload && systemctl --user enable --now {UNIT_NAME}"
            )
        print("  Mount at boot without logging in: sudo loginctl enable-linger $USER")
        return 0
    subprocess.run(sc + ["disable", "--now", UNIT_NAME], capture_output=True, timeout=60)
    if path.exists():
        path.unlink()
    subprocess.run(sc + ["daemon-reload"], capture_output=True, timeout=60)
    print(f"  {OK} removed {UNIT_NAME}")
    return 0


# ── argument parsing ────────────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="lanflix", description="Turn your local ISP server into your own Plex library."
    )
    p.add_argument("--version", action="version", version=f"LANflix {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="check rclone, FUSE, Plex and config").set_defaults(fn=cmd_doctor)
    s = sub.add_parser("status", help="mount and Plex status")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_status)

    srv = sub.add_parser("server", help="media servers (rclone remotes)").add_subparsers(
        dest="sub", required=True
    )
    srv.add_parser("list").set_defaults(fn=cmd_server_list)
    add = srv.add_parser("add", help="add an HTTP (h5ai) or FTP server")
    add.add_argument("kind", choices=["http", "ftp"])
    add.add_argument("name", help="e.g. DhakaFlix14")
    add.add_argument(
        "address", help="http://172.16.50.14/DHAKA-FLIX-14/  or  ftp://10.16.100.244/Movies"
    )
    add.add_argument("--port", type=int)
    add.add_argument("--user", help="FTP username (default: anonymous); password is prompted")
    add.add_argument(
        "--password-stdin", action="store_true", help="read the FTP password from stdin"
    )
    add.add_argument("--tls", action="store_true", help="explicit FTPS")
    add.set_defaults(fn=cmd_server_add)

    lk = sub.add_parser("link", help="which remote mounts to which folder").add_subparsers(
        dest="sub", required=True
    )
    lk.add_parser("list").set_defaults(fn=cmd_link_list)
    la = lk.add_parser("add")
    la.add_argument("name")
    la.add_argument("remote")
    la.add_argument("target")
    la.add_argument("--activate", action="store_true", help="make it the active link")
    la.set_defaults(fn=cmd_link_add)
    lu = lk.add_parser("use")
    lu.add_argument("name")
    lu.set_defaults(fn=cmd_link_use)
    lr = lk.add_parser("remove")
    lr.add_argument("name")
    lr.set_defaults(fn=cmd_link_remove)

    m = sub.add_parser("mount", help="mount the active link")
    m.add_argument(
        "--foreground", action="store_true", help="run rclone in the foreground (systemd)"
    )
    m.add_argument(
        "--allow-other", action="store_true", help="let other users (Plex) read the mount"
    )
    m.add_argument("--timeout", type=int, default=60)
    m.set_defaults(fn=cmd_mount)
    u = sub.add_parser("unmount", help="unmount the active link")
    u.add_argument("--lazy", action="store_true")
    u.set_defaults(fn=cmd_unmount)

    px = sub.add_parser("plex", help="Plex libraries")
    px.add_argument("action", choices=["libraries", "scan", "protect-trash"])
    px.add_argument("key", nargs="?", help="library key for scan (default: all)")
    px.set_defaults(fn=cmd_plex)

    sv = sub.add_parser("service", help="systemd --user unit that keeps the mount up")
    sv.add_argument("action", choices=["install", "uninstall"])
    sv.add_argument("--enable", action="store_true", help="also enable and start it now")
    sv.add_argument("--allow-other", action="store_true")
    sv.set_defaults(fn=cmd_service)
    return p


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        return int(a.fn(a) or 0)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
