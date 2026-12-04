"""Minimal Plex API stand-in: identity, sections (pointing at the mount), counts, prefs, refresh."""

import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

MOUNT = sys.argv[1]
STATE = {"refreshed": 0, "autoEmptyTrash": "1"}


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

    def do_GET(self):
        if "X-Plex-Token=testtoken" not in self.path:
            return self._xml("<x/>", 401)
        p = self.path.split("?")[0]
        if p == "/identity":
            return self._xml('<MediaContainer machineIdentifier="fake"/>')
        if p == "/library/sections":
            return self._xml(
                f'<MediaContainer><Directory key="1" title="Movies" type="movie" scanner="Plex Movie">'
                f'<Location path="{MOUNT}/Movies"/></Directory>'
                f'<Directory key="2" title="TV" type="show"><Location path="{MOUNT}/TV Series"/>'
                f'<Location path="{MOUNT}/Gone"/></Directory></MediaContainer>'
            )
        if p.endswith("/all"):
            return self._xml('<MediaContainer totalSize="42"/>')
        if p.endswith("/refresh"):
            STATE["refreshed"] += 1
            open("/tmp/plex-refreshed", "w").write(str(STATE["refreshed"]))
            return self._xml("<ok/>")
        if p == "/:/prefs":
            return self._xml(
                f'<MediaContainer><Setting id="autoEmptyTrash" value="{STATE["autoEmptyTrash"]}"/>'
                '<Setting id="FSEventLibraryUpdatesEnabled" value="0"/>'
                '<Setting id="ScheduledLibraryUpdatesEnabled" value="0"/></MediaContainer>'
            )
        return self._xml("<x/>", 404)

    def do_PUT(self):
        if "autoEmptyTrash=0" in self.path:
            STATE["autoEmptyTrash"] = "0"
        return self._xml("<ok/>")


HTTPServer(("127.0.0.1", 32400), H).serve_forever()
