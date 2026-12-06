#!/bin/bash
# LANflix Linux installer — Ubuntu/Debian (amd64, arm64, armhf), also inside
# an Android chroot (see android/setup-android.sh).
#
#   sudo ./install-linux.sh            # rclone + FUSE + Plex Media Server + lanflix
#   sudo ./install-linux.sh --no-plex  # skip Plex (e.g. Plex runs elsewhere)
#
# Safe to re-run: already-installed pieces are left alone (rclone is upgraded
# only if older than 1.60). Plex is downloaded from plex.tv and its SHA-1 is
# verified before installing.
set -euo pipefail
WANT_PLEX=1
for a in "$@"; do
  case "$a" in
    --no-plex) WANT_PLEX=0 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done
HERE=$(cd "$(dirname "$0")" && pwd)
say(){ printf '\033[36m==>\033[0m %s\n' "$*"; }
ok(){  printf '  \033[32m[ok]\033[0m %s\n' "$*"; }
warn(){ printf '  \033[33m[--]\033[0m %s\n' "$*"; }

[ "$(id -u)" -eq 0 ] || { echo "run as root: sudo $0 $*" >&2; exit 1; }
command -v apt-get >/dev/null || { echo "this installer needs apt (Ubuntu/Debian)" >&2; exit 1; }
export DEBIAN_FRONTEND=noninteractive

IN_CHROOT=0
[ -d /run/systemd/system ] || IN_CHROOT=1
if [ $IN_CHROOT -eq 1 ]; then
  # no init system: stop package postinst scripts from trying to start services
  [ -f /usr/sbin/policy-rc.d ] || { printf '#!/bin/sh\nexit 101\n' >/usr/sbin/policy-rc.d; chmod 755 /usr/sbin/policy-rc.d; }
fi

say "System packages"
PKGS="python3 fuse3 curl unzip ca-certificates git"
apt-get -qq update || true
if ! apt-get -qq install -y $PKGS >/dev/null 2>&1 || ! command -v git >/dev/null; then
  # Old or half-configured Ubuntu (fresh chroot, stale mirrors): bring the
  # whole system up to date, then try again.
  warn "package install failed — updating Ubuntu first (a few minutes)"
  dpkg --configure -a >/dev/null 2>&1 || true
  apt-get -qq update
  apt-get -qq -y -o Dpkg::Options::=--force-confold full-upgrade >/dev/null
  apt-get -qq install -y $PKGS >/dev/null
fi
for c in python3 git curl; do
  command -v $c >/dev/null || { echo "missing after install: $c — run: apt-get update && apt-get install $c" >&2; exit 1; }
done
ok "python3 $(python3 -c 'import sys;print("%d.%d"%sys.version_info[:2])'), git $(git --version | cut -d' ' -f3), fuse3, curl"

say "rclone"
need_rc=1
if command -v rclone >/dev/null; then
  # no `head`: with pipefail, head closing the pipe early (SIGPIPE) aborted the script
  v=$(rclone version 2>/dev/null | sed -nE '1s/^rclone v([0-9]+)\.([0-9]+).*/\1 \2/p' || true)
  set -- $v
  if [ "${1:-0}" -gt 1 ] || { [ "${1:-0}" -eq 1 ] && [ "${2:-0}" -ge 60 ]; }; then need_rc=0; fi
fi
if [ $need_rc -eq 1 ]; then
  curl -fsSL https://rclone.org/install.sh -o /tmp/rclone-install.sh
  bash /tmp/rclone-install.sh >/dev/null 2>&1 || true      # exits 3 if already current
  rm -f /tmp/rclone-install.sh
fi
ok "$(rclone version 2>/dev/null | sed -n 1p || true)"

grep -qx 'user_allow_other' /etc/fuse.conf 2>/dev/null || echo user_allow_other >>/etc/fuse.conf
ok "FUSE: user_allow_other enabled (lets the plex user read the mount)"

if [ $WANT_PLEX -eq 1 ]; then
  say "Plex Media Server"
  if [ -x "/usr/lib/plexmediaserver/Plex Media Server" ]; then
    ok "already installed ($(dpkg-query -W -f='${Version}' plexmediaserver 2>/dev/null || echo unknown))"
  else
    case "$(dpkg --print-architecture)" in
      amd64) build=linux-x86_64 ;; arm64) build=linux-aarch64 ;; armhf) build=linux-armv7neon ;;
      *) build="" ;;
    esac
    if [ -z "$build" ]; then
      warn "no Plex build for $(dpkg --print-architecture) — install it manually"
    else
      read -r url sum < <(curl -fsSL https://plex.tv/api/downloads/5.json | python3 -c "
import json, sys
d = json.load(sys.stdin)['computer']['Linux']
r = [r for r in d['releases'] if r['build'] == '$build' and r['distro'] == 'debian'][0]
print(r['url'], r['checksum'])")
      curl -fsSL -o /tmp/plexmediaserver.deb "$url"
      echo "$sum  /tmp/plexmediaserver.deb" | sha1sum -c --quiet
      dpkg -i /tmp/plexmediaserver.deb >/dev/null 2>&1 || apt-get -qq -f install -y >/dev/null
      rm -f /tmp/plexmediaserver.deb
      ok "installed $(dpkg-query -W -f='${Version}' plexmediaserver)"
    fi
  fi
fi

# The package skips creating its user in "custom environments" (Docker and
# some chroots) — make sure the plex user and its data folder exist.
if [ -x "/usr/lib/plexmediaserver/Plex Media Server" ]; then
  getent group plex >/dev/null || groupadd --system plex
  id plex >/dev/null 2>&1 || useradd --system --gid plex --shell /usr/sbin/nologin \
      --home-dir /var/lib/plexmediaserver plex
  getent group video >/dev/null && usermod -a -G video plex
  mkdir -p "/var/lib/plexmediaserver/Library/Application Support"
  chown plex:plex /var/lib/plexmediaserver /var/lib/plexmediaserver/Library \
      "/var/lib/plexmediaserver/Library/Application Support"
  ok "plex user and data folder ready"
fi
# Android kernels only let members of aid_inet open sockets (GID 3003).
if getent group aid_inet >/dev/null && id plex >/dev/null 2>&1; then
  usermod -a -G aid_inet,aid_net_raw plex && ok "plex user may use the network (Android aid_inet)"
  # Phone storage (shown read-only at /mnt/phone) is group media_rw, GID 1023.
  getent group 1023 >/dev/null || groupadd -g 1023 aid_media_rw
  usermod -a -G "$(getent group 1023 | cut -d: -f1)" plex && ok "plex user may read phone storage (/mnt/phone)"
fi

say "LANflix"
chmod 755 "$HERE/lanflix" 2>/dev/null || true
ln -sf "$HERE/lanflix" /usr/local/bin/lanflix
install -m 755 "$HERE/scripts/lanflix-svc.sh" /usr/local/bin/lanflix-svc
ok "lanflix $(lanflix --version | awk '{print $2}') → /usr/local/bin/lanflix"
# Plex (user 'plex') must be able to read the mount: share it with other users.
if [ $IN_CHROOT -eq 1 ] || [ -z "${SUDO_USER:-}" ]; then
  lanflix settings set allow_other true >/dev/null && ok "mount shared with other users (allow_other)"
else
  sudo -u "$SUDO_USER" -H lanflix settings set allow_other true >/dev/null && ok "mount shared with other users (allow_other)"
fi

echo
if [ $IN_CHROOT -eq 1 ]; then
  ok "no systemd here (chroot/container): use  lanflix-svc start  to run mount + auto-heal + Plex"
else
  ok "keep it running after reboot:  lanflix service install --enable"
fi
echo "  Next:  lanflix setup   →   lanflix mount   →   lanflix dashboard"
