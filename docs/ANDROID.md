# LANflix on Android — step by step

Turn a rooted Android phone into a 24/7 Plex server. Plex, rclone and LANflix
run in **Ubuntu**, which lives in a folder on the phone (a *chroot*) and runs
next to Android. You talk to it through the **Termux** app, either on the phone
or over SSH from a PC.

```
Android ─ Termux app ─┬─ ~/lanflix …        run a LANflix command inside Ubuntu
                      ├─ ~/ubuntu-shell     open a shell inside Ubuntu
                      ├─ ~/lanflix-service  background service: mount + auto-heal + Plex
                      └─ ~/lanflix-update   update LANflix from GitHub
```

## 1. What you need (one time)

| | |
|---|---|
| Phone | ARM64 (any phone from the last ~8 years), **rooted with Magisk** |
| Storage | ~5 GB for Ubuntu + Plex, plus room for Plex artwork (tens of GB for big libraries) and the stream cache. An SD card *formatted as internal storage* works well for Plex data. |
| Apps | [Termux](https://f-droid.org/packages/com.termux/) and [Termux:Boot](https://f-droid.org/packages/com.termux.boot/), **both from F-Droid** (the Play Store Termux is outdated and will not work) |

Then on the phone:

1. Open **Termux:Boot** once (that's all it needs, so it can start LANflix after a reboot).
2. Android Settings → Apps → **Termux** → Battery → **Unrestricted** (otherwise Android kills it).
3. Give the phone a **fixed IP** on your router (DHCP reservation), so the address never moves.

## 2. Install

Open **Termux** and type:

```bash
pkg update                 # first time only: refresh Termux's package lists (answer y / Enter)
pkg install git
git clone https://github.com/tanvirbinzahid/LanFlix.git
bash LanFlix/android/setup-android.sh
```

When Magisk asks whether Termux may use root, tap **Grant** (tick "remember").

The setup takes 5–15 minutes and does everything:

- downloads Ubuntu 24.04 and checks its checksum;
- updates Ubuntu, installs git, python, rclone, FUSE and Plex Media Server
  (if a package install fails it updates/upgrades Ubuntu and tries again);
- installs LANflix and the Termux commands `~/lanflix`, `~/lanflix-service`,
  `~/lanflix-update`, `~/ubuntu-shell`, plus the boot hook.

It is safe to run again at any time; your settings and Plex data stay.

**Plex data on an SD card** (recommended for big libraries; the card must be
*formatted as internal storage*):

```bash
ls /mnt/expand/                                       # shows the card's id, e.g. d9c7498f-…
PLEX_DATA=/mnt/expand/<id>/lanflix-plex bash LanFlix/android/setup-android.sh
```

The choice is remembered (`~/.lanflix-android.conf`) for later runs.

**Keep Plex's database on internal storage** (strongly recommended with an SD
card): an SD card is slow at the small random reads a database does, so pages
take 10–20 s whenever Plex's database isn't in memory. Artwork stays on the
card; only the database (~1–2 GB) moves:

```bash
~/lanflix-service stop
PLEX_DATA=/mnt/expand/<id>/lanflix-plex PLEX_DB=/data/lanflix-plexdb bash LanFlix/android/setup-android.sh
~/lanflix-service start
```

Measured on a Redmi Note 7 Pro (17,000 movies, memory cache cleared): Movies
page 23 s → 0.4 s, search 16 s → 0.8 s, home screen 15 s → 0.1 s. If the
database folder can't be attached, LANflix refuses to start Plex rather than
open the old copy.

## 3. First-time configuration

Still in Termux:

```bash
~/lanflix setup              # wizard: add your ISP media server, choose the folder → use /srv/media-mount
~/lanflix-service start      # mount + auto-heal + Plex, in the background
~/lanflix dashboard          # live status; press q to leave
```

Then on any device open `http://<phone-ip>:32400/web` and **sign in with your
Plex account** once. That claims the server, and every Plex app on your account
sees it from then on. Add libraries in Plex Web, pointing them at folders under
`/srv/media-mount`, or from the CLI (section 5).

## 4. Everyday use: getting to the CLI

### On the phone

Open **Termux**. You are in Termux's own Linux, **not** Ubuntu yet. Two ways in:

| You type (in Termux) | What happens |
|---|---|
| `~/lanflix dashboard` | runs one LANflix command inside Ubuntu, then returns to Termux |
| `~/ubuntu-shell` | opens a shell **inside Ubuntu**: the prompt becomes `root@localhost:/#` and a list of commands is shown. Type `lanflix …` (no `~/`). `exit` returns to Termux. |

So these two are the same:

```bash
~/lanflix status                 # from Termux
~/ubuntu-shell                   # …or enter Ubuntu
lanflix status                   # inside Ubuntu
exit                             # back to Termux
```

### From a PC (SSH)

Termux runs an SSH server on port **8022**.

```bash
# on the phone, once:  whoami   → your Termux user (e.g. u0_a167)
#                      passwd   → set a password (or add your PC's key to ~/.ssh/authorized_keys)
# if SSH stops answering: open Termux and type  sshd

ssh -p 8022 u0_a167@<phone-ip>   # from the PC
~/lanflix dashboard              # …then exactly as on the phone
```

### Is it running? Start/stop

```bash
~/lanflix-service status         # watcher running? mount healthy?
~/lanflix-service start | stop | restart   # stop also stops Plex and unmounts
~/lanflix-service logs           # the service log
```

After a reboot, Termux:Boot starts SSH at once and the service about a minute
later (it waits for Wi-Fi).

## 5. CLI reference

Run these inside Ubuntu, or prefix them with `~/` from Termux.

| Command | What it does |
|---|---|
| `lanflix dashboard` | live view: pipeline, mount latency, CPU/RAM/disk, cache, libraries, events |
| `lanflix status` · `health` · `doctor` | overview · mount health verdict · checks rclone/FUSE/Plex/config |
| `lanflix server list` / `server add http NAME URL` / `server add ftp NAME HOST --user U` | ISP media servers |
| `lanflix link list` / `link edit main --target /srv/media-mount` | which server mounts where |
| `lanflix mount` · `unmount` · `remount` | the media mount (remount applies new settings) |
| `lanflix plex libraries` | your Plex libraries, item counts, missing folders |
| `lanflix plex scan [KEY]` | scan one library, or all |
| `lanflix plex add NAME movie FOLDER…` | new library (types: movie, show, artist, photo) |
| `lanflix plex edit KEY --add FOLDER --remove FOLDER --name N` | change a library |
| `lanflix plex start\|stop\|restart` | Plex itself (a stop is respected by the watcher) |
| `lanflix plex refresh [KEY…] --metadata` | re-fetch all metadata/artwork; resumed automatically if Plex restarts, paused while someone watches |
| `lanflix plex artwork [--start\|--stop\|--shrink]` | download only the **missing** posters, backgrounds and episode stills (~3 per second, from Plex's online metadata service; never touches the media mount). The watcher keeps it running until done and looks for new gaps daily (`artwork_auto daily\|off`). `--shrink` compresses what's already on disk. Season and episode pictures belong in the show's folder; any that an older LANflix saved elsewhere are moved there at the start of a run |
| `lanflix plex hidden` | films Plex marks as missing, by folder. When their files are on the server (a scan ran while the network was away), the watcher rescans just those folders and they come back by themselves (every 30 min; `lanflix settings set plex_restore on\|off`). Really deleted files stay hidden |
| `lanflix settings set artwork_compress on\|off` | **on** (default): store pictures at the size Plex shows them (posters 1000×1500, backgrounds 1920×1080, stills 1280×720, JPEG quality 70, `artwork_quality 60…90`) instead of the multi-MB originals: a poster averaged 924 KB original, 292 KB at q85, 198 KB at q70. `artwork_size small` (posters 680×1020, backgrounds 1280×720, stills 960×540) halves that again; after changing either setting run `lanflix plex artwork --shrink`. Square art (1080×1080) and clear logos (800×310, PNG kept for transparency) are compressed too. `lanflix plex artwork --clean` lists the garbage on the artwork disk (pictures no item uses any more, folders of removed items; older than a day) and `--clean --yes` removes it; square art, logos and theme music are never removed. Needs `apt install python3-pil` in the chroot (skipped without it). Before a download run, the pictures already there are compressed first |
| `lanflix plex refresh --pause` / `--cancel` | stop it now and continue at night / stop it for good |
| `lanflix plex tune [--apply]` | show / apply the network-friendly Plex settings |
| `lanflix local` | local storage Plex can use, e.g. the **phone's own storage at `/mnt/phone`** (read-only) |
| `lanflix local add "Phone Movies" movie /mnt/phone/Movies` | library from phone files |
| `lanflix local attach KEY /mnt/phone/Movies` | add a phone folder to an existing library |
| `lanflix cache` | stream cache: mode, size limit, how long files stay, space used |
| `lanflix cache --size 20G --age 7d` | change it (size 100M–10T, age 5m–365d: `m` `h` `d` `w`), then `lanflix remount` |
| `lanflix settings show` / `settings presets` / `settings preset balanced` | all settings and cache presets |
| `lanflix logs -f` · `logs --level error` | follow / filter the log |
| `lanflix --help` · `lanflix plex --help` | every command and option |

### What the background service does by itself

`~/lanflix-service start` runs a watcher that checks the server all the time
and fixes what can safely be fixed. Everything it does is written to the event
log (`~/lanflix logs events`, also on the dashboard).

| It notices | It does |
|---|---|
| The media mount died | remounts it (cooldown, at most 3 tries, then asks for help) |
| Plex crashed (process gone) | starts it again after ~1 min, backing off 30 s → 10 min if it keeps dying, and logs **why** (the last error from Plex's own log) |
| Plex is up but its API is silent, or its database stalls with **nothing** running for 10 min | treats it as hung and restarts it |
| Plex is slow because it's **busy** (scan, artwork download) | says what it is busy with ("Scanning TV SERIES, Updating Metadata ×2"), and does **not** restart it, because that would only throw the work away |
| A scan stuck at the same % for 2 h | reports it |
| A library scan was missed or cut off, so new films and episodes don't show up (Plex counts its interval from its own start, and a daily restart resets it) | scans the library that is most overdue, one at a time, when nobody is watching (or anyway once it is two intervals late). Off: `~/lanflix settings set plex_rescan off` |
| Plex settings that hurt a network library | keeps them network-friendly: full scan every 12 h instead of hourly, no "scan on file change" (doesn't work on rclone), no nightly deep analysis (which downloads whole movies), scanner at low priority. Off: `~/lanflix settings set plex_tuning false`; interval: `~/lanflix settings set plex_scan_interval 6h\|12h\|24h` |
| Starting playback fails ("An error occurred loading items to play") because a refresh or scan holds Plex's database (its log says "busy database") | pauses the refresh/scan right away when someone is watching or has just pressed play, so playback works. With nobody there, it lets the scan finish. The artwork refresh continues between 01:00 and 07:00 when nobody is watching (`~/lanflix settings set plex_heavy_hours any\|0-6\|1-7\|2-8\|3-9\|23-7`) |
| The phone loses its network while Plex scans, and Plex takes every film for deleted (they turn "unavailable") | stops the scan within seconds of the outage. Afterwards it finds the films whose files are on the server and rescans just their folders, so they come back. `~/lanflix plex hidden` lists what is still missing |
| A metadata/artwork refresh was interrupted by a restart | starts it again, until Plex reports it finished. Start one with `~/lanflix plex refresh --metadata` |
| The phone is short of memory (thrashing, no swap) | reports it |
| Android turned Wi-Fi power saving back on (it does after every reconnect; with the screen off it drops packets to Plex), or the Wi-Fi is stuck (router unreachable 5 min) | `~/lanflix-netwatch`, started by `lanflix-service`: power saving off every minute; a stuck Wi-Fi is turned off and on (at most every 30 min). Log: `~/lanflix-netwatch status` |
| Someone presses play (any player) | reads the video ahead of the viewer into the rclone cache (5 min of its bitrate; follows seeks, warms the next episode near the end of one). rclone pulls with 4 parallel chunk streams + 256M disk read-ahead. If the source can't keep up, the event log says so with the numbers. `~/lanflix streams` shows how far ahead it is. Settings: `prefetch_ahead off\|2m\|5m\|10m\|20m`, `read_streams 0\|2\|4\|8`, `read_ahead 0\|64M\|…\|1G` (then `~/lanflix-service restart`) |
| The watcher itself crashed | `lanflix-service` starts it again (backoff 5 s → 5 min) |
| rclone stops answering file reads (a source server went silent) - films won't start, but folders still list | the health check reads the kernel's count of unanswered requests (`/sys/fs/fuse/connections/<id>/waiting`; a jam is ≥ 1000). The mount shows **MOUNT STUCK**, and after 90 s the watcher aborts the stuck connection (every frozen reader, Plex scanners included, gets an error at once) and mounts again. rclone itself now gives up on a silent server after 60 s (`io_timeout`) instead of ~50 min. Seen 2026-12-11: 93,092 requests waiting, Plex scanners frozen for 15 h |
| The SD card / disk holding Plex data gets filesystem errors | every 10 min the watcher counts filesystem errors in the kernel log (F2FS, ext4, I/O errors) and reports the device and the folder on it (events + dashboard SYSTEM panel). Seen 2026-12-11: `F2FS-fs (dm-9): inconsistent node block` ×6,196 on the adopted SD card; Plex's transcoder temp folder there became unreadable, so Plex Web couldn't start any film. Work-around: Plex → Settings → Transcoder → temporary directory on internal storage (`/var/tmp/plex-transcode`) |
| A watcher action never finishes (e.g. a child process frozen on a stalled mount file) | after 10 min it is reported as stuck and healing carries on. The read-ahead reads through a separate `dd`, so the watcher never holds a movie file open (an open mount file inherited by a child once froze a Plex restart for 10 h) |
| Android kills the Termux app for memory (SSH refused, `lanflix-netwatch` gone) | `~/lanflix-guard` runs as root from Magisk, **outside** the Termux app: within 30 s it restarts Termux's SSH server (same user, same logins) and netwatch outside the app, so the next kill doesn't take them down; starts LANflix at boot even without Termux:Boot; respects `~/lanflix-service stop`. It also makes Android's memory killer count the swap file (`LMK_SWAP=keep` in `~/.lanflix-android.conf` to opt out). `~/lanflix-guard status`, log `~/.lanflix-guard.log`; `~/lanflix-guard uninstall` removes it |

If **you** stop Plex (`~/lanflix plex stop`), it stays stopped until `~/lanflix plex start`.
Check everything at once with `~/lanflix doctor`: Plex responsiveness, what it's
busy with, tuning, memory and swap.

## 6. Updating

```bash
~/lanflix-update --check         # anything new?
~/lanflix-update                 # pull from GitHub, re-run setup, restart the service
```

If the GitHub repository is **private**, the phone needs a read-only *deploy
key* first (`~/lanflix-update` prints the exact steps when the download is
refused).

Plex is down for about a minute while the service restarts. Settings, servers
and Plex data are kept. Updating Ubuntu itself: `~/ubuntu-shell`, then
`apt update && apt full-upgrade`.

## 6b. Plex's artwork on an ext4 SD card

Posters, backgrounds and resized images (`Metadata/`, `Cache/`, tens of GB) can
live on an SD card while the database, settings and watch history stay on the
phone's internal storage. A flaky card then only costs posters, which Plex
downloads again.

```
~/.lanflix-android.conf
PLEX_DATA=/data/lanflix-plexdata              # settings etc. (internal)
PLEX_DB=/data/lanflix-plexdb                  # database (internal)
PLEX_ART_DISK=lanflix-sd                      # ext4 label of the card
PLEX_ART=/data/lanflix-sd/plex-art            # artwork folders on it
PLEX_ART_IMG=/mnt/media_rw/*/lanflix/plex.img # optional: the ext4 disk is a FILE on an exFAT card
```

**Simplest: a plain folder on Android's exFAT card** - `PLEX_ART_DISK=android`,
`PLEX_ART=/mnt/media_rw/*/lanflix/plex-art`. Plex's user is in Android's
`media_rw` group, so it writes there directly; its artwork needs no symlinks.
Format the card in Android (128 KB clusters) or on a PC with a small
"allocation unit" (32-128 KB): with 8 MB clusters every poster AND every folder
takes 8 MB, and the card fills after ~14,000 of them. One limit: posters Plex
copies from images next to your videos fail with "Operation not permitted"
(exFAT can't take Linux owners); downloaded artwork is fine.

**Or an ext4 disk image file on the exFAT card:** put a 100 GB ext4 image
file on it (`dd if=/dev/zero of=/mnt/media_rw/<id>/lanflix/plex.img bs=4M
count=25600`, then `mke2fs -t ext4 -L lanflix-sd -m 0 -F` on the file) and set
`PLEX_ART_IMG`. `lanflix-disk` attaches it with `losetup` (waiting up to 90 s
for Android to mount the card after boot). Plex needs ext4 here: its artwork
folders use Linux permissions and symlinks, which exFAT doesn't have.

All mounts are made in Android's global mount namespace (`su -M`). Plex, rclone
and the watcher run there when the boot guard starts them; mounts made from an
SSH or Termux shell would otherwise be invisible to an already-running Plex.

`~/lanflix-art` (called by `~/lanflix-service` and `~/lanflix`) mounts the card
(`lanflix-disk`, `e2fsck -y`, `errors=remount-ro`) and binds `Metadata/`,
`Cache/` and `Media/` from it. Card missing or damaged: Plex starts anyway without posters,
and the artwork folders become an empty READ-ONLY folder so artwork can't fill
internal storage. It can also be run while Plex is running.

**Preparing a card** (Plex keeps running; ~3 min):

1. `sm unmount public:179,65` (Android's exFAT mount), then
   `mke2fs -t ext4 -I 256 -m 0 -L lanflix-sd -E nodiscard /dev/block/mmcblk1p1`.
2. Set the MBR partition type to **`da`** (non-filesystem data): byte 450 of
   sector 0, written with busybox `dd … oflag=direct conv=notrunc,fsync`
   (busybox has no `oflag=sync`). Read it back with `iflag=direct`.
   Not `83`: Android checks Linux partitions too, and an ext4 card with errors
   becomes "SD card corrupted" with a one-tap **Format** that wipes it to exFAT.
   With `da` Android leaves the card alone. Never tap Format/Set up for it.
3. `~/lanflix-art ~/ubuntu-rootfs`, then `lanflix plex refresh --metadata`
   followed by `lanflix plex refresh --pause` - artwork comes back between 1 and
   7 AM when nobody is watching.

Don't use "use as internal storage" (adopted, encrypted F2FS): on the Redmi it
corrupted itself (6,000+ `inconsistent node block` errors).

## 7. Troubleshooting

| Symptom | Fix |
|---|---|
| `ssh: connection refused` | Open Termux on the phone and type `sshd`. If the phone's IP changed, reserve one on the router. |
| Plex apps can't find the server | `~/lanflix-service status`; if stopped: `~/lanflix-service start`. Then `~/lanflix plex libraries`. |
| Everything stops after a while | Termux is being killed: battery → Unrestricted, and keep `~/lanflix-service` running (it holds a wakelock). |
| `pkg install` fails / "unable to locate package" | `pkg update`, then retry. |
| Phone runs out of memory | Big library refreshes on 3–4 GB phones need swap. Add a swap file (needs root): `su -c "dd if=/dev/zero of=/data/lanflix.swap bs=1M count=4096 && chmod 600 /data/lanflix.swap && mkswap /data/lanflix.swap && swapon /data/lanflix.swap"`. Create it in a quiet moment; writing gigabytes at once can stall a busy phone. |
| `lanflix local` says Plex can't read `/mnt/phone` | `~/lanflix plex restart` (Plex picks up its new permission on restart). |
| "Playback Error - An error occurred loading items to play" | `~/lanflix doctor` → "Plex database writes: FAILING" means a refresh/scan is blocking them. The watcher pauses it within a minute; to do it right away: `~/lanflix plex refresh --pause` |
| Plex works on and off from TVs/phones; `ping` to the phone loses packets | Usually the Wi-Fi channel, not the phone. Check `su -c "cmd wifi status" \| grep -E "Frequency\|TxPacketsPerSecond"`: many *retried* vs *successful* packets on 2437 MHz means a crowded 2.4 GHz channel. Fixes, best first: a USB-C Ethernet adapter, the phone near the router on 5 GHz, or another 2.4 GHz channel (1 or 11) in the router. |
| Plex is slow, but the database is already on internal storage | `~/lanflix doctor` says what Plex is busy with. Scans and artwork downloads slow it down while they run; `~/lanflix plex tune --apply` stops the hourly full rescans. |
| Plex is slow to open pages (10 s+) | The database is on an SD card: move it to internal storage with `PLEX_DB` (section 2). |
| "Plex database PLEX_DB=… could not be attached" | The folder in `~/.lanflix-android.conf` is missing or empty. Restore it, or remove the `PLEX_DB=` line to go back to the database on PLEX_DATA. |
| Mount unhealthy | `~/lanflix health`, then `~/lanflix remount`. The service also heals it by itself. |
