#!/data/data/com.termux/files/usr/bin/sh
# Termux:Boot hook (installed as ~/.termux/boot/20-lanflix.sh by setup-android.sh):
# start the SSH server and LANflix (mount + auto-heal + Plex) after a reboot.
termux-wake-lock
pgrep -x sshd >/dev/null || sshd
sleep 45            # let Wi-Fi come up first
sh "$HOME/lanflix-service" start >> "$HOME/lanflix-boot.log" 2>&1
