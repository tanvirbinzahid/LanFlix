#!/bin/bash
# lanflix-svc start|stop|restart|status|logs [n]   (restart = the watcher only)
# Service manager for systems WITHOUT systemd (Android chroot, containers).
# Runs `lanflix watch --mount` in the background: keeps the media mount up,
# auto-heals it, starts/watches Plex and guards the Plex trash setting.
# With systemd use `lanflix service install --enable` instead.
set -u
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export HOME=${HOME:-/root} LANG=C.UTF-8
D=${LANFLIX_HOME:-$HOME/.config/lanflix}
PIDF=$D/watch.pid
LOG=$D/watch.log
HB=$D/watch.heartbeat
HANG=${LANFLIX_HANG_S:-300}
mkdir -p "$D"

WPID=""
running() {
  WPID=""
  if [ -f "$PIDF" ]; then
    p=$(cat "$PIDF" 2>/dev/null)
    if [ -n "$p" ] && kill -0 "$p" 2>/dev/null; then WPID=$p; return 0; fi
  fi
  p=$(pgrep -f 'lanflix-svc(.sh)? _loop|lanflix watch' 2>/dev/null | head -1)
  if [ -n "$p" ] && kill -0 "$p" 2>/dev/null; then WPID=$p; return 0; fi
  return 1
}

hb_age() {   # seconds since the watcher last beat (empty: no heartbeat yet)
  [ -f "$HB" ] || return 0
  m=$(stat -c %Y "$HB" 2>/dev/null) || return 0
  echo $(( $(date +%s) - m ))
}

# Keep-alive: the watcher is restarted if it exits (crash, OOM kill) or HANGS
# (alive but no heartbeat for $HANG s - e.g. stuck on a dead disk or mount).
# Backoff 5 s .. 5 min; reset after it stayed up 10 min.
loop() {
  child=""
  trap '[ -n "$child" ] && kill "$child" 2>/dev/null; wait "$child" 2>/dev/null; exit 0' TERM INT
  delay=5
  while :; do
    started=$(date +%s)
    lanflix watch --mount "$@" &
    child=$!
    hung=""
    while kill -0 "$child" 2>/dev/null; do
      sleep 10 & wait $!
      kill -0 "$child" 2>/dev/null || break
      [ $(( $(date +%s) - started )) -lt "$HANG" ] && continue
      age=$(hb_age)
      if [ -n "$age" ] && [ "$age" -ge "$HANG" ]; then
        hung=$age
        echo "$(date '+%Y-%m-%d %H:%M:%S')  watcher hung (no heartbeat for ${age}s) - killing it"
        kill "$child" 2>/dev/null
        i=0; while [ $i -lt 10 ] && kill -0 "$child" 2>/dev/null; do sleep 1; i=$((i+1)); done
        kill -9 "$child" 2>/dev/null
        break
      fi
    done
    if [ -n "$hung" ] && kill -0 "$child" 2>/dev/null; then
      # stuck inside the kernel: SIGKILL is pending and ends it the moment it
      # wakes, so a new watcher is safe - don't block on wait for it
      rc=137
    else
      wait "$child"; rc=$?
    fi
    child=""
    [ $(( $(date +%s) - started )) -ge 600 ] && delay=5
    [ -n "$hung" ] && delay=5
    echo "$(date '+%Y-%m-%d %H:%M:%S')  watcher exited (rc=$rc) - restarting in ${delay}s"
    sleep "$delay" & wait $!
    delay=$(( delay * 2 )); [ $delay -gt 300 ] && delay=300
  done
}

case "${1:-status}" in
_loop) shift; loop "$@" ;;
start)
  # starting the service means "I want it running": forget an earlier stop
  # (restart keeps them - a mount stopped on purpose stays down)
  [ -n "${LANFLIX_KEEP_STOPS:-}" ] || rm -f "$D/mount.user-stopped" "$D/plex.user-stopped"
  if running; then echo "already running (pid $WPID)"; exit 0; fi
  cd "$HOME" || exit 1
  PLEXARG=""; [ -x "${LANFLIX_PMS_HOME:-/usr/lib/plexmediaserver}/Plex Media Server" ] && PLEXARG=--plex
  setsid nohup bash "$0" _loop $PLEXARG >>"$LOG" 2>&1 </dev/null &
  echo $! >"$PIDF"
  i=0
  while [ $i -lt 20 ]; do sleep 0.5; running && break; i=$((i+1)); done
  if running; then echo "started (pid $WPID)  log: $LOG"
  else echo "FAILED to start — last log lines:"; tail -n 15 "$LOG"; rm -f "$PIDF"; exit 1; fi
  ;;
stop|stop-watcher)
  # stop-watcher (used by restart) replaces only the watcher; stop also
  # stops Plex and the mount - and marks them "stopped on purpose" so no
  # healer brings them back until `start`.
  if running; then
    p=$WPID; kill "$p" 2>/dev/null          # the keep-alive loop stops its watcher too
    i=0
    while [ $i -lt 20 ]; do kill -0 "$p" 2>/dev/null || break; sleep 0.5; i=$((i+1)); done
    kill -0 "$p" 2>/dev/null && kill -9 "$p" 2>/dev/null
    echo "watcher stopped (pid $p)"
  else
    echo "watcher not running"
  fi
  # a watcher left over from an older version / a killed loop
  for q in $(pgrep -f 'lanflix watch' 2>/dev/null); do kill "$q" 2>/dev/null; done
  rm -f "$PIDF"
  if [ "$1" = stop ]; then
    lanflix plex stop          # graceful: Plex closes its database first
    lanflix unmount
  fi
  ;;
restart) "$0" stop-watcher >/dev/null 2>&1; sleep 1; LANFLIX_KEEP_STOPS=1 exec "$0" start ;;
status)
  if running; then echo "watcher running (pid $WPID)"; else echo "watcher stopped"; fi
  a=$(hb_age); [ -n "$a" ] && echo "last heartbeat ${a}s ago (restarted if over ${HANG}s)"
  n=$(grep -c "watcher exited" "$LOG" 2>/dev/null); [ "${n:-0}" -gt 0 ] && echo "watcher restarts so far: $n (lanflix-svc logs)"
  h=$(grep -c "watcher hung" "$LOG" 2>/dev/null); [ "${h:-0}" -gt 0 ] && echo "of which hung: $h"
  lanflix status >/dev/null 2>&1 && echo "mount healthy" || echo "mount NOT healthy"
  ;;
logs) tail -n "${2:-40}" "$LOG" 2>/dev/null || echo "no log yet at $LOG" ;;
*) echo "usage: lanflix-svc start|stop|restart|status|logs [n]"; exit 2 ;;
esac
