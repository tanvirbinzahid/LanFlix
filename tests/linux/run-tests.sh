#!/bin/bash
# Runs INSIDE the container as user 'tester'. Exit code = number of failures.
set -u
export LANFLIX_HOME=$HOME/.config/lanflix LANFLIX_PLEX_TOKEN=testtoken TERM=xterm-256color
L="python3 /app/lanflix"
F=0
ok(){ echo "PASS  $1"; }
no(){ echo "FAIL  $1"; F=$((F+1)); }
chk(){ local d="$1"; shift; if "$@" >/tmp/out 2>&1; then ok "$d"; else no "$d"; sed 's/^/        /' /tmp/out | tail -6; fi; }
chkfail(){ local d="$1"; shift; if "$@" >/tmp/out 2>&1; then no "$d (should fail)"; sed 's/^/        /' /tmp/out|tail -4; else ok "$d"; fi; }
has(){ grep -q -- "$2" /tmp/out && ok "$1" || { no "$1"; sed 's/^/        /' /tmp/out | tail -6; }; }
waitfor(){ for _ in $(seq 1 "$2"); do eval "$1" && return 0; sleep 1; done; return 1; }

echo "== environment: $(python3 --version), $(rclone version | head -1)"
python3 /srv/fakeplex.py $HOME/media-mount/ftp & FP=$!; sleep 0.3
python3 /srv/ftpd.py >/tmp/ftpd.log 2>&1 &
(cd /srv/media && python3 -m http.server 8080 --bind 127.0.0.1 >/tmp/http.log 2>&1 &)
sleep 1.5

echo "== unit tests (Linux, Python 3.10)"
chk "pytest suite" python3 -m pytest -q -p no:cacheprovider /app/tests
tail -1 /tmp/out | sed 's/^/        /'

echo "== setup, servers, links"
LANFLIX_HOME=$HOME/fresh-install $L link add x Some: $HOME/fresh-mnt >/tmp/out 2>&1 && [ -f $HOME/fresh-install/mount-links.json ] && ok "fresh install: link add creates the config folder" || { no "fresh install: link add"; cat /tmp/out; }
chk "lanflix --help" $L --help
$L doctor >/tmp/out 2>&1; has "doctor finds rclone" "rclone v"; has "doctor finds FUSE" "FUSE available"; has "doctor sees Plex" "Plex reachable"
chk "server add http" $L server add http Web http://127.0.0.1:8080/
echo 's3cr,et:pw' | $L server add ftp Priv 127.0.0.1 --port 2121 --user lanuser --password-stdin >/tmp/out 2>&1 && ok "server add ftp with login" || { no "server add ftp with login"; cat /tmp/out; }
echo 'wrong' | $L server add ftp Bad 127.0.0.1 --port 2121 --user lanuser --password-stdin >/tmp/out 2>&1; has "wrong FTP password refused" "530"
grep -q "s3cr,et:pw" $HOME/.config/rclone/rclone.conf && no "password stored in clear" || ok "password not stored in clear text"
printf 'Web\n%s/media-mount/wiz\n\n' "$HOME" | LANFLIX_HOME=$HOME/wiz-home $L setup >/tmp/out 2>&1; has "setup wizard saves a link" "Mount links saved"
grep -q '"remote": "Web:"' $HOME/wiz-home/mount-links.json && ok "setup wizard wrote the chosen server" || no "setup wizard wrote the chosen server"
chkfail "link to /etc refused" $L link add bad Web: /etc/lanflix
chk "link add (first link becomes active)" $L link add ftp Priv: ~/media-mount/ftp
chk "link add http" $L link add web Web: ~/media-mount/web
$L server list >/tmp/out; has "server list shows FTP host + HTTP url" "http://127.0.0.1:8080/"

echo "== mount + status + dashboard"
chk "mount (ftp, with login)" $L mount --timeout 40
head -c 4 "$HOME/media-mount/ftp/Movies/Some Film (2020)/film.mkv" | od -An -tx1 >/tmp/out; has "file readable through the mount" "1a 45 df a3"
$L link list >/tmp/out; has "link list shows active + mounted" "mounted"
$L status >/tmp/out; has "status: verdict" "SYSTEM READY"; has "status: pipeline" "STREAM"; has "status flags missing library folder" "missing"
$L status --json >/tmp/out; python3 -c "import json;d=json.load(open('/tmp/out'));assert d['mount']['healthy'] and d['rclone']['pids']" && ok "status --json healthy" || no "status --json"
chk "health verdict ok" $L health
COLUMNS=104 $L dashboard --once >/tmp/out; cp /tmp/out /tmp/dash-once.txt; has "dashboard --once renders verdict" "SYSTEM READY"; has "dashboard --once lists libraries" "Movies"
(sleep 6; printf 7; sleep 1.5; printf q) | script -qfec "$L dashboard --no-heal" /tmp/dash.raw >/dev/null 2>&1; rc=$?
[ $rc -eq 0 ] && ok "live dashboard starts and quits on q" || no "live dashboard exit code $rc"
grep -aq "SYSTEM READY" /tmp/dash.raw && ok "live dashboard shows the verdict" || no "live dashboard shows the verdict"
grep -aq "LOGS" /tmp/dash.raw && ok "live dashboard opens the logs view" || no "live dashboard opens the logs view"

echo "== plex"
$L plex libraries >/tmp/out; has "plex libraries lists counts" "42"
chk "plex scan (mount healthy)" $L plex scan 1
chk "plex add with 2 folders" $L plex add Films movie ~/media-mount/ftp/Movies ~/media-mount/ftp/Extra
grep -q "add Films 2 folders" /tmp/plex-calls && ok "Plex got both folders" || no "Plex got both folders"
chk "plex edit (rename + add folder)" $L plex edit 3 --name Cinema --add ~/media-mount/ftp/More
grep -q "edit 3 Cinema 3 folders" /tmp/plex-calls && ok "Plex got the edit" || no "Plex got the edit"
chkfail "plex remove needs --yes" $L plex remove 3
chk "plex remove --yes" $L plex remove 3 --yes
$L plex open 1 >/tmp/out; has "plex open prints the web URL" "/web/index.html#!/media/fake/1"
$L plex trash >/tmp/out; has "plex trash reports risk" "ON"

echo "== self-healing (watch)"
$L watch >/tmp/watch.out 2>&1 & W=$!
waitfor 'grep -q "Trash guard" $LANFLIX_HOME/events.log 2>/dev/null' 20 && ok "watch: trash guard turned autoEmptyTrash off" || no "watch: trash guard"
grep -q "trash off" /tmp/plex-calls && ok "Plex received the trash-guard change" || no "Plex received the trash-guard change"
pkill -9 -x rclone; sleep 1
ls ~/media-mount/ftp >/dev/null 2>&1 && { no "mount is dead after killing rclone"; echo "        rclone now: $(pgrep -a rclone | cut -c1-150)"; grep " $HOME/media-mount" /proc/mounts | sed 's/^/        mounts: /'; tail -4 $LANFLIX_HOME/events.log | sed 's/^/        /'; } || ok "mount is dead after killing rclone"
waitfor 'grep -q "Auto-heal: remounting" $LANFLIX_HOME/events.log' 30 && ok "watch noticed and started a remount" || no "watch noticed and started a remount"
waitfor 'ls ~/media-mount/ftp 2>/dev/null | grep -q Movies' 60 && ok "auto-heal restored the mount" || { no "auto-heal restored the mount"; tail -5 $LANFLIX_HOME/events.log; }
kill $W; wait $W 2>/dev/null
$L logs events >/tmp/out; has "logs events shows the heal" "Auto-heal"

. /kit/supervision-tests.sh
. /kit/restore-tests.sh

echo "== settings, quick links, logs"
chk "settings set poll_interval 5" $L settings set poll_interval 5
chkfail "settings rejects an invalid value" $L settings set vfs_cache_mode turbo
chk "settings preset streaming" $L settings preset streaming
$L settings show >/tmp/out; has "settings show reports the preset" "preset: streaming"
chk "remount applies the new settings" $L remount --timeout 40
P=$(pgrep -x rclone | head -1); [ -n "$P" ] && tr '\0' ' ' </proc/$P/cmdline >/tmp/out || echo "no rclone running" >/tmp/out; has "rclone runs with --vfs-cache-mode full" "vfs-cache-mode full"
chk "quicklinks add" $L quicklinks add Router http://192.168.0.1 --icon R
$L quicklinks list >/tmp/out; has "quicklinks list shows it" "Router"
chk "quicklinks remove" $L quicklinks remove Router
chk "logs rclone --level error" $L logs rclone --level error -n 5

. /kit/prefetch-tests.sh
. /kit/jam-tests.sh
. /kit/manage-tests.sh
. /kit/heal-tests.sh

echo "== switching links + safety"
chk "link use web remounts onto the HTTP server" $L link use web
waitfor 'ls ~/media-mount/web 2>/dev/null | grep -q "TV Series"' 20 && ok "web link mounted after switch" || no "web link mounted after switch"
chk "link edit renames the active link" $L link edit web --rename website
$L link list >/tmp/out; has "renamed link is still active" "★  website"
chk "unmount" $L unmount
pgrep -x rclone >/dev/null && no "rclone exited after unmount" || ok "rclone exited after unmount"
chkfail "plex start refused while mount is down" $L plex start
mkdir -p ~/media-mount/web && touch ~/media-mount/web/precious.txt
chkfail "mount over existing files refused" $L mount
[ -f ~/media-mount/web/precious.txt ] && ok "existing file untouched" || no "existing file untouched"

echo "== service"
# no systemd in this container: the CLI must point to the bundled supervisor
$L service install --allow-other >/tmp/out 2>&1 && no "service install without systemd should refuse" || ok "service install refuses without systemd"
has "…and points to lanflix-svc" "lanflix-svc start"
python3 -c "import sys; sys.path.insert(0,'/app'); from app.cli_manage import unit_text; t=unit_text(True); assert 'watch --mount --allow-other' in t and 'Restart=on-failure' in t" && ok "systemd unit text runs the watcher" || no "systemd unit text runs the watcher"
echo "== dashboard snapshot (dashboard --once)"; cat /tmp/dash-once.txt
echo "== $F failure(s)"
exit $F
