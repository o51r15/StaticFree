#!/bin/sh
# Run as PUID/PGID (like the linuxserver images) so /config stays owned by the host user.
set -e
PUID=${PUID:-1000}
PGID=${PGID:-1000}
if [ "$(id -u)" = "0" ]; then
  [ "$(id -g app)" != "$PGID" ] && groupmod -o -g "$PGID" app
  [ "$(id -u app)" != "$PUID" ] && usermod -o -u "$PUID" app
  mkdir -p /config
  chown -R app:app /config
  exec setpriv --reuid=app --regid=app --init-groups "$@"
fi
exec "$@"
