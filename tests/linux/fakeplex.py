#!/usr/bin/env python3
"""Minimal Plex API stand-in for the Linux CLI test.

identity, sections (pointing at the mount), counts, prefs (trash guard +
network tuning), activities, refresh, and library add / edit / remove —
enough to drive every `lanflix plex` command. Mutating calls are appended to
/tmp/plex-calls. Test switches: /tmp/fake-slow (seconds to stall database
requests), /tmp/fake-activities.xml (what Plex is "busy with"),
/tmp/fake-sessions (how many people are watching).

Copied to <dir>/"Plex Media Server" it also plays the Plex PROCESS (its comm
name is then "Plex Media Serv"), so crash recovery can be tested for real.
"""

import os
import sqlite3
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MOUNT = sys.argv[1] if len(sys.argv) > 1 else open("/tmp/fakeplex-mount").read().strip()
if sys.argv[0].endswith("Plex Media Server"):      # play the Plex process: same comm name
    import ctypes
    ctypes.CDLL(None).prctl(15, b"Plex Media Serv", 0, 0, 0)   # PR_SET_NAME
PREFS = {"autoEmptyTrash": "1", "FSEventLibraryUpdatesEnabled": "1",
         "FSEventLibraryPartialScanEnabled": "1", "ScheduledLibraryUpdatesEnabled": "1",
         "ScheduledLibraryUpdateInterval": "3600", "ButlerTaskDeepMediaAnalysis": "1",
         "ButlerTaskRefreshLibraries": "1", "ScannerLowPriority": "0",
         "TranscoderCanOnlyRemuxVideo": "1",   # a Plex app turned video conversion off
         "logDebug": "0"}
SUBS_OFF = set()                         # part ids whose subtitles were switched off
ENUMS = {"ScheduledLibraryUpdateInterval": "900:every 15 minutes|1800:every 30 minutes|3600:hourly|"
                                           "7200:every 2 hours|21600:every 6 hours|43200:every 12 hours|"
                                           "86400:daily"}
STATE = {"sections": {
    "1": {"title": "Movies", "type": "movie", "paths": [f"{MOUNT}/Movies"]},
    "2": {"title": "TV", "type": "show", "paths": [f"{MOUNT}/TV Series", f"{MOUNT}/Gone"]},
}}


def note(line):
    with open("/tmp/plex-calls", "a") as f:
        f.write(line + "\n")


DB = ("/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Plug-in Support/Databases/"
      "com.plexapp.plugins.library.db")


def unhide(folder):
    """What a real folder scan does: files that exist are no longer marked missing."""
    con = sqlite3.connect(DB, timeout=10)
    for (f,) in con.execute("select file from media_parts where deleted_at is not null").fetchall():
        if f.startswith(folder + "/") and os.path.exists(f):
            con.execute("update media_parts set deleted_at = null where file = ?", (f,))
    con.commit()
    con.close()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _xml(self, body, code=200):
        b = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/xml")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _req(self):
        if "X-Plex-Token=testtoken" not in self.path:
            self._xml("<x/>", 401)
            return None, None
        u = urllib.parse.urlsplit(self.path)
        return u.path, urllib.parse.parse_qs(u.query)

    def _stall(self):
        try:
            time.sleep(float(open("/tmp/fake-slow").read().strip() or 0))
        except (OSError, ValueError):
            pass

    def do_GET(self):
        p, q = self._req()
        if p is None:
            return
        if p == "/library/metadata/879074":   # Baby (2015): 1080p h264 + auto-selected PGS subs
            sel = "" if "1596640" in SUBS_OFF else ' selected="1"'
            return self._xml('<MediaContainer><Video ratingKey="879074" title="Baby" year="2015"><Media>'
                             '<Part id="1596640"><Stream streamType="1" codec="h264" height="816"/>'
                             f'<Stream streamType="3" codec="pgs"{sel}/></Part></Media></Video></MediaContainer>')
        if p == "/status/sessions":
            try:
                return self._xml(open("/tmp/fake-sessions.xml").read())
            except OSError:
                pass
            try:
                n = int(open("/tmp/fake-sessions").read().strip() or 0)
            except (OSError, ValueError):
                n = 0
            return self._xml(f'<MediaContainer size="{n}"></MediaContainer>')
        if p == "/activities":
            try:
                return self._xml(open("/tmp/fake-activities.xml").read())
            except OSError:
                return self._xml('<MediaContainer size="0"></MediaContainer>')
        if p == "/library/sections" or p.endswith("/all"):
            self._stall()
        if p == "/identity":
            return self._xml('<MediaContainer machineIdentifier="fake"/>')
        if p == "/library/sections":
            dirs = "".join(
                f'<Directory key="{k}" title="{s["title"]}" type="{s["type"]}" agent="a" '
                f'scanner="s" language="en-US">'
                + "".join(f'<Location path="{x}"/>' for x in s["paths"]) + "</Directory>"
                for k, s in STATE["sections"].items())
            return self._xml(f"<MediaContainer>{dirs}</MediaContainer>")
        if p.endswith("/all"):
            return self._xml('<MediaContainer totalSize="42"/>')
        if p.endswith("/refresh"):
            folder = q.get("path", [""])[0]
            note("refresh " + p + (" force" if "force=1" in self.path else "") + (f" folder {folder}" if folder else ""))
            if folder:
                unhide(folder)
            return self._xml("<ok/>")
        if p == "/system/agents":
            return self._xml('<MediaContainer><Agent identifier="tv.plex.agents.movie"/>'
                             '<Agent identifier="tv.plex.agents.series"/></MediaContainer>')
        if p == "/:/prefs":
            rows = "".join(f'<Setting id="{k}" value="{v}"'
                           + (f' enumValues="{ENUMS[k]}"' if k in ENUMS else "") + "/>"
                           for k, v in PREFS.items())
            return self._xml(f"<MediaContainer>{rows}</MediaContainer>")
        return self._xml("<x/>", 404)

    def do_POST(self):
        p, q = self._req()
        if p == "/library/sections":
            k = str(max(int(x) for x in STATE["sections"]) + 1)
            STATE["sections"][k] = {"title": q["name"][0], "type": q["type"][0],
                                    "paths": q.get("location", [])}
            note(f"add {q['name'][0]} {len(q.get('location', []))} folders")
            return self._xml("<ok/>", 201)
        if p is not None:
            self._xml("<x/>", 404)

    def do_PUT(self):
        p, q = self._req()
        if p is None:
            return
        if p == "/:/prefs":
            for k, v in q.items():
                if k in PREFS and k != "X-Plex-Token":
                    PREFS[k] = v[0]
                    note("trash off" if (k, v[0]) == ("autoEmptyTrash", "0") else f"pref {k}={v[0]}")
            return self._xml("<ok/>")
        k = p.rsplit("/", 1)[-1]
        if p.startswith("/library/parts/") and q.get("subtitleStreamID") == ["0"]:
            SUBS_OFF.add(k)
            note(f"subs off part {k}")
            return self._xml("<ok/>")
        if p.startswith("/library/sections/") and k in STATE["sections"]:
            s = STATE["sections"][k]
            s["title"] = q.get("name", [s["title"]])[0]
            s["paths"] = q.get("location", s["paths"])
            note(f"edit {k} {s['title']} {len(s['paths'])} folders")
            return self._xml("<ok/>")
        return self._xml("<x/>", 404)

    def do_DELETE(self):
        p, _ = self._req()
        if p is None:
            return
        if p.endswith("/refresh"):                  # cancel running refreshes/scans
            note("cancel " + p)
            return self._xml("<ok/>")
        k = p.rsplit("/", 1)[-1]
        if STATE["sections"].pop(k, None):
            note(f"remove {k}")
            return self._xml("<ok/>")
        return self._xml("<x/>", 404)


ThreadingHTTPServer.allow_reuse_address = True
ThreadingHTTPServer(("127.0.0.1", 32400), H).serve_forever()
