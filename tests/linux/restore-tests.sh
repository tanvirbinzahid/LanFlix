# Sourced by run-tests.sh (needs its helpers ok/no/chk/has/waitfor, $L; fake Plex + the ftp mount are up).
# Films Plex marked missing in an outage (2026-12-20) come back by themselves; really deleted ones don't.

echo "== hidden films come back"
PDB="/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Plug-in Support/Databases"
MNT="$HOME/media-mount/ftp"
mkdir -p "$PDB"
python3 - "$PDB/com.plexapp.plugins.library.db" "$MNT" <<'PY'
import sqlite3, sys
con, m = sqlite3.connect(sys.argv[1]), sys.argv[2]
con.execute("create table section_locations (library_section_id integer, root_path text)")
con.execute("create table media_items (id integer, library_section_id integer)")
con.execute("create table media_parts (id integer, media_item_id integer, file text, deleted_at integer)")
con.execute("insert into section_locations values (1, ?)", (m + "/Movies",))
for n, (f, gone) in enumerate([("Some Film (2020)/film.mkv", 1), ("Big Film (2021)/big.mkv", 1),
                               ("Deleted Film (1999)/x.mkv", 1), ("Fine Film (2001)/y.mkv", None)]):
    con.execute("insert into media_items values (?, 1)", (n,))
    con.execute("insert into media_parts values (?, ?, ?, ?)", (n, n, f"{m}/Movies/{f}", gone))
con.commit()
PY
$L plex hidden >/tmp/out 2>&1; has "plex hidden lists what Plex marks missing" "3 files on the mount are marked missing"
: > /tmp/plex-calls
LANFLIX_TIMER_SCALE=0.1 $L watch >/tmp/watch-restore.out 2>&1 & W=$!
waitfor 'grep -q "Restore finished: 2 files are back in Plex, 1 still marked missing" "$LANFLIX_HOME/events.log"' 120 \
  && ok "the watcher brought back the 2 films that exist" || { no "the watcher brought back the 2 films"; tail -6 "$LANFLIX_HOME/events.log"; }
grep -q "refresh /library/sections/1/refresh folder $MNT/Movies/Some Film (2020)$" /tmp/plex-calls && ok "only that film's folder was scanned" || { no "only that film's folder was scanned"; cat /tmp/plex-calls; }
grep -q "Deleted Film" /tmp/plex-calls && no "a deleted film's folder was scanned" || ok "really deleted film: left alone"
grep -q "refresh /library/sections/1/refresh$" /tmp/plex-calls && no "a full library scan was started" || ok "no full library scan needed"
$L plex hidden >/tmp/out 2>&1; has "plex hidden: only the deleted film is left" "1 files on the mount are marked missing"
kill $W; wait $W 2>/dev/null
rm -rf "/var/lib/plexmediaserver/Library"
PY="import sys; sys.path.insert(0, '/app'); from app import restore; sys.exit(0 if restore.has_route(['172.16.50.7']) else 3)"
python3 -c "$PY" && ok "has_route: yes on a working network" || no "has_route on a working network"
if unshare -Urn true 2>/dev/null; then
  unshare -Urn python3 -c "$PY"; [ $? = 3 ] && ok "has_route: no without a network" || no "has_route without a network"
else echo "      (skipped: this kernel allows no unprivileged network namespace)"; fi
