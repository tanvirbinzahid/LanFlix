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
    tree = remotes.source_tree(links.active_remote())
    inside = {r["name"] for r in tree["rows"]}
    table([[r["name"], r.get("type", ""), r.get("url") or r.get("host") or "",
            c("● mounted", "ok") if r["name"] in live else
            (c("in mount", "accent") if r["name"] in inside else "")] for r in rows],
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
        print(c("\n  Next: " + _next_step(a.name, r["remote"]), "dim"))
    return rc


def _next_step(name: str, remote: str) -> str:
    """After `server add`: a mount that merges servers (union/combine) wants
    the new one INSIDE it; a single-server mount wants a link of its own."""
    root = links.active_remote().split(":", 1)[0]
    try:
        kind = remotes.source_tree(root).get("type")
    except Exception:
        kind = ""
    if kind in remotes.GROUP_TYPES:
        return f"lanflix server include {name}   (adds it to the mounted {root}:, then remount)"
    return f"lanflix link add {name} {remote} ~/media-mount/{name}"


def server_edit(a) -> int:
    spec = {"address": a.address, "port": a.port or "", "tls": a.tls}
    if a.user:
        spec["user"] = a.user
        spec["password"] = (sys.stdin.readline().rstrip("\n") if a.password_stdin
                            else getpass.getpass(f"FTP password for {a.user} (empty = keep): "))
    print("  Testing the new address…")
    return result(remotes.edit_server(a.name, spec))


def server_remove(a) -> int:
    return result(remotes.remove_server(a.name))


def server_test(a) -> int:
    from .rclone import remote_info
    names = a.names or [r["name"] for r in remote_info() if r.get("type") in remotes.KINDS]
    bad = 0
    for n in names:
        r = remotes.check_server(n)
        bad += not r["ok"]
        out(OK if r["ok"] else BAD, f"{n}: {r['msg']}" + (f" ({r['ms']} ms)" if r.get("ms") is not None else ""))
    return 1 if bad else 0


def _group(a) -> str:
    return a.group or links.active_remote().split(":", 1)[0]


def server_include(a) -> int:
    return result(remotes.set_member(_group(a), a.name, True))


def server_exclude(a) -> int:
    return result(remotes.set_member(_group(a), a.name, False))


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
            out(BAD, "usage: lanflix plex add NAME movie|show|artist|photo FOLDER [FOLDER…]\n"
                     "       folders can be on the media mount or local (see: lanflix local)")
            return 1
        folders = _check_folders(a.args[2:])
        if folders is None:
            return 1
        return result(PlexManager.add_library(a.args[0], a.args[1], folders))
    if act == "edit":                           # plex edit KEY [--name N] [--add F] [--remove F]
        if not a.args:
            out(BAD, "usage: lanflix plex edit KEY [--name N] [--add FOLDER] [--remove FOLDER]")
            return 1
        adds = _check_folders(a.add or [])
        if adds is None:
            return 1
        return result(PlexManager.update_library(a.args[0], name=a.name or None,
                                                 add_paths=adds, remove_paths=a.remove or []))
    if act == "remove":
        if not a.args:
            out(BAD, "usage: lanflix plex remove KEY --yes")
            return 1
        if not a.yes:
            out(WARN, "this deletes the library section from Plex (not your files). Add --yes.")
            return 1
        return result(PlexManager.remove_library(a.args[0]))
    if act == "hidden":                         # films Plex marks as missing, by folder
        import collections

        from . import restore
        from .rclone import current_mount
        mount = str(current_mount()).rstrip("/")
        con = restore.open_db()
        n = collections.Counter("/".join(restore._short(f, mount).split("/")[:2])
                                for _, f in restore.hidden(con, mount))
        st = restore.load_state()
        out(WARN if n else OK, f"{sum(n.values()):,} files on the mount are marked missing in Plex"
            + (f" - bringing them back, now: {st['running']}" if st.get("running") else ""))
        if n:
            table([[f"{v:,}", k] for k, v in n.most_common(20)], ["HIDDEN", "FOLDER"])
            print(c("  the watcher rescans the folders whose files are back on the server (every 30 min; "
                    "lanflix settings set plex_restore on|off)", "dim"))
        return 0
    if act == "artwork":                        # plex artwork [--start|--stop]
        from . import artwork as art
        if getattr(a, "run", False):            # the background worker itself
            from . import plexhealth as ph
            st = art.load_state()
            if not st or st.get("done"):
                print("artwork: nothing to do")
                return 0
            tail = ph.LogTail()
            tail.read_new()                     # position at the end of Plex's log

            def busy() -> bool:                 # a stuck database or a Plex that barely answers
                return ph.count_write_blocked(tail.read_new()) > 0 or art.plex_slow()
            print(time.strftime("%Y-%m-%d %H:%M:%S"), "artwork: run starts -", art.summary(st), flush=True)
            st = art.Filler(st, log=lambda m: print(time.strftime("%Y-%m-%d %H:%M:%S"), m, flush=True),
                            busy=busy).run()
            print(time.strftime("%Y-%m-%d %H:%M:%S"), art.summary(st), flush=True)
            return 0
        if getattr(a, "stop", False):
            return result(art.stop())
        if getattr(a, "clean", False):
            yes = bool(getattr(a, "yes", False))
            con = art.open_db()
            t = art.clean_unused(con, art.pms_dir(), delete=yes,
                                 log=lambda m: print(time.strftime("%H:%M:%S"), m, flush=True))
            out(OK, f"{t['orphan_folders']:,} folders + {t['unused_files']:,} pictures, {t['bytes'] / 1e9:.1f} GB "
                    + ("removed" if yes else "can be removed - add --yes"))
            return 0
        if getattr(a, "start", False) or getattr(a, "shrink", False):
            if art.resumable():                 # continue the saved run: Plex needn't answer
                return result(art.start(None, reshrink=getattr(a, "shrink", False)))
            libs = PlexManager.libraries(refresh=True)
            libs = sorted((lb for lb in libs if lb.get("type") in ("movie", "show")),
                          key=lambda lb: int(lb.get("count") or 0))     # small libraries finish first
            secs = [(str(lb["key"]), lb.get("title") or str(lb["key"]), lb.get("type", "")) for lb in libs]
            if not secs:
                out(BAD, "no movie/TV libraries (Plex not reachable?)")
                return 1
            return result(art.start(secs, reshrink=getattr(a, "shrink", False)))
        st = art.load_state()
        print("  " + art.summary(st))
        if st and not st.get("done"):
            print(c(f"  worker: {'running (pid ' + str(st.get('pid')) + ')' if art.alive(st.get('pid')) else 'not running'}"
                    f"; log {art.LOG}", "dim"))
        return 0
    if act == "refresh":                        # plex refresh [KEY…] [--metadata|--pause|--cancel]
        from . import plexhealth as ph
        if a.pause or a.cancel:
            r = ph.cancel_refresh()
            m = ph.refresh_marker()
            if a.cancel:
                ph.save_refresh_marker(None)
            elif m:
                m.update(paused=True, quiet_since=None)
                ph.save_refresh_marker(m)
                print(c(f"  paused: continues {config.load().get('plex_heavy_hours', '1-7')}h when nobody "
                        "is watching (lanflix settings set plex_heavy_hours any|0-6|1-7|...)", "dim"))
            return result(r)
        libs = PlexManager.libraries(refresh=True)
        names = {str(lb["key"]): lb.get("title") or str(lb["key"]) for lb in libs}
        keys = a.args or [lb["key"] for lb in libs]
        if not keys:
            out(BAD, "no libraries (Plex not reachable?)")
            return 1
        if a.metadata:
            r = ph.start_metadata_refresh([str(k) for k in keys], names)
            if r["sections"]:
                print(c("  remembered: if Plex restarts before it finishes, `lanflix watch` starts it again",
                        "dim"))
            return result(r)
        return result(ph.issue_refresh([str(k) for k in keys], force=False))
    if act == "convert":                        # plex convert [on|off]
        from . import plexhealth as ph
        from .plexm import _request
        cur = ph.read_prefs({"TranscoderCanOnlyRemuxVideo"}).get("TranscoderCanOnlyRemuxVideo", {}).get("value")
        if not a.args:
            state = {"0": "on", "1": "OFF (only remux: unsupported files fail)"}.get(cur, "unknown")
            out(OK if cur == "0" else WARN, f"Plex video conversion: {state}")
            return 0
        want = {"on": "0", "off": "1"}.get(a.args[0])
        if want is None:
            out(BAD, "usage: lanflix plex convert [on|off]")
            return 2
        r = _request(f"/:/prefs?TranscoderCanOnlyRemuxVideo={want}", "PUT")
        ok = bool(r) and r.get("status") == 200
        return result({"ok": ok, "msg": f"video conversion {a.args[0]}" if ok else (r or {}).get("error", "no answer")})
    if act == "tune":                           # plex tune [--apply]
        return _plex_tune(apply=a.apply)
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


# ── folders for Plex libraries: on the media mount OR local ─────────────
def _plex_ids():
    """(uid, set of gids) of the plex user, or None (Windows / no plex user)."""
    if os.name == "nt":
        return None
    try:
        import pwd
        pw = pwd.getpwnam("plex")
    except (ImportError, KeyError):
        return None
    try:
        gids = set(os.getgrouplist("plex", pw.pw_gid))
    except OSError:
        gids = {pw.pw_gid}
    return pw.pw_uid, gids


def plex_can_read(path: str) -> bool | None:
    """Can the plex user list *path*? None when it can't be told (Windows, no
    plex user). Walks every parent: each needs x, the folder itself r+x."""
    ids = _plex_ids()
    if ids is None:
        return None
    uid, gids = ids
    if uid == 0:
        return True
    p = Path(path).resolve()
    chain = [*reversed(p.parents), p]
    for i, d in enumerate(chain):
        try:
            st = d.stat()
        except OSError:
            return False
        need = 0o5 if i == len(chain) - 1 else 0o1      # r+x on the folder, x on parents
        if st.st_uid == uid:
            bits = (st.st_mode >> 6) & 0o7
        elif st.st_gid in gids:
            bits = (st.st_mode >> 3) & 0o7
        else:
            bits = st.st_mode & 0o7
        if bits & need != need:
            return False
    return True


def check_folders(paths: list[str]) -> tuple[list[str] | None, str]:
    """Normalise library folders and refuse ones Plex could never read.
    Folders on the media mount are left to the mount guard (they may be
    briefly missing while it reconnects); local ones must exist now.
    Returns (folders, "") or (None, why). Prints nothing (dashboard + CLI)."""
    from .plexm import _on_media_mount
    good = []
    for raw in paths:
        p = str(raw).strip()
        if not p:
            continue
        if os.name != "nt":
            p = os.path.abspath(os.path.expanduser(p))
        if _on_media_mount(p):
            good.append(p)
            continue
        if not os.path.isdir(p):
            return None, f"folder not found: {p}"
        if plex_can_read(p) is False:
            return None, (f"the plex user cannot read {p} - fix: chmod o+rx on it (and o+x on its "
                          "parents), or add plex to the folder's group:  usermod -a -G <group> plex")
        good.append(p)
    return good, ""


def _check_folders(paths: list[str]) -> list[str] | None:
    good, why = check_folders(paths)
    if good is None:
        out(BAD, why)
        return None
    from .plexm import _on_media_mount
    for p in good:
        if not _on_media_mount(p):
            out(OK, f"local folder {p}")
    return good


def _folder_size(path: str, budget: float = 3.0) -> tuple[int, int, bool]:
    """(bytes, files, complete) — stops after *budget* seconds."""
    total = files = 0
    end = time.monotonic() + budget
    for root, _d, names in os.walk(path, onerror=lambda e: None):
        for n in names:
            try:
                st = os.lstat(os.path.join(root, n))
                blocks = getattr(st, "st_blocks", None)   # real disk use (sparse-safe)
                total += blocks * 512 if blocks is not None else st.st_size
                files += 1
            except OSError:
                pass
        if time.monotonic() > end:
            return total, files, False
    return total, files, True


def _local_roots() -> list[str]:
    """Likely local media folders: phone storage (Android), extra disks, home."""
    if os.name == "nt":
        import string
        return [f"{d}:\\" for d in string.ascii_uppercase if os.path.isdir(f"{d}:\\")]
    from .rclone import current_mount
    mnt = str(current_mount()).rstrip("/")
    roots = []
    for base in ("/mnt/phone", "/mnt", "/media", "/srv"):
        if not os.path.isdir(base):
            continue
        if base == "/mnt/phone":
            roots.append(base)
            continue
        for d in sorted(os.listdir(base)):
            full = os.path.join(base, d)
            if os.path.isdir(full) and full != mnt and full != "/mnt/phone":
                roots.append(full)
    return roots


def local(a) -> int:
    """lanflix local [list|show FOLDER|add NAME TYPE FOLDER…|attach KEY FOLDER…]"""
    act = a.action
    if act == "list":
        roots = _local_roots()
        if not roots:
            print("  No local storage found besides the media mount.")
            return 0
        rows = []
        for r in roots:
            try:
                kids = [k for k in sorted(os.listdir(r)) if not k.startswith(".")
                        and os.path.isdir(os.path.join(r, k))]
            except OSError:
                kids = []
            ok_ = plex_can_read(r)
            rows.append([r, {True: c("✓", "ok"), False: c("✗ no access", "bad"), None: "—"}[ok_],
                         ", ".join(kids[:6]) + (" …" if len(kids) > 6 else "")])
        table(rows, ["FOLDER", "PLEX CAN READ", "INSIDE"])
        print(c("\n  new library:   lanflix local add \"Phone Movies\" movie /mnt/phone/Movies"
                "\n  add to one:    lanflix local attach KEY /mnt/phone/Movies   (KEY from: lanflix plex libraries)",
                "dim"))
        return 0
    if act == "show":
        if not a.args:
            out(BAD, "usage: lanflix local show FOLDER")
            return 1
        p = os.path.abspath(os.path.expanduser(a.args[0]))
        if not os.path.isdir(p):
            out(BAD, f"folder not found: {p}")
            return 1
        size, n, done = _folder_size(p)
        readable = plex_can_read(p)
        out(OK if readable is not False else BAD,
            f"{p}: {n:,} files, {size / 1024 ** 3:.1f} GB{'' if done else '+ (still counting)'}"
            + {True: "  · plex can read", False: "  · plex CANNOT read", None: ""}[readable])
        return 0
    from .plexm import PlexManager
    if act == "add":                             # local add NAME TYPE FOLDER…
        if len(a.args) < 3:
            out(BAD, "usage: lanflix local add NAME movie|show|artist|photo FOLDER [FOLDER…]")
            return 1
        folders = _check_folders(a.args[2:])
        if not folders:
            return 1
        return result(PlexManager.add_library(a.args[0], a.args[1], folders))
    # attach KEY FOLDER…
    if len(a.args) < 2:
        out(BAD, "usage: lanflix local attach KEY FOLDER [FOLDER…]   (KEY from: lanflix plex libraries)")
        return 1
    folders = _check_folders(a.args[1:])
    if not folders:
        return 1
    return result(PlexManager.update_library(a.args[0], add_paths=folders))


# ── rclone cache: size limit + how long files stay ──────────────────────
def cache(a) -> int:
    s = config.load()
    changes = {}
    if a.size:
        v = config.normalize_cache_size(a.size)
        if not v:
            out(BAD, f"invalid size '{a.size}' — e.g. 500M, 20G, 1T  (range "
                     f"{config.CACHE_SIZE_RANGE[0]}–{config.CACHE_SIZE_RANGE[1]})")
            return 1
        changes["vfs_cache_max_size"] = v
    if a.age:
        v = config.normalize_cache_age(a.age)
        if not v:
            out(BAD, f"invalid age '{a.age}' — e.g. 12h, 3d, 2w  (range "
                     f"{config.CACHE_AGE_RANGE[0]}–{config.CACHE_AGE_RANGE[1]})")
            return 1
        changes["vfs_cache_max_age"] = v
    if a.mode:
        changes["vfs_cache_mode"] = a.mode
    if changes:
        s = config.save(changes)
        bad = [k for k, v in changes.items() if s.get(k) != v]
        if bad:
            out(BAD, f"could not save {', '.join(bad)} (settings file unreadable?)")
            return 1
        for k, v in changes.items():
            out(OK, f"{k} = {v}")
    from .rclone import CACHE_DIR
    used, _n, done = _folder_size(str(CACHE_DIR), budget=20.0) if CACHE_DIR.is_dir() else (0, 0, True)
    limit = config.parse_size(s.get("vfs_cache_max_size", ""))
    use = f"{used / 1024 ** 3:.1f} GB" + ("+" if not done else "")
    if limit:
        use += f" ({used / limit * 100:.0f}% of the limit)"
    rows = [["mode", s.get("vfs_cache_mode"), "off · minimal · writes · full (full keeps what was watched)"],
            ["max size", s.get("vfs_cache_max_size"), "oldest files are evicted above this"],
            ["max age", s.get("vfs_cache_max_age"), "files unused this long are deleted"],
            ["in use", use, str(CACHE_DIR)]]
    table(rows, ["CACHE", "VALUE", ""])
    if changes:
        if _mounted(_active_target()):
            print(c("  applies on the next mount — run: lanflix remount", "warn"))
    else:
        print(c("\n  change:  lanflix cache --size 20G --age 7d   [--mode full]", "dim"))
    return 0


def _active_target():
    from .rclone import current_mount
    return current_mount()


def _plex_tune(apply: bool) -> int:
    from . import plexhealth as ph
    s = config.load()
    hours = {"6h": 6, "12h": 12, "24h": 24}.get(str(s.get("plex_scan_interval", "12h")), 12)
    targets = ph.tuning_targets(hours * 3600)
    cur = ph.read_prefs(set(targets))
    if not cur:
        out(BAD, "could not read Plex preferences (Plex not reachable, or no token)")
        return 1
    plan = ph.tuning_plan(cur, targets)
    rows = [[k, str((cur.get(k) or {}).get("value", "—")), targets[k],
             c("change", "warn") if k in plan else c("✓", "ok")] for k in targets]
    table(rows, ["PLEX SETTING", "NOW", "NETWORK-FRIENDLY", ""])
    on_mount = ph.libraries_on_mount()
    print(c(f"\n  libraries on the media mount: {'yes' if on_mount else 'no'}   "
            f"auto-tuning by the watcher: {'on' if s.get('plex_tuning', True) else 'off'} "
            "(lanflix settings set plex_tuning false|true; plex_scan_interval 6h|12h|24h)", "dim"))
    mine = ph._tune_state()["user"]
    if mine:
        print(c("  kept as you set them in Plex (the watcher won't change these; --apply takes them back): "
                + ", ".join(f"{k}={v}" for k, v in mine.items()), "dim"))
    if not plan:
        out(OK, "Plex is already tuned for a network library")
        return 0
    if not apply:
        print(c("  apply now:  lanflix plex tune --apply", "accent"))
        return 0
    return result(ph.apply_tuning(targets, respect_user=False))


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
    if key == "vfs_cache_max_size":
        val = config.normalize_cache_size(raw) or raw
    elif key == "vfs_cache_max_age":
        val = config.normalize_cache_age(raw) or raw
    if not config._valid_value(key, val):
        allowed = (config._VALUE_ENUMS.get(key) or config._RANGES.get(key)
                   or {"vfs_cache_max_size": config.CACHE_SIZE_RANGE,
                       "vfs_cache_max_age": config.CACHE_AGE_RANGE}.get(key))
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


def streams(a) -> int:
    """What Plex is playing and how far ahead the cache is (from `lanflix watch`)."""
    from .prefetch import AHEAD_SECONDS, read_state
    s = config.load()
    st = read_state()
    ahead = str(s.get("prefetch_ahead", "5m"))
    mode = str(s.get("vfs_cache_mode"))
    print(c(f"  prefetch: {ahead} ahead, {s.get('read_streams', '4')} parallel streams per read, "
            f"read-ahead {s.get('read_ahead', '256M')}, cache mode {mode}", "dim"))
    if mode != "full" or not AHEAD_SECONDS.get(ahead):
        out(WARN, "play-aware prefetch is off (needs vfs_cache_mode full and prefetch_ahead not 'off')")
    if time.time() - float(st.get("t", 0)) > 30:
        out(WARN, "no fresh data - is `lanflix watch` / the service running?")
        return 1
    rows = st.get("streams", [])
    if not rows:
        print("  nothing playing")
        return 0
    for r in rows:
        lead = (r.get("cached_to") or 0) - r.get("pos", 0)
        need = r.get("need_bps") or 1
        sp = r.get("speed_bps")
        out(WARN if r.get("slow") else OK,
            f"{r['title']}: cached {lead / need / 60:.1f} min ahead ({lead >> 20} MB)"
            + (f", source {sp / 1e6:.2f} MB/s vs needed {need / 1e6:.2f} MB/s" if sp else "")
            + (" - source too slow" if r.get("slow") else ""))
    return 0


# ── background watcher + systemd service ───────────────────────────────
def watch(a) -> int:
    """Headless engine: mount on start (if asked), then auto-heal, Plex
    watchdog and trash guard forever. What the systemd service runs."""
    from .engine import Engine
    from .rclone import RcloneManager
    eng = Engine(heal=True, on_event=print, manage_plex=bool(getattr(a, "plex", False)), light=True)
    from . import services
    services.beat()
    eng.event(f"watch started (pid {os.getpid()})")
    if a.mount and not RcloneManager.mount_healthy() and not RcloneManager.stopped_by_user():
        if a.allow_other:
            os.environ["LANFLIX_ALLOW_OTHER"] = "1"
        r = RcloneManager.start(timeout=120)
        eng.event(f"startup mount: {r.get('msg')}")
    if getattr(a, "plex", False):
        # Start Plex only once the mount answers (start() refuses otherwise),
        # so the library never sees empty folders.
        from .plexm import PlexManager
        for _ in range(60):
            services.beat()                     # a slow start is not a hang
            if RcloneManager.mount_healthy():
                break
            time.sleep(2)
        if not PlexManager.reachable():
            r = PlexManager.start()
            eng.event(f"startup Plex: {r.get('msg')}")
    # Play-aware read-ahead into the rclone cache (own thread; idle unless
    # something plays and vfs_cache_mode is full). See prefetch.py.
    from .prefetch import Prefetcher
    Prefetcher(event=eng.event).start()
    interval = float(config.load().get("poll_interval", 2.5))
    try:
        return watch_loop(eng, max(2.0, interval))
    except KeyboardInterrupt:
        eng.event("watch stopped")
        return 0


WATCH_MAX_ERRORS = 30


def watch_loop(eng, interval: float, sleep=time.sleep, steps: int | None = None) -> int:
    """The watcher's loop. An error in one step (a probe tripping over a
    half-written file, Plex answering garbage …) is reported and the loop
    carries on - it must never take healing down with it. Only a long run
    of errors in a row ends the process (exit 1), so its keep-alive
    (lanflix-svc / systemd) starts a fresh one. Every step beats the
    heartbeat; a watcher that stops beating is restarted from outside."""
    from . import services
    errors = 0
    n = 0
    while steps is None or n < steps:
        n += 1
        try:
            st = eng.status()
            eng.tick(st)
            errors = 0
        except KeyboardInterrupt:
            raise
        except Exception as e:
            errors += 1
            if errors == 1 or errors % 10 == 0:
                eng.event(f"watcher error ({errors} in a row): {type(e).__name__}: {e} - carrying on")
            if errors >= WATCH_MAX_ERRORS:
                eng.event(f"watcher: {errors} errors in a row - restarting itself")
                return 1
            sleep(min(60.0, 2.0 * errors))
            continue
        services.beat()
        sleep(interval)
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
# restarted when it hangs: the watcher pings this every loop (services.beat)
WatchdogSec=300
NotifyAccess=main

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


# ── scheduled restarts ───────────────────────────────────────────────────
def schedule(a) -> int:
    from . import schedule as sc
    from .config import load as load_settings
    from .config import save as save_settings
    upd: dict = {}
    if a.action == "off":
        upd["restart_schedule"] = "off"
    elif a.action == "set":
        spec = sc.normalize(" ".join(a.args))
        if not a.args or spec is None:
            print("  [!!] not a schedule. Examples:\n"
                  "       lanflix schedule set daily 06:00\n"
                  "       lanflix schedule set daily 06:00,18:00 --what plex\n"
                  "       lanflix schedule set weekly sun,wed 04:30 --wait 60")
            return 2
        upd["restart_schedule"] = spec
    if a.what:
        upd["restart_what"] = a.what
    if a.wait:
        upd["restart_wait"] = a.wait
    cfg = save_settings(upd) if upd else load_settings(refresh=True)
    if upd and any(cfg.get(k) != v for k, v in upd.items()):
        print("  [!!] could not save the schedule (settings file unreadable?)")
        return 1
    print(f"  scheduled restart: {sc.describe(cfg['restart_schedule'], cfg['restart_what'], cfg['restart_wait'])}")
    last = sc.read_last()
    if last and cfg["restart_schedule"] != "off":
        print(f"  last handled: {last}")
    if cfg["restart_schedule"] != "off":
        from .services import watcher_running
        if not watcher_running():
            print("  [!] no watcher is running - schedules run inside `lanflix watch` (lanflix-svc start)")
    return 0
