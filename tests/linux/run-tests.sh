#!/bin/bash
# Runs INSIDE the container as user 'tester'. Exit code = number of failures.
set -u
export LANFLIX_HOME=$HOME/.config/lanflix LANFLIX_PLEX_TOKEN=testtoken
L="python3 /app/lanflix"
F=0
ok(){ echo "PASS  $1"; }
no(){ echo "FAIL  $1"; F=$((F+1)); }
chk(){ local d="$1"; shift; if "$@" >/tmp/out 2>&1; then ok "$d"; else no "$d"; sed 's/^/        /' /tmp/out | tail -6; fi; }
chkfail(){ local d="$1"; shift; if "$@" >/tmp/out 2>&1; then no "$d (should fail)"; sed 's/^/        /' /tmp/out|tail -4; else ok "$d"; fi; }
has(){ grep -q -- "$2" /tmp/out && ok "$1" || { no "$1"; sed 's/^/        /' /tmp/out | tail -6; }; }

echo "== environment: $(python3 --version), $(rclone version | head -1)"
python3 /srv/fakeplex.py $HOME/media-mount/ftp & sleep 0.3
python3 /srv/ftpd.py >/tmp/ftpd.log 2>&1 &
(cd /srv/media && python3 -m http.server 8080 --bind 127.0.0.1 >/tmp/http.log 2>&1 &)
sleep 1.5

echo "== unit tests (Linux, Python 3.10)"
chk "pytest suite" python3 -m pytest -q -p no:cacheprovider /app/tests
tail -2 /tmp/out | sed 's/^/        /'

echo "== CLI"
LANFLIX_HOME=$HOME/fresh-install $L link add x Some: $HOME/fresh-mnt >/tmp/out 2>&1 && [ -f $HOME/fresh-install/mount-links.json ] && ok "fresh install: link add creates the config folder" || { no "fresh install: link add"; cat /tmp/out; }
chk "lanflix --help" $L --help
$L doctor >/tmp/out 2>&1; has "doctor finds rclone" "rclone v"; has "doctor finds FUSE" "FUSE available"; has "doctor warns about user_allow_other" "user_allow_other"; has "doctor sees Plex" "Plex reachable"
chk "server add http" $L server add http Web http://127.0.0.1:8080/
chk "server add ftp anonymous" $L server add ftp Anon ftp://127.0.0.1:2121/ --port 2121
echo 's3cr,et:pw' | $L server add ftp Priv 127.0.0.1 --port 2121 --user lanuser --password-stdin >/tmp/out 2>&1 && ok "server add ftp with login (password via stdin)" || { no "server add ftp with login"; cat /tmp/out; }
echo 'wrong' | $L server add ftp Bad 127.0.0.1 --port 2121 --user lanuser --password-stdin >/tmp/out 2>&1; has "wrong FTP password refused" "530"
chkfail "duplicate server name refused" $L server add ftp Anon 127.0.0.1 --port 2121
$L server list >/tmp/out; has "server list shows FTP host" "127.0.0.1"; has "server list shows HTTP url" "http://127.0.0.1:8080/"
grep -q "s3cr,et:pw" $HOME/.config/rclone/rclone.conf && no "password stored in clear" || ok "password not stored in clear text"

chkfail "link to /etc refused" $L link add bad Anon: /etc/lanflix
chk "link add (first link becomes active)" $L link add ftp Priv: ~/media-mount/ftp
chk "link add http" $L link add web Web: ~/media-mount/web
$L link list >/tmp/out; has "link list marks active" "\* ftp"

chk "mount (ftp, with login)" $L mount --timeout 30
ls ~/media-mount/ftp >/tmp/out; has "mounted folder lists Movies" "Movies"
head -c 4 "$HOME/media-mount/ftp/Movies/Some Film (2020)/film.mkv" | od -An -tx1 >/tmp/out; has "file readable through the mount" "1a 45 df a3"
chk "mount again is a no-op" $L mount
$L status >/tmp/out; has "status: healthy" "top-level folders"; has "status: Plex libraries" "Movies"; has "status flags missing library folder" "missing:"
$L status --json >/tmp/out; python3 -c "import json;d=json.load(open('/tmp/out'));assert d['healthy'] and d['rclone_pids']" && ok "status --json healthy" || no "status --json"
$L plex libraries >/tmp/out; has "plex libraries lists counts" "42"
chk "plex scan (mount healthy)" $L plex scan 1
[ -f /tmp/plex-refreshed ] && ok "Plex received the refresh" || no "Plex received the refresh"
chk "plex protect-trash" $L plex protect-trash
chk "unmount" $L unmount
mountpoint -q ~/media-mount/ftp && no "really unmounted" || ok "really unmounted"
pgrep -x rclone >/dev/null && no "rclone exited after unmount" || ok "rclone exited after unmount"
chkfail "plex scan refused while mount is down" $L plex scan 1

mkdir -p ~/media-mount/web && touch ~/media-mount/web/precious.txt
$L link use web >/dev/null; chkfail "mount over existing files refused" $L mount
[ -f ~/media-mount/web/precious.txt ] && ok "existing file untouched" || no "existing file untouched"
rm ~/media-mount/web/precious.txt
chk "mount http server" $L mount --timeout 30
ls ~/media-mount/web >/tmp/out; has "http mount lists folders" "TV Series"
chk "unmount http" $L unmount

chk "service install writes unit" $L service install --allow-other
grep -q "ExecStart=.*mount --foreground --allow-other" ~/.config/systemd/user/lanflix-mount.service && ok "unit ExecStart correct" || no "unit ExecStart correct"
echo "== $F failure(s)"
exit $F
