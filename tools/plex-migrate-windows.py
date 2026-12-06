"""Prepare a Windows Plex Media Server install for a move to Linux/Android.

Run on the Windows PC (Plex may keep running — the database is copied with
SQLite's online .backup):

    python tools/plex-migrate-windows.py --out E:/TEMP/plexmig \
        --src-root "M:\\PLEX\\media-mount" --dst-root /srv/media-mount

Writes to --out:
  Preferences.xml                       Linux-format server preferences
  Plug-in Support/Databases/*.db        database copies with media paths rewritten

What it does NOT copy (copy these yourself, e.g. with tar): Metadata/, Media/,
Plug-in Support/Preferences — they are path-independent.

On the target, delete any Preferences.json next to Preferences.xml before the
first start: Plex 1.43+ prefers the JSON copy, and one created by an earlier
start carries a NEW server identity that silently replaces the migrated one.

Server identity (MachineIdentifier, Plex account sign-in) is KEPT, so clients
and watch history carry over — the Windows server must stay off afterwards.
Windows-only settings (temp folders, NVENC, backup path) are dropped; the
trash is never emptied automatically; scheduled library scans stay on.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import quoteattr

DATA = Path(os.environ.get("LOCALAPPDATA", "")) / "Plex Media Server"
SQLITE = Path("C:/Program Files/Plex/Plex Media Server/Plex SQLite.exe")
DBS = ("com.plexapp.plugins.library.db", "com.plexapp.plugins.library.blobs.db")

DROP = {  # Windows paths / hardware / per-host network state
    "DownloadsTempDirectory", "TranscoderTempDirectory", "ButlerDatabaseBackupPath",
    "HardwareAccelEncoderDevice", "EnableHardwareAccelTranscode", "AwayModeSupported",
    "PubSubServer", "PubSubServerPing", "PubSubServerRegion", "LastAutomaticMappedPort",
    "CertificateUUID", "CertificateVersion",      # cert lives in Cache/; Plex re-issues it
}
FORCE = {
    "autoEmptyTrash": "0",                  # a dead mount must never empty the library
    "FSEventLibraryUpdatesEnabled": "0",    # inotify does not work on network mounts
    "FSEventLibraryPartialScanEnabled": "0",
    "ScheduledLibraryUpdatesEnabled": "1",  # periodic scans instead
}


def read_prefs() -> dict:
    prefs: dict = {}
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Plex, Inc.\Plex Media Server") as k:
            i = 0
            while True:
                try:
                    name, val, typ = winreg.EnumValue(k, i)
                except OSError:
                    break
                i += 1
                if typ in (winreg.REG_SZ, winreg.REG_DWORD):
                    prefs[name] = val
    except OSError:
        pass
    pj = DATA / "Preferences.json"          # newer servers keep the live copy here
    if pj.exists():
        prefs.update(json.loads(pj.read_text(encoding="utf-8")))
    return prefs


def to_xml(prefs: dict) -> str:
    out = {}
    for k, v in prefs.items():
        if k in DROP or k.startswith("_") or isinstance(v, (dict, list)):
            continue
        out[k] = ("1" if v else "0") if isinstance(v, bool) else str(v)
    out.update(FORCE)
    attrs = " ".join(f"{k}={quoteattr(v)}" for k, v in sorted(out.items()))
    return f'<?xml version="1.0" encoding="utf-8"?>\n<Preferences {attrs}/>\n'


def sql_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def rewrite_sql(src: str, dst: str) -> str:
    """UPDATEs moving every path under *src* to *dst* (backslashes → '/').
    Also covers Windows long-path form (\\\\?\\M:\\...), which Plex stores for
    files whose full path is longer than 260 characters."""
    d = sql_quote(dst)
    out = []
    for prefix in (src, "\\\\?\\" + src):
        s, n = sql_quote(prefix), len(prefix)
        for table, col in (("section_locations", "root_path"), ("media_parts", "file")):
            out.append(
                f"UPDATE {table} SET {col} = {d} || replace(substr({col}, {n + 1}), char(92), '/') "
                f"WHERE {col} = {s} OR substr({col}, 1, {n + 1}) = {s} || char(92);")
    return "\n".join(out)


def run_sqlite(db: Path, script: str) -> str:
    r = subprocess.run([str(SQLITE), str(db)], input=script, capture_output=True,
                       text=True, encoding="utf-8", timeout=3600)
    if r.returncode != 0 or "Error" in r.stderr:
        sys.exit(f"Plex SQLite failed on {db.name}: {r.stderr.strip()[:400]}")
    return r.stdout


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", required=True)
    ap.add_argument("--src-root", required=True, help="Windows folder the media is mounted at")
    ap.add_argument("--dst-root", required=True, help="Linux folder it will be mounted at")
    a = ap.parse_args()
    if not SQLITE.exists():
        sys.exit(f"needs Plex's own SQLite (Plex databases use custom extensions): {SQLITE}")
    out = Path(a.out)
    dbdir = out / "Plug-in Support" / "Databases"
    dbdir.mkdir(parents=True, exist_ok=True)

    prefs = read_prefs()
    if not prefs.get("MachineIdentifier"):
        sys.exit("no Plex preferences found on this PC")
    (out / "Preferences.xml").write_text(to_xml(prefs), encoding="utf-8", newline="\n")
    print(f"Preferences.xml: {len(prefs)} settings read, server {prefs['MachineIdentifier']}")

    src = a.src_root.rstrip("\\/")
    dst = a.dst_root.rstrip("/")
    for name in DBS:
        target = dbdir / name
        for ext in ("", "-wal", "-shm"):
            Path(str(target) + ext).unlink(missing_ok=True)
        live = DATA / "Plug-in Support" / "Databases" / name
        run_sqlite(live, f".backup {sql_quote(str(target).replace(chr(92), '/'))}\n")
        if name.endswith("library.db"):
            before = run_sqlite(target, f"SELECT count(*) FROM media_parts WHERE instr(file, "
                                        f"{sql_quote(src)} || char(92)) > 0;\n").strip()
            run_sqlite(target, "BEGIN;\n" + rewrite_sql(src, dst) + "\nCOMMIT;\n")
            left = run_sqlite(target, f"SELECT count(*) FROM media_parts WHERE instr(file, {sql_quote(src)}) > 0;\n"
                                      f"SELECT count(*) FROM section_locations WHERE root_path LIKE "
                                      f"{sql_quote(dst + '%')};\n").split()
            print(f"{name}: {before} media paths rewritten, {left[0]} left on {src}, "
                  f"{left[1]} library folders now under {dst}")
            print(run_sqlite(target, "PRAGMA integrity_check;\n").strip().splitlines()[0])
        else:
            print(f"{name}: copied")
    return 0


if __name__ == "__main__":
    sys.exit(main())
