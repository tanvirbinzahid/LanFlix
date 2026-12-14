# Sourced by run-tests.sh (after manage-tests: the ftp link is mounted, fake
# Plex runs outside the watcher). Keep-alive and auto-heal with REAL
# processes: a frozen watcher, a deliberate unmount, the Services screen.
echo "== keep-alive: hung watcher, deliberate unmount, services screen (real processes)"
export LANFLIX_HANG_S=20
MNT="$HOME/media-mount/ftp"
mounted(){ grep -q " $MNT " /proc/mounts; }
hb_age(){ echo $(( $(date +%s) - $(stat -c %Y "$LANFLIX_HOME/watch.heartbeat" 2>/dev/null || echo 0) )); }
chk "lanflix-svc start (hang limit 20 s)" lanflix-svc start
waitfor '[ "$(hb_age)" -lt 10 ]' 30 && ok "watcher writes a heartbeat" || no "watcher heartbeat (age $(hb_age)s)"
W=$(pgrep -f "lanflix watch" | head -1)

(sleep 6; printf 2; sleep 5; printf ':'; sleep 2; printf '\033'; sleep 1; printf '?'; sleep 1; printf x; sleep 1; printf q) \
  | script -qfec "$L dashboard" /tmp/dash3.raw >/dev/null 2>&1; rc=$?
tr -d '\033' < /tmp/dash3.raw > /tmp/dash3.txt
[ $rc -eq 0 ] && ok "dashboard (services, menu, help) quits cleanly" || no "dashboard exit code $rc"
grep -aq "LANflix watcher" /tmp/dash3.txt && ok "Services screen lists the watcher" || no "Services screen lists the watcher"
grep -aq "rclone mount" /tmp/dash3.txt && ok "Services screen lists the mount" || no "Services screen lists the mount"
python3 -c "import sys; sys.path.insert(0,'/app'); from app import services; w=services.list_services({})[0]; print(w); assert w['state']=='ok' and 'kept alive by lanflix-svc' in w['detail'] and w['pid']" >/tmp/out 2>&1 \
  && ok "Services: watcher running, kept alive by lanflix-svc" || { no "Services: watcher + keep-alive"; tail -3 /tmp/out; }
grep -aq "watcher heals" /tmp/dash3.txt && ok "dashboard leaves healing to the running watcher" || no "dashboard hand-over (watcher heals)"
grep -aq "Restart the watcher" /tmp/dash3.txt && ok "':' opens the actions menu" || no "actions menu"
grep -aq "EVERYWHERE" /tmp/dash3.txt && ok "'?' opens the help" || no "help popup"

$L unmount >/dev/null 2>&1
mounted && no "unmount" || ok "unmounted on purpose while the watcher runs"
sleep 25
mounted && no "watcher remounted a deliberate unmount" || ok "watcher respects a deliberate unmount (25 s)"
$L mount --timeout 40 >/dev/null 2>&1; mounted && ok "mount clears the stop" || no "mount clears the stop"

kill -STOP "$W"
waitfor 'grep -q "watcher hung" "$LANFLIX_HOME/watch.log"' 90 && ok "frozen watcher noticed (no heartbeat for 20 s)" || { no "frozen watcher noticed"; tail -4 "$LANFLIX_HOME/watch.log"; }
waitfor 'P=$(pgrep -f "lanflix watch" | head -1); [ -n "$P" ] && [ "$P" != "$W" ]' 40 && ok "a new watcher replaced the hung one" || no "new watcher after hang"
kill -0 "$W" 2>/dev/null && no "hung watcher left behind" || ok "the hung watcher was killed"
waitfor '[ "$(hb_age)" -lt 10 ]' 30 && ok "the new watcher beats" || no "new watcher heartbeat"
lanflix-svc status >/tmp/out; has "svc status shows the heartbeat" "last heartbeat"; has "svc status counts hangs" "of which hung: 1"
# scheduled restart: set from another process 1 min ahead; the running watcher
# picks it up and restarts the real mount at that minute
RP0=$(pgrep -f "rclone mount" | head -1)
AT=$(date -d "+1 min" +%H:%M)
$L schedule set daily "$AT" --what mount --wait 0 >/tmp/out 2>&1; has "schedule set (daily $AT)" "daily $AT · mount"
waitfor 'grep -q "Scheduled restart ($AT): restarting mount" "$LANFLIX_HOME/events.log"' 150 \
  && ok "watcher ran the scheduled restart at $AT" || { no "scheduled restart at $AT"; tail -5 "$LANFLIX_HOME/events.log"; }
waitfor 'grep -q "scheduled restart: ok" "$LANFLIX_HOME/events.log"' 90 && ok "scheduled restart finished ok" || no "scheduled restart result"
RP1=$(pgrep -f "rclone mount" | head -1)
[ -n "$RP1" ] && [ "$RP1" != "$RP0" ] && mounted && ok "mount restarted (rclone $RP0 -> $RP1) and up" || no "mount restarted ($RP0 -> $RP1)"
sleep 25
[ "$(grep -c "Scheduled restart ($AT): restarting" "$LANFLIX_HOME/events.log")" = 1 ] && ok "ran once for that slot" || no "ran more than once"
$L schedule off >/dev/null; $L schedule >/tmp/out; has "schedule off" "scheduled restart: off"

# restart replaces only the watcher: mount and Plex stay up, nothing marked stopped
P0=$(pgrep -f "lanflix watch" | head -1)
chk "lanflix-svc restart" lanflix-svc restart
P1=$(pgrep -f "lanflix watch" | head -1)
[ -n "$P1" ] && [ "$P1" != "$P0" ] && ok "restart: a new watcher runs" || no "restart: new watcher ($P0 -> $P1)"
mounted && ok "restart: the mount stayed up" || no "restart: the mount stayed up"
[ ! -e "$LANFLIX_HOME/mount.user-stopped" ] && [ ! -e "$LANFLIX_HOME/plex.user-stopped" ] && ok "restart: nothing marked as stopped on purpose" || no "restart left stop markers"
chk "lanflix-svc stop" lanflix-svc stop
[ -e "$LANFLIX_HOME/mount.user-stopped" ] && ok "stop: mount marked stopped on purpose" || no "stop: mount marker"
lanflix-svc start >/dev/null; sleep 2
[ ! -e "$LANFLIX_HOME/mount.user-stopped" ] && ok "start: clears the stop" || no "start: clears the stop"
waitfor 'mounted' 60 && ok "start: watcher mounts again" || no "start: watcher mounts again"
chk "lanflix-svc stop (again)" lanflix-svc stop
unset LANFLIX_HANG_S
$L mount --timeout 40 >/dev/null 2>&1      # later tests expect the mount
# no watcher now: the dashboard heals by itself
(sleep 6; printf q) | script -qfec "$L dashboard" /tmp/dash4.raw >/dev/null 2>&1
grep -aq "AUTO-HEAL" /tmp/dash4.raw && ok "no watcher: dashboard shows AUTO-HEAL" || no "dashboard AUTO-HEAL without watcher"
grep -q "Dashboard: no watcher running - the dashboard heals" "$LANFLIX_HOME/events.log" && ok "no watcher: dashboard took over healing (event)" || no "dashboard took over healing"
