"""In-app rclone download — explicit, user-initiated, hash-verified.

This deliberately REVERSES release-plan §3's original rule ("no automatic
download, no silent execution"). The rule's intent is preserved exactly:

  - the download starts ONLY from an explicit user button press;
  - the bytes are verified against the SHA-256 that rclone itself publishes for
    that release, fetched over the same TLS connection family;
  - on ANY failure (network, checksum, archive shape, unusable binary) the
    download is discarded and nothing is installed — the caller falls back to
    the guided browser link;
  - only the single expected member is extracted from the zip, and only to a
    path this module chooses. A zip is untrusted input: no extractall, no
    directory traversal, no executing anything from inside it.

Pure stdlib — no PySide6, so it can run on a QmlBackend worker thread.

Selftest never calls this: the sandbox must stay hermetic (no network).
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from .util import CREATE_NO_WINDOW

RCLONE_BASE = "https://downloads.rclone.org"
_USER_AGENT = "LANflix/2.2 (Windows; rclone bootstrapper)"

# A download of ~32 MB; allow generous wall-clock but fail rather than hang.
_CONNECT_TIMEOUT = 30.0
_OVERALL_TIMEOUT = 900.0

# `<64 hex>  <filename>` — the payload lines of rclone's PGP-clearsigned
# SHA256SUMS. Armor lines ("-----BEGIN PGP SIGNED MESSAGE-----", "Hash: SHA1",
# the blank line, the signature block) simply do not match.
_SUM_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")


def _opener() -> urllib.request.OpenerDirector:
    req_headers = {"User-Agent": _USER_AGENT}
    op = urllib.request.build_opener()
    op.addheaders = list(req_headers.items())
    return op


def _get_text(url: str, timeout: float = _CONNECT_TIMEOUT) -> str | None:
    try:
        with _opener().open(url, timeout=timeout) as r:
            return r.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, OSError, ValueError):
        return None


def current_version() -> str | None:
    """Published rclone version, e.g. '1.75.2' (None when unreachable)."""
    txt = _get_text(f"{RCLONE_BASE}/version.txt")
    if not txt:
        return None
    m = re.search(r"v?(\d+\.\d+\.\d+)", txt)
    return m.group(1) if m else None


def expected_sha256(version: str, filename: str) -> str | None:
    """The published SHA-256 for *filename* in release *version* (None if the
    release or the entry cannot be read).

    NOTE: this is a same-origin checksum. It defeats a corrupted or truncated
    download and any tampering that does not also rewrite the checksum file; it
    is NOT a defence against a compromised download server. Verifying the PGP
    signature would need a trusted public key shipped with the app.
    """
    txt = _get_text(f"{RCLONE_BASE}/v{version}/SHA256SUMS")
    if not txt:
        return None
    want = filename.strip().lower()
    for line in txt.splitlines():
        m = _SUM_RE.match(line.strip())
        if not m:
            continue
        if os.path.basename(m.group(2)).strip().lower() == want:
            return m.group(1).lower()
    return None


def _download(url: str, dest: Path, *, progress=None,
              cancel=None) -> dict:
    """Stream *url* to *dest*, returning {'ok', 'sha256', 'bytes', 'msg'}.

    Computes the digest while streaming, so a second full read is never needed.
    """
    h = hashlib.sha256()
    got = 0
    started = time.monotonic()
    try:
        with _opener().open(url, timeout=_CONNECT_TIMEOUT) as r:
            try:
                total = int(r.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                total = 0
            with open(dest, "wb") as f:
                while True:
                    if cancel is not None and cancel.is_set():
                        return {"ok": False, "msg": "cancelled"}
                    if time.monotonic() - started > _OVERALL_TIMEOUT:
                        return {"ok": False, "msg": "download timed out"}
                    chunk = r.read(131072)
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    got += len(chunk)
                    if progress is not None:
                        pct = (got / total * 100.0) if total else 0.0
                        progress(pct, got, total)
    except (urllib.error.URLError, OSError, ValueError) as e:
        return {"ok": False, "msg": f"download failed: {e}"}
    if got == 0:
        return {"ok": False, "msg": "download returned no data"}
    return {"ok": True, "sha256": h.hexdigest(), "bytes": got, "msg": "downloaded"}


def _extract_member(zip_path: Path, member_basename: str,
                    dest: Path) -> tuple[bool, str]:
    """Extract exactly one member (matched by basename) to *dest*.

    Deliberately NOT ZipFile.extractall: that honours whatever paths the archive
    contains. We locate the single expected file, refuse anything that resolves
    outside the archive, and write it to a path we control.
    """
    try:
        with zipfile.ZipFile(zip_path) as z:
            targets = [n for n in z.namelist()
                       if os.path.basename(n).lower() == member_basename.lower()
                       and not n.endswith("/")]
            if len(targets) != 1:
                return False, (f"archive does not contain exactly one "
                               f"{member_basename} (found {len(targets)})")
            name = targets[0]
            info = z.getinfo(name)
            if info.file_size > 512 * 1024 * 1024:
                return False, "archive member is implausibly large"
            tmp = dest.with_suffix(dest.suffix + ".part")
            with z.open(info) as src, open(tmp, "wb") as out:
                while True:
                    buf = src.read(262144)
                    if not buf:
                        break
                    out.write(buf)
            os.replace(str(tmp), str(dest))     # atomic: never a half-written exe
        return True, "extracted"
    except (zipfile.BadZipFile, OSError, KeyError) as e:
        return False, f"archive could not be read: {e}"


def _verify_binary(exe: Path) -> str | None:
    """Return the `rclone version` first line, or None if the exe is unusable.

    Same trust rule as rclone.detect_rclone(): a present-but-broken exe is NOT
    a usable rclone. Runs hidden (no console).
    """
    try:
        r = subprocess.run([str(exe), "version"], capture_output=True, text=True,
                           timeout=20, creationflags=CREATE_NO_WINDOW)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    first = (r.stdout or "").splitlines()
    line = first[0].strip() if first else ""
    return line if "rclone" in line.lower() else None


def ensure_rclone(dest_dir, *, progress=None, cancel=None) -> dict:
    """Download + verify + install rclone.exe into *dest_dir*.

    Returns {ok, msg, reason, path?, version?}. *reason* is a stable machine
    token the UI can branch on: 'network' | 'checksum' | 'archive' | 'binary'
    | 'cancelled' | 'write'. On every failure nothing is installed and the
    caller should offer the guided browser link instead.

    *progress* is called as progress(pct_float, bytes_done, bytes_total).
    *cancel* is a threading.Event the UI sets to abort.
    """
    dest_dir = Path(dest_dir)
    exe = dest_dir / "rclone.exe"

    version = current_version()
    if not version:
        return {"ok": False, "reason": "network",
                "msg": "Could not reach downloads.rclone.org to determine the "
                       "current release."}

    filename = f"rclone-v{version}-windows-amd64.zip"
    url = f"{RCLONE_BASE}/v{version}/{filename}"

    expected = expected_sha256(version, filename)
    if not expected:
        return {"ok": False, "reason": "network",
                "msg": f"Could not read the published checksum for rclone "
                       f"v{version} — refusing to install an unverified "
                       f"download."}

    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return {"ok": False, "reason": "write",
                "msg": f"Cannot create {dest_dir}: {e}"}

    tmp_fd, tmp_name = tempfile.mkstemp(dir=str(dest_dir), suffix=".zip",
                                        prefix="rclone-dl-")
    os.close(tmp_fd)
    tmp_zip = Path(tmp_name)
    try:
        dl = _download(url, tmp_zip, progress=progress, cancel=cancel)
        if not dl["ok"]:
            if cancel is not None and cancel.is_set():
                return {"ok": False, "reason": "cancelled", "msg": "Cancelled."}
            return {"ok": False, "reason": "network", "msg": dl["msg"]}

        if dl["sha256"] != expected:
            # The dangerous case: bytes arrived but are not what rclone
            # published. Discard and never extract.
            return {"ok": False, "reason": "checksum",
                    "msg": ("The downloaded file does not match rclone's "
                            "published SHA-256 checksum. The download was "
                            "discarded and nothing was installed.")}

        ok, msg = _extract_member(tmp_zip, "rclone.exe", exe)
        if not ok:
            return {"ok": False, "reason": "archive", "msg": msg}

        verified = _verify_binary(exe)
        if not verified:
            try:
                exe.unlink()
            except OSError:
                pass
            return {"ok": False, "reason": "binary",
                    "msg": ("The downloaded rclone.exe did not answer "
                            "`rclone version` — it was removed.")}

        return {"ok": True, "reason": "", "path": str(exe), "version": verified,
                "msg": f"rclone verified ({dl['bytes'] // 1024 // 1024} MB, "
                       f"SHA-256 match) · {verified}"}
    finally:
        try:
            tmp_zip.unlink()
        except OSError:
            pass
