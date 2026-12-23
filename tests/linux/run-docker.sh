#!/bin/bash
# End-to-end Linux test of the lanflix CLI in a throwaway Ubuntu 22.04 container:
# local HTTP + FTP servers, a fake Plex API, real rclone + FUSE mounts.
# Usage (from the repo root, on any Linux box with Docker):  bash tests/linux/run-docker.sh
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; repo="$(cd "$here/../.." && pwd)"
docker build -q -t lanflix-test:latest "$here" >/dev/null
docker run --rm --init --name lanflix-test --device /dev/fuse --cap-add SYS_ADMIN \
  --security-opt apparmor:unconfined -v "$repo":/src:ro -v "$here":/kit:ro lanflix-test:latest bash -c '
  mkdir -p /app && cp -r /src/app /src/tests /src/lanflix /src/scripts /src/tools /app/ && cp /kit/fakeplex.py /kit/ftpd.py /srv/ &&
  printf "#!/bin/sh\nexec python3 /app/lanflix \"\$@\"\n" > /usr/local/bin/lanflix && chmod 755 /usr/local/bin/lanflix &&
  install -m 755 /app/scripts/lanflix-svc.sh /usr/local/bin/lanflix-svc &&
  mkdir -p "/srv/media/Movies/Some Film (2020)" "/srv/media/TV Series" &&
  printf "\x1a\x45\xdf\xa3rest" > "/srv/media/Movies/Some Film (2020)/film.mkv" &&
  mkdir -p "/srv/media/Movies/Big Film (2021)" && head -c 100663296 /dev/urandom > "/srv/media/Movies/Big Film (2021)/big.mkv" &&
  { mountpoint -q /sys/fs/fuse/connections || mount -t fusectl fusectl /sys/fs/fuse/connections 2>/dev/null || true; } &&
  mkdir -p /var/lib/plexmediaserver && chown tester /var/lib/plexmediaserver &&
  chmod -R a+rX /app /srv && su tester -c "bash /kit/run-tests.sh"'
