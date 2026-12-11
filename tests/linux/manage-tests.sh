# Sourced by run-tests.sh (after the jam tests: the ftp link "Priv:" is
# mounted at ~/media-mount/ftp). Source management against REAL rclone:
# a union is built with rclone, then changed only through lanflix.
echo "== sources: union members, edit, test, remove (real rclone config)"
rclone config create Mix union upstreams="Web:" >/dev/null 2>&1
up(){ rclone config show Mix | sed -n "s/^upstreams = //p"; }
chk "server include (into a union)" $L server include Priv --group Mix
[ "$(up)" = "Web: Priv:" ] && ok "union upstreams now 'Web: Priv:'" || no "union upstreams: '$(up)'"
rclone lsf Mix: --max-depth 1 >/tmp/out 2>&1; has "rclone reads the edited union" "Movies/"
chk "server exclude" $L server exclude Web --group Mix
[ "$(up)" = "Priv:" ] && ok "union upstreams now 'Priv:'" || no "union upstreams: '$(up)'"
$L server exclude Priv --group Mix >/tmp/out 2>&1; has "last member cannot be taken out" "at least one source"
chk "server test (reachable)" $L server test Web Priv
chk "server edit (same address, re-tested)" $L server edit Web http://127.0.0.1:8080/
$L server edit Web http://127.0.0.1:9/ >/tmp/out 2>&1; has "edit to a dead address refused" "Could not reach"
rclone config show Web | grep -q "url = http://127.0.0.1:8080/" && ok "refused edit left the config alone" || no "config changed by a refused edit"
$L server remove Priv >/tmp/out 2>&1; has "remove refused while a link uses it" "still used by link"
chk "server add Web2" $L server add http Web2 http://127.0.0.1:8080/
chk "include Web2" $L server include Web2 --group Mix
chk "server remove Web2" $L server remove Web2
rclone listremotes | grep -q "^Web2:" && no "Web2 still configured" || ok "Web2 deleted from rclone"
[ "$(up)" = "Priv:" ] && ok "Web2 taken out of the union first" || no "union after remove: '$(up)'"
$L server list >/tmp/out 2>&1; has "server list marks mounted sources" "mounted"

echo "== dashboard screens (live, keys sent through a terminal)"
(sleep 5; printf 2; sleep 3; printf 3; sleep 4; printf '\r'; sleep 3; printf 4; sleep 3; printf 5; sleep 2; printf a; sleep 1; printf '\033'; sleep 1; printf q) \
  | script -qfec "$L dashboard" /tmp/dash2.raw >/dev/null 2>&1; rc=$?
[ $rc -eq 0 ] && ok "dashboard with tabs quits cleanly on q" || no "dashboard exit code $rc"
tr -d '\033' < /tmp/dash2.raw > /tmp/dash2.txt
grep -aq "single source" /tmp/dash2.txt && ok "Sources tab shows the mount's source" || no "Sources tab"
grep -aq "Movies" /tmp/dash2.txt && ok "Browse tab lists the mount" || no "Browse tab lists the mount"
grep -aq "Some Film (2020)" /tmp/dash2.txt && ok "Browse opens a folder with Enter" || no "Browse opens a folder"
grep -aq "2 libraries" /tmp/dash2.txt && ok "Plex tab lists the 2 libraries" || no "Plex tab"
grep -aq "ADD LINK" /tmp/dash2.txt && ok "Links tab opens the add form" || no "Links add form"
rclone config delete Mix >/dev/null 2>&1
