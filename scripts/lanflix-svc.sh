#!/bin/bash
# lanflix-svc start|stop|restart|status|logs [n]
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
mkdir -p "$D"

WPID=""
running() {
  WPID=""
  if [ -f "$PIDF" ]; then
    p=$(cat "$PIDF" 2>/dev/null)
    if [ -n "$p" ] && kill -0 "$p" 2>/dev/null; then WPID=$p; return 0; fi
  fi
  p=$(pgrep -f 'lanflix watch' 2>/dev/null | head -1)
  if [ -n "$p" ] && kill -0 "$p" 2>/dev/null; then WPID=$p; return 0; fi
  return 1
}

case "${1:-status}" in
start)
  if running; then echo "already running (pid $WPID)"; exit 0; fi
  cd "$HOME" || exit 1
  PLEXARG=""; [ -x "/usr/lib/plexmediaserver/Plex Media Server" ] && PLEXARG=--plex
  setsid nohup lanflix watch --mount $PLEXARG >>"$LOG" 2>&1 </dev/null &
  echo $! >"$PIDF"
  i=0
  while [ $i -lt 20 ]; do sleep 0.5; running && break; i=$((i+1)); done
  if running; then echo "started (pid $WPID)  log: $LOG"
  else echo "FAILED to start — last log lines:"; tail -n 15 "$LOG"; rm -f "$PIDF"; exit 1; fi
  ;;
stop)
  if running; then
    p=$WPID; kill "$p" 2>/dev/null
    i=0
    while [ $i -lt 20 ]; do kill -0 "$p" 2>/dev/null || break; sleep 0.5; i=$((i+1)); done
    kill -0 "$p" 2>/dev/null && kill -9 "$p" 2>/dev/null
    echo "watcher stopped (pid $p)"
  else
    echo "watcher not running"
  fi
  rm -f "$PIDF"
  lanflix plex stop          # graceful: Plex closes its database first
  lanflix unmount
  ;;
restart) "$0" stop >/dev/null 2>&1; sleep 1; exec "$0" start ;;
status)
  if running; then echo "watcher running (pid $WPID)"; else echo "watcher stopped"; fi
  lanflix status >/dev/null 2>&1 && echo "mount healthy" || echo "mount NOT healthy"
  ;;
logs) tail -n "${2:-40}" "$LOG" 2>/dev/null || echo "no log yet at $LOG" ;;
*) echo "usage: lanflix-svc start|stop|restart|status|logs [n]"; exit 2 ;;
esac
