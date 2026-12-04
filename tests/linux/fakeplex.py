"""Minimal Plex API stand-in for the Linux CLI test.

identity, sections (pointing at the mount), counts, prefs/trash guard,
refresh, and library add / edit / remove — enough to drive every
`lanflix plex` command. Mutating calls are appended to /tmp/plex-calls.
"""

import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

MOUNT = sys.argv[1]
STATE = {"autoEmptyTrash": "1", "sections": {
    "1": {"title": "Movies", "type": "movie", "paths": [f"{MOUNT}/Movies"]},
    "2": {"title": "TV", "type": "show", "paths": [f"{MOUNT}/TV Series", f"{MOUNT}/Gone"]},
}}


def note(line):
    with open("/tmp/plex-calls", "a") as f:
        f.write(line + "\n")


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

    def do_GET(self):
        p, _ = self._req()
        if p is None:
            return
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
            note("refresh " + p)
            return self._xml("<ok/>")
        if p == "/system/agents":
            return self._xml('<MediaContainer><Agent identifier="tv.plex.agents.movie"/>'
                             '<Agent identifier="tv.plex.agents.series"/></MediaContainer>')
        if p == "/:/prefs":
            return self._xml(
                f'<MediaContainer><Setting id="autoEmptyTrash" value="{STATE["autoEmptyTrash"]}"/>'
                '<Setting id="FSEventLibraryUpdatesEnabled" value="0"/>'
                '<Setting id="ScheduledLibraryUpdatesEnabled" value="0"/></MediaContainer>')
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
        if p == "/:/prefs" and q.get("autoEmptyTrash") == ["0"]:
            STATE["autoEmptyTrash"] = "0"
            note("trash off")
            return self._xml("<ok/>")
        k = p.rsplit("/", 1)[-1]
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
        k = p.rsplit("/", 1)[-1]
        if STATE["sections"].pop(k, None):
            note(f"remove {k}")
            return self._xml("<ok/>")
        return self._xml("<x/>", 404)


HTTPServer(("127.0.0.1", 32400), H).serve_forever()
