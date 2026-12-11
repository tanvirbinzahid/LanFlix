# Sourced by run-tests.sh. A JAMMED mount (2026-12-11 on the phone: rclone held
# 93,092 unanswered requests, every film froze, but folder listings still came
# from rclone's memory, so the health check said "healthy"). Simulated here
# by freezing rclone (SIGSTOP) and piling file lookups onto the mount.
echo "== jammed mount: detect, release, remount (real rclone + FUSE)"
JM="$HOME/media-mount/ftp"
$L mount --timeout 40 >/dev/null 2>&1
W0=$(python3 -c "import sys; sys.path.insert(0,'/app'); from app.rclone import fuse_waiting; print(fuse_waiting('$JM'))")
if [ "$W0" = "None" ]; then
  no "kernel FUSE counter readable (/sys/fs/fuse/connections not available)"
else
  ok "kernel FUSE counter readable (waiting=$W0)"
  RP=$(pgrep -x rclone | head -1)
  kill -STOP "$RP"
  for i in $(seq 1 40); do (ls "$JM/jam-probe-$i" >/dev/null 2>&1 &); done
  sleep 2
  W1=$(python3 -c "import sys; sys.path.insert(0,'/app'); from app.rclone import fuse_waiting; print(fuse_waiting('$JM'))")
  [ "${W1:-0}" -ge 30 ] 2>/dev/null && ok "frozen rclone: requests pile up (waiting=$W1)" || no "requests pile up (waiting=$W1)"
  LANFLIX_JAM_WAITING=20 timeout 20 $L status --json >/tmp/out 2>&1
  python3 -c "import json;d=json.load(open('/tmp/out'));h=d['health'];assert h['state']=='jammed' and not d['mount']['healthy'] and h['fuse_waiting']>=20,h" \
    && ok "status reports the jam (MOUNT STUCK, mount not healthy)" || { no "status reports the jam"; tail -3 /tmp/out; }
  LANFLIX_JAM_WAITING=20 timeout 20 $L dashboard --once >/tmp/out 2>&1; has "dashboard shows MOUNT STUCK + the counter" "MOUNT STUCK"
  : > "$LANFLIX_HOME/events.log"
  LANFLIX_JAM_WAITING=20 LANFLIX_TIMER_SCALE=0.05 $L watch >/tmp/watch-jam.log 2>&1 & WJ=$!
  waitfor 'grep -q "Mount stuck: rclone has not answered" "$LANFLIX_HOME/events.log"' 40 && ok "watcher noticed the jam" || { no "watcher noticed the jam"; tail -5 /tmp/watch-jam.log; }
  waitfor 'grep -q "Mount reset:" "$LANFLIX_HOME/events.log"' 90 && ok "watcher reset the mount" || { no "watcher reset the mount"; tail -5 "$LANFLIX_HOME/events.log"; tail -5 /tmp/watch-jam.log; }
  grep -q "Mount reset: stuck requests released" "$LANFLIX_HOME/events.log" && ok "stuck requests were released (FUSE abort)" || { no "FUSE abort released the requests"; grep "Mount reset" "$LANFLIX_HOME/events.log"; }
  waitfor '! pgrep -f "ls $JM/jam-probe" >/dev/null' 20 && ok "the stuck readers all returned" || no "stuck readers still hanging: $(pgrep -fc "jam-probe")"
  waitfor 'head -c 4 "$JM/Movies/Some Film (2020)/film.mkv" 2>/dev/null | od -An -tx1 | grep -q "1a 45 df a3"' 60 && ok "films readable again after the reset" || no "films readable again after the reset"
  kill -0 "$RP" 2>/dev/null && no "frozen rclone was left behind" || ok "frozen rclone was replaced"
  kill $WJ 2>/dev/null; wait $WJ 2>/dev/null
  # a jam already there when LANflix starts: `mount` must replace it, not stack
  # a second rclone on top of the frozen one
  RP=$(pgrep -x rclone | head -1); kill -STOP "$RP"
  for i in $(seq 41 80); do (ls "$JM/jam-probe-$i" >/dev/null 2>&1 &); done
  sleep 2
  LANFLIX_JAM_WAITING=20 timeout 90 $L mount --timeout 40 >/tmp/out 2>&1; has "mount replaces a stuck mount" "replaced a stuck mount"
  [ "$(pgrep -xc rclone)" = 1 ] && ok "exactly one rclone afterwards" || no "rclone count $(pgrep -xc rclone)"
  head -c 4 "$JM/Movies/Some Film (2020)/film.mkv" 2>/dev/null | od -An -tx1 | grep -q "1a 45 df a3" && ok "films readable after replacing" || no "films readable after replacing"
fi
