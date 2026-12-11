"""Add a LAN media server as an rclone remote: HTTP index (h5ai/Apache) or FTP.

The app never edits rclone.conf itself. A new server is first tested with an
on-the-fly rclone connection string (nothing saved), and only if that lists at
least the root does `rclone config create` write it. FTP passwords are
obscured by `rclone obscure` (read from stdin, never on a command line) before
they reach any rclone argument, and they are never logged or returned.
"""
from __future__ import annotations

import os
import re
import subprocess
import urllib.parse

from .util import CREATE_NO_WINDOW

SELFTEST = bool(os.environ.get("PLEXCTRL_SELFTEST"))

# rclone allows more, but this is unambiguous on a command line and in
# "Name:" remote references (no spaces, no leading dash/dot).
NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]{0,39}$")
HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.\-]{0,251}[A-Za-z0-9])?$")
KINDS = ("http", "ftp")


def _rclone() -> str:
    from .rclone import detect_rclone
    return detect_rclone()


def parse_server(spec: dict) -> tuple[dict | None, str]:
    """Validate the dialog input. Returns (normalized, "") or (None, error).

    spec keys: name, kind ("http"|"ftp"), address, and for FTP optionally
    port, user, password (empty user = anonymous), tls (explicit FTPS)."""
    name = str(spec.get("name") or "").strip()
    kind = str(spec.get("kind") or "").strip().lower()
    addr = str(spec.get("address") or "").strip()
    if not NAME_RE.match(name):
        return None, "Name: 1-40 letters, digits, _ . - (no spaces, start with a letter or digit)"
    if kind not in KINDS:
        return None, f"Unknown server type '{kind}'"
    if not addr:
        return None, "Enter the server address"

    if kind == "http":
        if not re.match(r"^https?://", addr, re.I):
            addr = "http://" + addr
        u = urllib.parse.urlsplit(addr)
        if not u.hostname or not HOST_RE.match(u.hostname):
            return None, "Address must look like http://172.16.50.14/FOLDER/"
        url = urllib.parse.urlunsplit((u.scheme.lower(), u.netloc, u.path or "/", "", ""))
        if not url.endswith("/"):
            url += "/"                    # rclone http treats the URL as a folder
        return {"name": name, "kind": "http", "url": url, "path": ""}, ""

    # FTP: accept ftp://host:port/path, host:port or a bare host
    if not re.match(r"^ftps?://", addr, re.I):
        addr = "ftp://" + addr
    u = urllib.parse.urlsplit(addr)
    host = u.hostname or ""
    if not HOST_RE.match(host):
        return None, "Address must look like ftp://10.16.100.244 or ftp.example.com"
    try:
        port = int(spec.get("port") or u.port or 21)
    except (TypeError, ValueError):
        return None, "Port must be a number"
    if not 1 <= port <= 65535:
        return None, "Port must be between 1 and 65535"
    user = str(spec.get("user") or "").strip() or "anonymous"
    password = str(spec.get("password") or "")
    if user == "anonymous" and not password:
        password = "anonymous@"          # conventional anonymous-FTP password
    path = urllib.parse.unquote(u.path or "").strip("/")
    return {"name": name, "kind": "ftp", "host": host, "port": port, "user": user,
            "password": password, "tls": bool(spec.get("tls")) or u.scheme.lower() == "ftps",
            "path": path}, ""


def _obscure(password: str) -> str:
    r = subprocess.run([_rclone(), "obscure", "-"], input=password + "\n",
                       capture_output=True, text=True, timeout=15,
                       creationflags=CREATE_NO_WINDOW)
    out = (r.stdout or "").strip()
    if r.returncode != 0 or not out:
        raise RuntimeError("rclone could not obscure the password")
    return out


def _quote(v: str) -> str:
    """Connection-string value: quote it when it holds , or : (rclone rule)."""
    return '"' + v.replace('"', '""') + '"' if any(c in v for c in ',:"\'') else v


def _options(srv: dict, obscured: str) -> dict:
    if srv["kind"] == "http":
        return {"url": srv["url"]}
    opts = {"host": srv["host"], "port": str(srv["port"]), "user": srv["user"],
            "pass": obscured}
    if srv["tls"]:
        opts["explicit_tls"] = "true"
    return opts


def test_connection(srv: dict, obscured: str = "") -> tuple[bool, str, int]:
    """List the server root without saving anything. (ok, message, folders)."""
    opts = _options(srv, obscured)
    conn = ":" + srv["kind"] + "," + ",".join(f"{k}={_quote(v)}" for k, v in opts.items())
    conn += ":" + (("/" + srv["path"]) if srv.get("path") else "")
    try:
        r = subprocess.run([_rclone(), "lsf", conn, "--dirs-only", "--max-depth", "1",
                            "--contimeout", "10s", "--timeout", "20s",
                            "--low-level-retries", "1", "--retries", "1"],
                           capture_output=True, text=True, timeout=60,
                           creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return False, "The server did not answer within 60 s", 0
    if r.returncode != 0:
        err = [ln for ln in (r.stderr or "").splitlines() if "ERROR" in ln or "Failed" in ln]
        detail = (err[-1] if err else (r.stderr or "").strip()[-200:]).strip()
        if obscured:
            detail = detail.replace(obscured, "***")
        detail = re.sub(r"^\d{4}/\d\d/\d\d \d\d:\d\d:\d\d \w+\s*:\s*", "", detail)
        if "NewFs:" in detail:              # drop rclone's connection-string prefix
            detail = detail.split("NewFs:", 1)[1].strip()
        return False, "Could not reach the server: " + (detail or f"rclone exit {r.returncode}"), 0
    folders = len([ln for ln in (r.stdout or "").splitlines() if ln.strip()])
    return True, f"Connected - {folders} folder(s) found", folders


def add_server(spec: dict) -> dict:
    """Validate, test, then create the rclone remote.

    Returns {ok, msg, name?, remote?, folders?}. `remote` is what a mount link
    should use (e.g. "MyFtp:" or "MyFtp:/Movies")."""
    srv, err = parse_server(spec)
    if srv is None:
        return {"ok": False, "msg": err}
    remote = srv["name"] + ":" + (("/" + srv["path"]) if srv.get("path") else "")
    if SELFTEST:
        return {"ok": True, "msg": "[selftest] server not created", "name": srv["name"],
                "remote": remote, "folders": 0}

    from .rclone import RcloneManager
    if srv["name"].lower() in (n.lower() for n in RcloneManager.list_remotes()):
        return {"ok": False, "msg": f"A remote named '{srv['name']}' already exists"}

    obscured = _obscure(srv["password"]) if srv["kind"] == "ftp" else ""
    ok, msg, folders = test_connection(srv, obscured)
    if not ok:
        return {"ok": False, "msg": msg}

    args = [_rclone(), "config", "create", srv["name"], srv["kind"]]
    args += [f"{k}={v}" for k, v in _options(srv, obscured).items()]
    if srv["kind"] == "ftp":
        args.append("--no-obscure")      # pass is already obscured above
    r = subprocess.run(args, capture_output=True, text=True, timeout=30,
                       creationflags=CREATE_NO_WINDOW)
    if r.returncode != 0:
        return {"ok": False, "msg": "rclone config create failed: "
                + (r.stderr or "").strip().replace(obscured or "\0", "***")[-200:]}
    RcloneManager._cache.invalidate("remotes")
    RcloneManager._cache.invalidate("remote_info")
    return {"ok": True, "msg": f"Added '{srv['name']}' ({srv['kind'].upper()}). {msg}",
            "name": srv["name"], "remote": remote, "folders": folders}


# ── sources of the mount: union/combine members ──────────────────────────
# The mounted remote is usually a UNION ("DhakaFlixAll: = DhakaFlix: +
# DhakaFlix7: + …") or a COMBINE ("BDFlixNested: = BDFlix=BDFlix: …"). Its
# member list is one config value, `upstreams`, changed only through
# `rclone config update` (this app never writes rclone.conf itself). rclone
# reads it when the mount starts, so a change applies at the next remount.
GROUP_TYPES = ("union", "combine")
LEAF_TYPES = ("http", "ftp", "sftp", "webdav", "smb", "local", "alias")


def split_upstreams(value: str) -> list[str]:
    """`a: "b:with space:ro" c:` -> ['a:', 'b:with space:ro', 'c:'] (rclone's
    quoting: tokens are space separated, double quotes keep spaces)."""
    out, cur, quoted = [], "", False
    for ch in str(value or ""):
        if ch == '"':
            quoted = not quoted
        elif ch.isspace() and not quoted:
            if cur:
                out.append(cur)
            cur = ""
        else:
            cur += ch
    if cur:
        out.append(cur)
    return out


def join_upstreams(tokens: list[str]) -> str:
    return " ".join(f'"{t}"' if any(c.isspace() for c in t) else t for t in tokens)


def token_remote(token: str, group_type: str) -> str:
    """Remote NAME a member token points at: 'X:' / 'X:path:ro' (union),
    'dir=X:path' (combine)."""
    t = token.split("=", 1)[1] if group_type == "combine" and "=" in token else token
    return t.split(":", 1)[0]


def _info_by_name() -> dict[str, dict]:
    from .rclone import remote_info
    return {r["name"]: r for r in remote_info()}


def source_tree(root: str) -> dict:
    """What the mount *root* ('DhakaFlixAll:' or a plain remote) is made of.

    {root, type, rows:[{name, type, url, depth, parent, member}], others:[…]}
    rows walk the members (nested groups indented, depth 0 = direct member);
    `others` are configured leaf servers the mount does not include."""
    info = _info_by_name()
    name = str(root or "").split(":", 1)[0]
    top = info.get(name, {"name": name, "type": "?"})
    rows: list[dict] = []
    used: set[str] = {name}

    def walk(group: dict, depth: int):
        gtype = group.get("type", "")
        for tok in split_upstreams(group.get("upstreams", "")):
            rn = token_remote(tok, gtype)
            r = info.get(rn, {"name": rn, "type": "missing"})
            rows.append({"name": rn, "type": r.get("type", "?"), "url": _endpoint(r),
                         "depth": depth, "parent": group["name"], "token": tok, "member": True})
            if rn in used:
                continue                       # a loop in the config: show, don't recurse
            used.add(rn)
            if r.get("type") in GROUP_TYPES:
                walk(r, depth + 1)

    if top.get("type") in GROUP_TYPES:
        walk(top, 0)
    others = [{"name": r["name"], "type": r.get("type", ""), "url": _endpoint(r), "depth": 0,
               "parent": "", "token": "", "member": False}
              for r in info.values()
              if r["name"] not in used and r.get("type") in ("http", "ftp", "sftp", "webdav", "smb")]
    return {"root": name, "type": top.get("type", "?"), "url": _endpoint(top),
            "rows": rows, "others": sorted(others, key=lambda r: r["name"].lower())}


def _endpoint(r: dict) -> str:
    if r.get("url"):
        return r["url"]
    if r.get("host"):
        return f"ftp://{r['host']}" + (f":{r['port']}" if r.get("port") not in (None, "", "21") else "")
    return r.get("remote", "")


def _config_update(name: str, pairs: dict) -> tuple[bool, str]:
    args = [_rclone(), "config", "update", name] + [f"{k}={v}" for k, v in pairs.items()]
    args += ["--non-interactive", "--no-obscure"]
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=30,
                           creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"rclone config update failed: {e}"
    if r.returncode != 0:
        return False, "rclone config update failed: " + (r.stderr or "").strip()[-200:]
    _forget_remotes()
    return True, ""


def _forget_remotes():
    from .rclone import RcloneManager
    RcloneManager._cache.invalidate("remotes")
    RcloneManager._cache.invalidate("remote_info")


def set_member(group: str, server: str, present: bool) -> dict:
    """Add *server* to (or drop it from) the union/combine *group*."""
    if SELFTEST:
        return {"ok": True, "msg": "[selftest] members not changed"}
    info = _info_by_name()
    g = info.get(group)
    if not g or g.get("type") not in GROUP_TYPES:
        return {"ok": False, "msg": f"'{group}' is not a union/combine remote"}
    if server not in info:
        return {"ok": False, "msg": f"no server named '{server}'"}
    if server == group:
        return {"ok": False, "msg": "a group cannot contain itself"}
    gtype = g["type"]
    toks = split_upstreams(g.get("upstreams", ""))
    have = [t for t in toks if token_remote(t, gtype) == server]
    if present:
        if have:
            return {"ok": True, "msg": f"'{server}' is already in {group}"}
        toks.append(f"{server}={server}:" if gtype == "combine" else f"{server}:")
    else:
        if not have:
            return {"ok": True, "msg": f"'{server}' is not in {group}"}
        toks = [t for t in toks if t not in have]
        if not toks:
            return {"ok": False, "msg": f"{group} needs at least one source - add another first"}
    ok, err = _config_update(group, {"upstreams": join_upstreams(toks)})
    if not ok:
        return {"ok": False, "msg": err}
    verb = "added to" if present else "taken out of"
    return {"ok": True, "msg": f"'{server}' {verb} {group} - remount to apply", "remount": True}


def references(name: str) -> list[str]:
    """Who points at remote *name*: groups, aliases and mount links."""
    from . import links
    refs = []
    for r in _info_by_name().values():
        if r.get("type") in GROUP_TYPES and any(
                token_remote(t, r["type"]) == name for t in split_upstreams(r.get("upstreams", ""))):
            refs.append(f"group {r['name']}")
        if r.get("type") == "alias" and str(r.get("remote", "")).split(":", 1)[0] == name:
            refs.append(f"alias {r['name']}")
    for lk in links.load_links()["links"]:
        if lk["remote"].split(":", 1)[0] == name:
            refs.append(f"link {lk['name']}")
    return refs


def remove_server(name: str) -> dict:
    """Delete a source: take it out of every union/combine, then delete the
    remote. Refused while an alias or a mount link still uses it, or when it
    is the last member of a group."""
    if SELFTEST:
        return {"ok": True, "msg": "[selftest] server not removed"}
    info = _info_by_name()
    if name not in info:
        return {"ok": False, "msg": f"no server named '{name}'"}
    refs = references(name)
    hard = [r for r in refs if not r.startswith("group ")]
    if hard:
        return {"ok": False, "msg": f"'{name}' is still used by {', '.join(hard)}"}
    groups = [r.split(" ", 1)[1] for r in refs if r.startswith("group ")]
    for g in groups:
        r = set_member(g, name, False)
        if not r["ok"]:
            return r
    try:
        r = subprocess.run([_rclone(), "config", "delete", name], capture_output=True, text=True,
                           timeout=30, creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"ok": False, "msg": f"rclone config delete failed: {e}"}
    if r.returncode != 0:
        return {"ok": False, "msg": "rclone config delete failed: " + (r.stderr or "").strip()[-200:]}
    _forget_remotes()
    tail = f" (taken out of {', '.join(groups)} - remount to apply)" if groups else ""
    return {"ok": True, "msg": f"Removed '{name}'{tail}", "remount": bool(groups)}


def edit_server(name: str, spec: dict) -> dict:
    """Point an http/ftp source at a new address (port/user/password/tls for
    FTP). The new address is tested first; nothing changes if it fails."""
    info = _info_by_name().get(name)
    if not info:
        return {"ok": False, "msg": f"no server named '{name}'"}
    kind = info.get("type", "")
    if kind not in KINDS:
        return {"ok": False, "msg": f"only http/ftp sources can be edited here ('{name}' is {kind})"}
    full = {"name": name, "kind": kind, "address": spec.get("address") or _endpoint(info),
            "port": spec.get("port") or info.get("port") or "", "user": spec.get("user") or info.get("user") or "",
            "password": spec.get("password") or "", "tls": spec.get("tls", info.get("explicit_tls") == "true")}
    srv, err = parse_server(full)
    if srv is None:
        return {"ok": False, "msg": err}
    if SELFTEST:
        return {"ok": True, "msg": "[selftest] server not changed"}
    keep_pass = kind == "ftp" and not spec.get("password") and srv["user"] == (info.get("user") or "anonymous")
    obscured = "" if kind == "http" or keep_pass else _obscure(srv["password"])
    if not keep_pass:
        ok, msg, _n = test_connection(srv, obscured)
        if not ok:
            return {"ok": False, "msg": msg}
    else:
        msg = "address saved (password unchanged, not re-tested)"
    pairs = _options(srv, obscured)
    if keep_pass:
        pairs.pop("pass", None)
    if kind == "ftp":
        pairs["explicit_tls"] = "true" if srv["tls"] else "false"
    ok, err = _config_update(name, pairs)
    if not ok:
        return {"ok": False, "msg": err}
    return {"ok": True, "msg": f"'{name}' updated. {msg} - remount to apply", "remount": True}


def check_server(name: str) -> dict:
    """Reachability of one configured source: list its root, timed."""
    import time
    if SELFTEST:
        return {"ok": True, "msg": "[selftest]", "ms": 0, "folders": 0}
    t0 = time.monotonic()
    try:
        r = subprocess.run([_rclone(), "lsf", f"{name}:", "--dirs-only", "--max-depth", "1",
                            "--contimeout", "8s", "--timeout", "15s",
                            "--low-level-retries", "1", "--retries", "1"],
                           capture_output=True, text=True, timeout=40,
                           creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return {"ok": False, "msg": "no answer in 40 s", "ms": None, "folders": 0}
    except OSError as e:
        return {"ok": False, "msg": str(e), "ms": None, "folders": 0}
    ms = int((time.monotonic() - t0) * 1000)
    if r.returncode != 0:
        err = [ln for ln in (r.stderr or "").splitlines() if "ERROR" in ln or "Failed" in ln]
        detail = re.sub(r"^\d{4}/\d\d/\d\d \d\d:\d\d:\d\d \w+\s*:\s*", "",
                        (err[-1] if err else (r.stderr or "").strip()[-160:]).strip())
        return {"ok": False, "msg": failure_reason(detail) or f"rclone exit {r.returncode}",
                "detail": detail, "ms": ms, "folders": 0}
    n = len([ln for ln in (r.stdout or "").splitlines() if ln.strip()])
    return {"ok": True, "msg": f"{n} folders", "ms": ms, "folders": n}


def failure_reason(detail: str) -> str:
    """rclone's error text -> a short reason for a list ('no answer', …)."""
    d = str(detail or "").lower()
    for keys, why in ((("awaiting response headers", "deadline exceeded", "context deadline"), "server not answering"),
                      (("i/o timeout", "no route to host", "network is unreachable", "dial tcp"), "unreachable"),
                      (("connection refused",), "refused (server down?)"),
                      (("404", "not found"), "folder not found (404)"),
                      (("401", "403", "530", "login"), "login refused"),
                      (("no such host",), "unknown host name")):
        if any(k in d for k in keys):
            return why
    return detail[:80]


def list_dir(remote: str, path: str = "", timeout: float = 45) -> tuple[list[dict] | None, str]:
    """One folder of a remote (not the mount): [{name, dir, size}], or (None, error)."""
    import json as _json
    target = remote.rstrip("/") if not path else (remote if remote.endswith(":") else remote + "/") + path.strip("/")
    try:
        r = subprocess.run([_rclone(), "lsjson", target, "--max-depth", "1", "--no-modtime",
                            "--no-mimetype", "--contimeout", "8s", "--timeout", "20s",
                            "--low-level-retries", "1", "--retries", "1"],
                           capture_output=True, text=True, timeout=timeout,
                           creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return None, f"no answer in {timeout:.0f} s"
    except OSError as e:
        return None, str(e)
    if r.returncode != 0:
        return None, ((r.stderr or "").strip().splitlines() or [f"rclone exit {r.returncode}"])[-1][-160:]
    try:
        items = _json.loads(r.stdout or "[]")
    except ValueError:
        return None, "unreadable listing"
    return [{"name": i.get("Name", ""), "dir": bool(i.get("IsDir")), "size": i.get("Size")}
            for i in items], ""
