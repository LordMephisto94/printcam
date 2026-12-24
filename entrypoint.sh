#!/bin/sh
# Starts as root only to sort out file ownership, then runs as an ordinary user:
# whoever owns the config folder, so the files in it stay yours.
set -e
if [ "$(id -u)" = 0 ]; then
  uid=$(stat -c %u /config) gid=$(stat -c %g /config)
  if [ "$uid" = 0 ]; then
    uid=1000 gid=1000
    chown -R 1000:1000 /config 2>/dev/null || true
  fi
  [ "$(stat -c %u /data)" = "$uid" ] || chown -R "$uid:$gid" /data
  groups=$gid
  for dev in /dev/video*; do  # a USB webcam passed in from compose.yaml
    [ -e "$dev" ] && groups="$groups,$(stat -c %g "$dev")"
  done
  export HOME=/tmp
  exec setpriv --reuid "$uid" --regid "$gid" --groups "$groups" "$0" "$@"
fi
case "$1" in
  run) exec python3 /app/app.py ;;
  setup | check | password) exec python3 /app/setup.py "$1" ;;
  *) exec "$@" ;;
esac
