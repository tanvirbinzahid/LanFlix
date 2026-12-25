#!/data/data/com.termux/files/usr/bin/bash
# LANflix on Android — run this in Termux on a ROOTED phone (Magisk).
#
#   bash android/setup-android.sh
#   PLEX_DATA=/mnt/expand/<uuid>/lanflix-plex bash android/setup-android.sh   # Plex data on an SD card
#   PLEX_DB=/data/lanflix-plexdb  …                    # …but its database on fast internal storage
#
# 1. creates an Ubuntu 24.04 chroot in ~/ubuntu-rootfs (or reuses yours)
# 2. copies LANflix into it (/opt/lanflix) and runs install-linux.sh there,
#    which pulls rclone, FUSE and Plex Media Server automatically
# 3. installs Termux commands:  ~/lanflix  ~/lanflix-service  ~/lanflix-update  ~/ubuntu-shell
#    and a Termux:Boot hook so everything starts after a reboot
# Safe to re-run (updates LANflix, keeps your settings and Plex data).
set -euo pipefail
HERE=$(cd "$(dirname "$0")/.." && pwd)
ROOTFS=${UBUNTU_ROOTFS:-$HOME/ubuntu-rootfs}
P=/data/data/com.termux/files/usr
say(){ printf '\033[36m==>\033[0m %s\n' "$*"; }
# set_conf KEY VALUE: update one line of ~/.lanflix-android.conf, keep the rest
set_conf(){ f="$HOME/.lanflix-android.conf"; touch "$f"; grep -v "^$1=" "$f" > "$f.tmp" || true; printf '%s=%s\n' "$1" "$2" >> "$f.tmp"; mv "$f.tmp" "$f"; }
ok(){  printf '  \033[32m[ok]\033[0m %s\n' "$*"; }

[ -d "$P" ] || { echo "run this inside Termux" >&2; exit 1; }
su -c true 2>/dev/null || { echo "root (Magisk) is required: su failed" >&2; exit 1; }
[ "$(uname -m)" = aarch64 ] || { echo "only arm64 phones are supported" >&2; exit 1; }
CHROOT=$P/bin/chroot; [ -x "$CHROOT" ] || CHROOT=/system/bin/chroot
UP=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
in_chroot(){ su -c "$CHROOT '$ROOTFS' /usr/bin/env -i PATH=$UP HOME=/root TERM=dumb LANG=C.UTF-8 /bin/bash -c '$1'"; }

# Settings from an earlier run (e.g. PLEX_DATA on an SD card) survive re-runs.
[ -f "$HOME/.lanflix-android.conf" ] && . "$HOME/.lanflix-android.conf"

say "Termux packages"
# A fresh Termux has stale package lists (installs fail with 404/"unable to
# locate"): on any failure, update Termux first, then try once more.
tpkgs="git curl tar coreutils openssh"
if ! pkg install -y $tpkgs >/dev/null 2>&1 || ! command -v git >/dev/null; then
  echo "  updating Termux packages first (one time, a few minutes)…"
  yes | pkg update -y -o Dpkg::Options::=--force-confnew >/dev/null 2>&1 || true
  pkg install -y $tpkgs >/dev/null 2>&1 || true
fi
command -v git >/dev/null || { echo "git could not be installed in Termux — run: pkg update && pkg install git" >&2; exit 1; }
ok "git $(git --version | cut -d' ' -f3), curl, tar, openssh"

if [ ! -x "$ROOTFS/usr/bin/apt-get" ]; then
  say "Ubuntu 24.04 (arm64) root filesystem"
  base=https://cdimage.ubuntu.com/ubuntu-base/releases/24.04/release
  f=$(curl -fsSL "$base/SHA256SUMS" | grep -o 'ubuntu-base-24\.04[.0-9]*-base-arm64\.tar\.gz' | sort -V | tail -1)
  sum=$(curl -fsSL "$base/SHA256SUMS" | grep " \*\?$f\$" | cut -d' ' -f1)
  curl -fL -o "$HOME/$f" "$base/$f"
  echo "$sum  $HOME/$f" | sha256sum -c --quiet
  su -c "mkdir -p '$ROOTFS' && tar -xpzf '$HOME/$f' -C '$ROOTFS'"
  rm -f "$HOME/$f"
  ok "extracted $f"
else
  ok "using existing chroot $ROOTFS"
fi

say "Mounts, DNS"
# The rootfs dir is created inside Termux's private home (mode 0700, Termux
# owner): other chroot users (plex) could not even reach / and exec /bin/sh.
su -c "chown 0:0 '$ROOTFS' && chmod 755 '$ROOTFS'"
for m in proc sys dev dev/pts; do
  grep -q " $ROOTFS/$m " /proc/mounts || su -c "mount -o bind /$m '$ROOTFS/$m'"
done
# The kernel's FUSE control folder sits on its own mount inside /sys, which a
# plain bind of /sys leaves out. LANflix reads it to spot a jammed rclone
# (thousands of unanswered requests) and to release it.
FC=/sys/fs/fuse/connections
grep -q " $ROOTFS$FC " /proc/mounts 2>/dev/null || su -c "[ -d $FC/. ] && mkdir -p '$ROOTFS$FC' && mount -o bind $FC '$ROOTFS$FC'" 2>/dev/null
grep -q " $ROOTFS/dev/shm " /proc/mounts || su -c "mkdir -p '$ROOTFS/dev/shm'; mount -t tmpfs -o size=512m,mode=1777 tmpfs '$ROOTFS/dev/shm'"
dns=$(getprop net.dns1 2>/dev/null); [ -n "$dns" ] || dns=1.1.1.1
su -c "grep -q nameserver '$ROOTFS/etc/resolv.conf' 2>/dev/null || printf 'nameserver %s\nnameserver 1.1.1.1\n' $dns > '$ROOTFS/etc/resolv.conf'"
su -c "grep -q localhost '$ROOTFS/etc/hosts' 2>/dev/null || echo '127.0.0.1 localhost' > '$ROOTFS/etc/hosts'"
# Android: only members of the inet/net_raw groups may open sockets
in_chroot "getent group aid_inet >/dev/null || { groupadd -g 3003 aid_inet; groupadd -g 3004 aid_net_raw; usermod -a -G aid_inet,aid_net_raw root; usermod -a -G aid_inet _apt 2>/dev/null || true; }"
ok "proc/sys/dev mounted, DNS $dns"

say "LANflix into the chroot (/opt/lanflix)"
tar -C "$HERE" --exclude=.git --exclude=.venv --exclude='__pycache__' -cf "$HOME/.lanflix-src.tar" .
su -c "rm -rf '$ROOTFS/opt/lanflix.new' && mkdir -p '$ROOTFS/opt/lanflix.new' && tar -xf '$HOME/.lanflix-src.tar' -C '$ROOTFS/opt/lanflix.new' && rm -rf '$ROOTFS/opt/lanflix' && mv '$ROOTFS/opt/lanflix.new' '$ROOTFS/opt/lanflix'"
rm -f "$HOME/.lanflix-src.tar"
ok "copied"

say "Installing rclone + FUSE + Plex inside Ubuntu (a few minutes)"
in_chroot "apt-get -qq update && DEBIAN_FRONTEND=noninteractive apt-get -qq install -y python3 >/dev/null && bash /opt/lanflix/install-linux.sh ${LANFLIX_INSTALL_ARGS:-}"

# Ubuntu's clock zone = the phone's (else it runs on UTC: logs 6 h off and
# "quiet hours" for the artwork refresh landing in the middle of the day)
TZN=$(getprop persist.sys.timezone 2>/dev/null)
if [ -n "$TZN" ] && [ -f "$ROOTFS/usr/share/zoneinfo/$TZN" ] && \
   [ "$(readlink "$ROOTFS/etc/localtime" 2>/dev/null)" != "/usr/share/zoneinfo/$TZN" ]; then
  su -c "ln -sfn '/usr/share/zoneinfo/$TZN' '$ROOTFS/etc/localtime' && echo '$TZN' > '$ROOTFS/etc/timezone'"
  ok "clock zone: $TZN"
fi
if [ -n "${PLEX_DATA:-}" ]; then
  say "Plex data on $PLEX_DATA"
  set_conf PLEX_DATA "$PLEX_DATA"
  V="$ROOTFS/var/lib/plexmediaserver"
  if ! grep -q " $V " /proc/mounts; then
    # move whatever the package created, then bind the big volume in its place
    su -c "mkdir -p '$PLEX_DATA' && cp -a '$V/.' '$PLEX_DATA/' 2>/dev/null; mount --bind '$PLEX_DATA' '$V'"
  fi
  # Not `chown -R`: it walked the artwork on the SD card (400,000 files on exFAT, which has no
  # owners), failed on every one and ended the update there. Only this disk, only what is wrong;
  # the card's own mount points still refuse, hence `|| true`.
  in_chroot "find /var/lib/plexmediaserver -xdev ! -user plex -exec chown -h plex:plex {} + 2>/dev/null || true"
  ok "Plex data folder → $PLEX_DATA ($(su -c "df -h '$PLEX_DATA' | tail -1" | awk '{print $4}') free)"
else
  for v in /mnt/expand/*; do
    [ -d "$v" ] && echo "  tip: an adopted SD card is at $v — rerun with PLEX_DATA=$v/lanflix-plex to keep Plex data there"
  done 2>/dev/null
fi

# Entering Ubuntu (~/ubuntu-shell) prints the LANflix commands.
su -c "cp '$HERE/android/ubuntu-motd.sh' '$ROOTFS/etc/profile.d/lanflix.sh' && chmod 644 '$ROOTFS/etc/profile.d/lanflix.sh'"

if [ -n "${PLEX_DB:-}" ]; then
  say "Plex database on $PLEX_DB"
  set_conf PLEX_DB "$PLEX_DB"
  V="$ROOTFS/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Plug-in Support/Databases"
  VM=$(printf '%s' "$V" | sed 's/ /\\040/g')
  if ! grep -qF " $VM " /proc/mounts; then
    # first time: copy the database over (Plex must not be running)
    procs=$(su -c "ps -A -o NAME")   # no `| grep -q` under pipefail (early exit = "not found")
    case "
$procs
" in *"
Plex Media Serv
"*) echo "  Plex is running - stop it first (~/lanflix-service stop), then run setup again" >&2; exit 1 ;; esac
    su -c "mkdir -p '$PLEX_DB' '$V' && { [ -f '$PLEX_DB/com.plexapp.plugins.library.db' ] || cp -a '$V/.' '$PLEX_DB/'; } && mount --bind '$PLEX_DB' '$V'"
  fi
  # (double quotes: in_chroot already wraps its command in single quotes)
  in_chroot "chown -R plex:plex \"/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Plug-in Support/Databases\""
  ok "Plex database → $PLEX_DB"
fi

say "Termux commands"
for f in lanflix lanflix-service lanflix-update lanflix-netwatch lanflix-guard lanflix-disk lanflix-art ubuntu-shell; do install -m 755 "$HERE/android/$f" "$HOME/$f"; done
mkdir -p "$HOME/.termux/boot"
install -m 755 "$HERE/android/boot-lanflix.sh" "$HOME/.termux/boot/20-lanflix.sh"
ok "~/lanflix  ~/lanflix-service  ~/lanflix-update  ~/ubuntu-shell  (+ Termux:Boot hook)"
# Root guard outside the Termux app: when Android kills Termux for memory,
# SSH, the Wi-Fi watcher and LANflix come back by themselves (and it starts
# everything at boot even without Termux:Boot). Restart it so updates apply.
sh "$HOME/lanflix-guard" install >/dev/null && sh "$HOME/lanflix-guard" stop >/dev/null
sh "$HOME/lanflix-guard" start >/dev/null && ok "guard: SSH + LANflix survive Termux being killed (~/lanflix-guard status)" \
  || echo "  ! guard not started - ~/lanflix-guard start" >&2
cat <<EOF

  Done. Next:
    ~/lanflix setup              pick your media server and folder
    ~/lanflix-service start      mount + auto-heal + Plex in the background
    ~/lanflix dashboard          live status
    ~/lanflix local              phone storage (/mnt/phone) for Plex libraries
    ~/lanflix cache --size 20G --age 7d   stream cache limits
    ~/lanflix-update             get the latest LANflix from GitHub
  Full guide: docs/ANDROID.md
  Plex Web:  http://<phone-ip>:32400/web   (sign in with your Plex account once)
  Autostart after reboot needs the Termux:Boot app (F-Droid), opened once.
EOF
