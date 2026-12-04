FROM ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update -qq && apt-get install -y -qq python3 python3-pip fuse3 curl unzip ca-certificates >/dev/null \
 && curl -fsSL https://downloads.rclone.org/rclone-current-linux-amd64.zip -o /tmp/r.zip \
 && unzip -q /tmp/r.zip -d /tmp && install -m 755 /tmp/rclone-*-linux-amd64/rclone /usr/local/bin/rclone \
 && rm -rf /tmp/r* && pip3 install -q pytest pyftpdlib && useradd -m tester
WORKDIR /app
