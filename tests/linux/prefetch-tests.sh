# Sourced by run-tests.sh. Real rclone FTP mount, full cache, a 96 MB "film" that
# the fake Plex reports as playing: bytes must land in rclone's cache AHEAD of
# the viewer, and follow a seek. Also checks the parallel-chunk mount flags.
echo "== play-aware prefetch + parallel reads (real rclone)"
chk "cache mode full" $L settings set vfs_cache_mode full
chk "read_ahead 64M" $L settings set read_ahead 64M
chk "prefetch 2m" $L settings set prefetch_ahead 2m
chkfail "read_streams rejects 3" $L settings set read_streams 3
chk "read_streams 4" $L settings set read_streams 4
chk "remount with the new options" $L remount --timeout 40
ARGS=$(pgrep -a rclone | head -1)
echo "$ARGS" | grep -q -- "--vfs-read-chunk-streams 4 --vfs-read-chunk-size 8M" && ok "rclone pulls with 4 parallel chunk streams" || { no "parallel chunk streams flag"; echo "        $ARGS"; }
echo "$ARGS" | grep -q -- "--vfs-read-ahead 64M" && ok "rclone disk read-ahead 64M (full cache)" || no "read-ahead flag"
echo "$ARGS" | grep -q -- "--timeout 60s --contimeout 15s" && ok "rclone gives up on a silent source (timeout 60s, connect 15s)" || { no "timeout flags"; echo "        $ARGS"; }
BIG="$HOME/media-mount/ftp/Movies/Big Film (2021)/big.mkv"
CF="$LANFLIX_HOME/.rclone-cache/vfs/Priv/Movies/Big Film (2021)/big.mkv"
cached_kb() { du -k "$CF" 2>/dev/null | cut -f1; }
sess() {  # $1 = viewOffset ms (of 600000)
cat > /tmp/fake-sessions.xml <<XML
<MediaContainer size="1"><Video ratingKey="77" type="movie" title="Big Film" viewOffset="$1" duration="600000">
<Media bitrate="1000" duration="600000"><Part file="$BIG" size="100663296"/></Media>
<Player title="Test TV" state="playing"/></Video></MediaContainer>
XML
}
sess 60000
$L watch > /tmp/watch-pf.log 2>&1 & WP=$!
waitfor 'grep -q "Playing Big Film on Test TV: reading 2 min ahead" "$LANFLIX_HOME/events.log"' 30 && ok "play request noticed and announced" || { no "play request noticed"; tail -5 /tmp/watch-pf.log; }
waitfor '[ "$(cached_kb)" -ge 20000 ]' 40 && ok "data cached ahead of the viewer ($(cached_kb) KB on disk)" || { no "data cached ahead ($(cached_kb) KB)"; tail -5 /tmp/watch-pf.log; }
python3 - <<'PY' && ok "cache position is ahead of the viewer" || no "cache position ahead of the viewer"
import json, os
st = json.load(open(os.path.expanduser("~/.config/lanflix/prefetch.json")))
r = st["streams"][0]
assert r["cached_to"] - r["pos"] >= 20 << 20, r
PY
$L streams >/tmp/out; has "lanflix streams shows the lead" "Big Film: cached"
# root cause of the 2026-12-09 freeze: the watcher must never hold a mount file
# open (children inherit it; closing it there waits on rclone)
held=0; for i in 1 2 3 4 5 6; do n=$(ls -l /proc/$WP/fd 2>/dev/null | grep -c "media-mount"); held=$((held + n)); sleep 0.5; done
[ "$held" = 0 ] && ok "watcher holds no movie file open while prefetching (reads run in dd)" || no "watcher held mount files open ($held samples)"
# rclone's own read-ahead (64M + parallel chunks) has filled the file to its END
# by now, so a jump forward is already cached; jump BACK to the uncached start.
k0=$(cached_kb); sess 0
waitfor '[ "$(cached_kb)" -ge $((k0 + 6000)) ]' 40 && ok "seek back followed: new range cached ($k0 -> $(cached_kb) KB)" || no "seek followed ($(cached_kb) KB, was $k0)"
rm -f /tmp/fake-sessions.xml
waitfor 'python3 -c "import json,os; assert not json.load(open(os.path.expanduser(\"~/.config/lanflix/prefetch.json\")))[\"streams\"]"' 20 && ok "playback end clears the stream" || no "playback end clears the stream"
kill $WP 2>/dev/null; wait $WP 2>/dev/null
