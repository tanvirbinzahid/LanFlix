# LANflix: command list shown when you open a shell in this Ubuntu (~/ubuntu-shell).
case $- in *i*) ;; *) return 0 2>/dev/null || exit 0 ;; esac
[ -n "${LANFLIX_MOTD_SHOWN:-}" ] && return 0
export LANFLIX_MOTD_SHOWN=1
printf '\n  \033[1mUbuntu on Android\033[0m · LANflix %s\n' "$(lanflix --version 2>/dev/null | cut -d' ' -f2)"
cat <<'EOF'
    lanflix dashboard        live status (q to quit)
    lanflix status           one-shot overview      lanflix doctor   checks
    lanflix plex libraries   your libraries         lanflix local    phone storage (/mnt/phone)
    lanflix cache            stream cache limits    lanflix logs -f  follow the log
    lanflix --help           every command          exit             back to Termux
  The background service is controlled from Termux:  ~/lanflix-service status|start|stop

EOF
