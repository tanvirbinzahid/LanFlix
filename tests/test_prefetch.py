"""Play-aware prefetch + rclone read tuning (no network: pure planners and a
local file standing in for the mount)."""
import time

from app import prefetch as pf
from app import rclone

SESS = """<MediaContainer size="2">
<Video ratingKey="11" type="episode" title="Pilot" grandparentTitle="Dark" parentRatingKey="10" index="1"
 viewOffset="600000" duration="3600000">
 <Media bitrate="4000" duration="3600000"><Part file="/srv/media-mount/TV/Dark/S01E01.mkv" size="1800000000"/></Media>
 <Player title="Living Room TV" state="playing"/></Video>
<Video ratingKey="12" type="movie" title="Dune" viewOffset="0" duration="0">
 <Media><Part file="/other/disk/Dune.mkv" size="5"/></Media><Player product="Plex Web" state="paused"/></Video>
</MediaContainer>"""


def test_parse_sessions_and_labels():
    s = pf.parse_sessions(SESS)
    assert len(s) == 2
    ep = s[0]
    assert ep["player"] == "Living Room TV" and ep["state"] == "playing" and ep["index"] == 1
    assert pf.label(ep) == "Dark - Pilot" and pf.byte_rate(ep) == 500_000
    assert pf.position(ep) == 300_000_000                     # 10 min of 60 = 1/6 of the file
    assert pf.parse_sessions("<broken") == []


def test_plan_follows_viewer_and_seeks():
    ep = pf.parse_sessions(SESS)[0]
    pos = pf.position(ep)
    start, end = pf.plan(ep, None, 300, 1 << 30)              # 5 min of 0.5 MB/s = 150 MB
    assert start == pos + pf.PLAYER_GAP and end == pos + 150_000_000
    s2, _ = pf.plan(ep, pos + 90_000_000, 300, 1 << 30)       # continue where we left off
    assert s2 == pos + 90_000_000
    s3, _ = pf.plan(ep, pos - 50_000_000, 300, 1 << 30)       # viewer jumped ahead of us
    assert s3 == pos + pf.PLAYER_GAP
    s4, _ = pf.plan(ep, pos + 900_000_000, 300, 1 << 30)      # viewer jumped back
    assert s4 == pos + pf.PLAYER_GAP
    _, e5 = pf.plan(ep, None, 300, 64 << 20)                  # cache cap wins
    assert e5 == pos + (64 << 20)
    ep2 = dict(ep, offset_ms=3_590_000)                       # near the end: clamp to file size
    _, e6 = pf.plan(ep2, None, 300, 1 << 30)
    assert e6 == ep["size"]


def test_to_mount_path():
    assert pf.to_mount_path("/srv/media-mount/a b/c.mkv", "/srv/media-mount") == "/srv/media-mount/a b/c.mkv"
    assert pf.to_mount_path("/other/c.mkv", "/srv/media-mount") is None
    assert pf.to_mount_path("M:\\PLEX\\media-mount\\x.mkv", "M:\\PLEX\\media-mount") == "M:\\PLEX\\media-mount\\x.mkv"


def test_tick_reads_ahead_announces_and_tracks(tmp_path, monkeypatch):
    mount = tmp_path / "mnt"
    (mount / "TV").mkdir(parents=True)
    f = mount / "TV" / "ep.mkv"
    f.write_bytes(b"x" * (64 << 20))
    xml = SESS.replace("/srv/media-mount/TV/Dark/S01E01.mkv", str(f).replace("\\", "/")) \
              .replace('size="1800000000"', f'size="{64 << 20}"')
    events = []
    p = pf.Prefetcher(event=events.append)
    monkeypatch.setattr(pf, "STATE_FILE", tmp_path / "prefetch.json")
    monkeypatch.setattr(p, "settings", lambda: (300, 1 << 30, str(mount).replace("\\", "/")))
    monkeypatch.setattr(p, "fetch_sessions", lambda: pf.parse_sessions(xml))
    reads = []
    real = pf.Prefetcher._read
    monkeypatch.setattr(pf.Prefetcher, "_read", staticmethod(lambda path, s, e, budget_s: reads.append((s, e)) or real(path, s, e, budget_s)))
    p.tick()
    assert len(reads) == 1 and reads[0][1] == 64 << 20           # up to the end of the (small) file
    assert "Playing Dark - Pilot on Living Room TV" in events[0]
    st = pf.read_state()
    assert st["streams"][0]["cached_to"] == 64 << 20
    p.tick()                                                    # nothing new to read
    assert reads[-1][0] == reads[-1][1]
    monkeypatch.setattr(p, "fetch_sessions", lambda: [])        # playback ended
    p.tick()
    assert p.files == {} and pf.read_state()["streams"] == []


def test_slow_source_reported_once(monkeypatch):
    p = pf.Prefetcher()
    events = []
    p.event = events.append
    s = pf.parse_sessions(SESS)[0]
    st = {"next": pf.position(s) + 1000, "win_t": time.monotonic() - 60, "win_b": 0, "slow_said": False}
    p._judge_speed(s, st, 10_000_000)                          # 10 MB in 60 s = 0.17 MB/s < 0.5 needed
    assert st["slow_said"] and "Source too slow for Dark - Pilot" in events[0]
    st["win_t"] = time.monotonic() - 60
    p._judge_speed(s, st, 1)
    assert len(events) == 1


def test_read_tuning_args():
    full = {"read_streams": "4", "read_ahead": "256M", "vfs_cache_mode": "full"}
    assert rclone.read_tuning_args(full, (1, 76)) == ["--vfs-read-chunk-streams", "4", "--vfs-read-chunk-size",
                                                      "8M", "--vfs-read-ahead", "256M"]
    assert rclone.read_tuning_args(full, (1, 60)) == ["--vfs-read-ahead", "256M"]      # too old for streams
    assert rclone.read_tuning_args(dict(full, vfs_cache_mode="minimal"), (1, 76))[-1] == "8M"
    assert rclone.read_tuning_args(dict(full, read_streams="0", read_ahead="0"), (1, 76)) == []
