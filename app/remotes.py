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
