# Sourced by run-tests.sh (needs its helpers ok/no/chk/has/waitfor, $L, $FP = fake Plex pid).
# Intelligent supervision: tuning, responsiveness + busy cause, metadata refresh
# that survives restarts, crash recovery, deliberate stop, watcher keep-alive.

echo "== intelligent supervision: tuning, responsiveness, busy cause"
# fresh fake Plex: the plain `watch` test above already tuned the old one
kill "$FP" 2>/dev/null; wait "$FP" 2>/dev/null; sleep 0.3
python3 /srv/fakeplex.py "$HOME/media-mount/ftp" & FP=$!; sleep 0.5
grep -q "Plex tuning for a network library: tuned" "$LANFLIX_HOME/events.log" && ok "plain watch also tuned Plex" || no "plain watch also tuned Plex"
evc() { n=$(grep -c -- "$1" "$LANFLIX_HOME/events.log" 2>/dev/null); echo "${n:-0}"; }
$L plex tune >/tmp/out; has "plex tune shows what would change" "change"; has "plex tune sees the hourly scan" "3600"
chk "plex tune --apply" $L plex tune --apply
grep -q "pref ScheduledLibraryUpdateInterval=43200" /tmp/plex-calls && ok "scan interval set to 12 h" || no "scan interval set to 12 h"
grep -q "pref ButlerTaskDeepMediaAnalysis=0" /tmp/plex-calls && ok "nightly deep analysis turned off" || no "nightly deep analysis turned off"
grep -q "pref FSEventLibraryUpdatesEnabled=0" /tmp/plex-calls && ok "file-change scans turned off" || no "file-change scans turned off"
$L plex tune >/tmp/out; has "plex tune: already tuned afterwards" "already tuned"
$L doctor >/tmp/out; has "doctor: Plex responsiveness fast" "responsiveness: fast"
has "doctor reports: video conversion off" "video conversion: off"
grep -q "pref TranscoderCanOnlyRemuxVideo" /tmp/plex-calls && no "tuning must not touch the conversion switch" || ok "tuning leaves the conversion switch alone"
chk "plex convert on" $L plex convert on
grep -q "pref TranscoderCanOnlyRemuxVideo=0" /tmp/plex-calls && ok "video conversion switched back on" || no "video conversion switched back on"
$L plex convert >/tmp/out; has "plex convert shows on" "conversion: on"
$L doctor >/tmp/out; grep -q "video conversion: off" /tmp/out && no "doctor still says off after convert on" || ok "doctor quiet once conversion is on"
cat > /tmp/fake-activities.xml <<'XML'
<MediaContainer size="2"><Activity uuid="s1" type="library.update.section" title="Scanning TV SERIES" subtitle="Stargate" progress="75"><Context librarySectionID="2"/></Activity><Activity uuid="m1" type="library.update.item.metadata" title="Updating Metadata" subtitle="Dune" progress="49"></Activity></MediaContainer>
XML
echo 2 > /tmp/fake-slow
$L doctor >/tmp/out; has "doctor: busy, with the cause" "responsiveness: busy"; has "doctor names what Plex is doing" "Scanning TV SERIES, Updating Metadata"
rm -f /tmp/fake-slow /tmp/fake-activities.xml
chk "plex refresh --metadata" $L plex refresh 1 --metadata
grep -q "refresh /library/sections/1/refresh force" /tmp/plex-calls && ok "Plex got a full metadata refresh" || no "Plex got a full metadata refresh"
[ -f "$LANFLIX_HOME/plex-refresh.json" ] && ok "metadata refresh remembered for resume" || no "metadata refresh remembered for resume"

echo "== crash recovery + watcher keep-alive (real processes, timers x0.1)"
kill "$FP" 2>/dev/null; wait "$FP" 2>/dev/null; sleep 0.5
mkdir -p "$HOME/pms" && cp /srv/fakeplex.py "$HOME/pms/Plex Media Server" && chmod 755 "$HOME/pms/Plex Media Server"
echo "$HOME/media-mount/ftp" > /tmp/fakeplex-mount
export LANFLIX_PMS_HOME=$HOME/pms LANFLIX_TIMER_SCALE=0.1 LANFLIX_PLEX_LOG="$HOME/pms/Logs/Plex Media Server.log"
plexup() { curl -s -m 2 "http://127.0.0.1:32400/identity?X-Plex-Token=testtoken" | grep -q fake; }
refreshes() { n=$(grep -c "refresh /library/sections/1/refresh force" /tmp/plex-calls 2>/dev/null); echo "${n:-0}"; }
recoveries() { evc "Plex is not running - starting it"; }
t0=$(evc "Plex tuning for a network library: tuned"); r0=$(evc "resumed the metadata")
chk "lanflix-svc start" lanflix-svc start
waitfor plexup 40 && ok "watcher started Plex (it owns Plex: --plex)" || { no "watcher started Plex"; tail -8 "$LANFLIX_HOME/watch.log"; }
pgrep -x "Plex Media Serv" >/dev/null && ok "Plex process found by name" || no "Plex process found by name"
sleep 3; [ "$(recoveries)" = 0 ] && ok "no false crash recovery while Plex runs" || no "false crash recovery while Plex runs"
waitfor '[ "$(evc "Plex tuning for a network library: tuned")" -gt "$t0" ]' 40 && ok "watcher tuned the (fresh) Plex by itself" || no "watcher tuned Plex by itself"
# Plex started after the refresh was requested -> the watcher re-issues it
waitfor '[ "$(evc "resumed the metadata")" -gt "$r0" ]' 40 && ok "refresh re-issued: Plex is newer than the request" || no "refresh re-issued on start"
sleep 2; r1=$(evc "resumed the metadata"); n0=$(refreshes)
pkill -9 -x "Plex Media Serv"; sleep 1
plexup && no "Plex is down after kill -9" || ok "Plex is down after kill -9 (crash)"
waitfor 'grep -q "Plex is not running - starting it" "$LANFLIX_HOME/events.log"' 40 && ok "crash noticed" || { no "crash noticed"; tail -5 "$LANFLIX_HOME/events.log"; }
waitfor plexup 40 && ok "crashed Plex is serving again" || no "crashed Plex is serving again"
waitfor '[ "$(evc "resumed the metadata")" -gt "$r1" ] && [ "$(refreshes)" -gt "$n0" ]' 40 && ok "artwork refresh resumed after the crash" || { no "artwork refresh resumed after the crash"; tail -5 "$LANFLIX_HOME/events.log"; }
cat > /tmp/fake-activities.xml <<'XML'
<MediaContainer size="1"><Activity uuid="s1" type="library.update.section" title="Scanning TV SERIES" subtitle="Stargate" progress="75"><Context librarySectionID="2"/></Activity></MediaContainer>
XML
echo 2 > /tmp/fake-slow
waitfor 'grep -q "Plex is slow (database .*busy with: Scanning TV SERIES" "$LANFLIX_HOME/events.log"' 60 && ok "slow Plex reported with its cause" || { no "slow Plex reported with its cause"; tail -5 "$LANFLIX_HOME/events.log"; }
grep -q "Plex hung" "$LANFLIX_HOME/events.log" && no "busy Plex was restarted" || ok "busy Plex is NOT restarted"
rm -f /tmp/fake-slow /tmp/fake-activities.xml
waitfor 'grep -q "Plex responsive again" "$LANFLIX_HOME/events.log"' 60 && ok "recovery to fast reported" || no "recovery to fast reported"
# playback needs DB writes: a refresh holding the write lock must give way
PLOG="$HOME/pms/Logs"
mkdir -p "$PLOG"; touch "$PLOG/Plex Media Server.log"
$L plex refresh 1 --metadata >/dev/null
cat > /tmp/fake-activities.xml <<'XML'
<MediaContainer size="1"><Activity uuid="m1" type="library.update.item.metadata" title="Updating Metadata" subtitle="Dune" progress="49"></Activity></MediaContainer>
XML
sleep 8
plog() { echo "$(LC_ALL=C date '+%b %d, %Y %H:%M:%S').384 [1] $1" >> "$PLOG/Plex Media Server.log"; }
cancels() { n=$(grep -c "cancel /library/sections/all/refresh" /tmp/plex-calls 2>/dev/null); echo "${n:-0}"; }
c0=$(cancels)
plog "ERROR - Waited over 10 seconds for a busy database; giving up."
waitfor 'grep -q "nobody is watching, so it carries on" "$LANFLIX_HOME/events.log"' 40 && ok "busy database, nobody there: the work carries on" || { no "busy database, nobody there: carries on"; tail -4 "$LANFLIX_HOME/events.log"; }
[ "$(cancels)" = "$c0" ] && ok "nothing was cancelled for nobody" || no "work was cancelled with nobody there"
plog "DEBUG - Request: [192.168.0.9:5011 (Subnet)] POST /playQueues?type=video (2 live) #1 (token)"
plog "ERROR - Waited over 10 seconds for a busy database; giving up."
waitfor 'grep -q "Paused the background work" "$LANFLIX_HOME/events.log"' 40 && ok "blocked writes (playback error) pause the refresh" || { no "blocked writes pause the refresh"; tail -4 "$LANFLIX_HOME/events.log"; }
grep -q "cancel /library/sections/all/refresh" /tmp/plex-calls && ok "Plex was told to cancel the refresh" || no "Plex was told to cancel the refresh"
grep -q '"paused": true' "$LANFLIX_HOME/plex-refresh.json" && ok "refresh kept, marked paused (continues at night)" || no "refresh marked paused"
$L doctor >/tmp/out; has "doctor: writes failing" "FAILING"; has "doctor: refresh paused" "paused so playback works"
rm -f /tmp/fake-activities.xml
# a play refused because conversion is off (picture subtitles) -> fixed within seconds
echo "$(LC_ALL=C date '+%b %d, %Y %H:%M:%S').571 [5] DEBUG - [Req#23b3/Transcode] Streaming Resource: Reached Decision id=879074 codes=(General=2000,Neither direct play nor conversion is available. Direct Play=3000,App cannot direct play this item. Transcode=4010,This item cannot be played at this time. The server has reached its configured limit for maximum simultaneous video transcodes.)" >> "$PLOG/Plex Media Server.log"
waitfor 'grep -q "Baby (2015) was refused: its PGS picture subtitles .*Switched its subtitles off - press play again" "$LANFLIX_HOME/events.log"' 20 && ok "refused play (picture subtitles) explained + fixed within seconds" || { no "refused play fixed"; tail -4 "$LANFLIX_HOME/events.log"; }
grep -q "subs off part 1596640" /tmp/plex-calls && ok "Plex told: subtitles off for that item" || no "Plex told: subtitles off"
grep -q "pref logDebug=1" /tmp/plex-calls && ok "tuning keeps Plex's decision log on (logDebug=1)" || no "logDebug tuned"
$L plex refresh --cancel >/dev/null; [ -f "$LANFLIX_HOME/plex-refresh.json" ] && no "refresh --cancel forgets it" || ok "refresh --cancel forgets it"
$L plex stop >/dev/null 2>&1
sleep 12
pgrep -x "Plex Media Serv" >/dev/null && no "deliberate stop was undone" || ok "deliberate 'plex stop' respected (not restarted)"
$L plex start >/tmp/out 2>&1; waitfor plexup 30 && ok "plex start clears the stop" || no "plex start clears the stop"
W=$(pgrep -f "lanflix watch" | head -1)
kill -9 "$W"
waitfor 'P=$(pgrep -f "lanflix watch" | head -1); [ -n "$P" ] && [ "$P" != "$W" ]' 40 && ok "keep-alive restarted the killed watcher" || no "keep-alive restarted the killed watcher"
lanflix-svc status >/tmp/out; has "svc status counts watcher restarts" "restarts so far: 1"
chk "lanflix-svc stop" lanflix-svc stop
sleep 1
pgrep -f "lanflix watch|lanflix-svc _loop" >/dev/null && no "stop left a watcher/loop behind" || ok "stop ends loop + watcher"
pgrep -x "Plex Media Serv" >/dev/null && no "stop left Plex running" || ok "stop also stops Plex"
echo "-- events written by the watcher:"; sed 's/^/        /' "$LANFLIX_HOME/events.log" | tail -14
unset LANFLIX_PMS_HOME LANFLIX_TIMER_SCALE LANFLIX_PLEX_LOG
python3 /srv/fakeplex.py "$HOME/media-mount/ftp" & FP=$!; sleep 0.5
$L mount --timeout 40 >/dev/null 2>&1
