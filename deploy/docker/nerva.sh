#!/bin/sh
# deploy/docker/nerva.sh — `nerva` inside a container (H625): docker compose exec SERVICE nerva …
#
# `docker exec` enters as root and passes the entrypoint by. Run that way, a command would leave
# files in the data root that the hub cannot open or replace (a backup, and the key to it). So
# this runs the command as the account that owns the data root, with the hub's folders.
set -eu

. "$(dirname "$(readlink -f "$0")")/container-env.sh"
set -- python /app/scripts/nerva.py "$@"

if [ "$(id -u)" != "0" ]; then
    exec "$@"
fi

umask 022
uid="$(stat -c '%u' "$data_root" 2>/dev/null || echo 0)"
gid="$(stat -c '%g' "$data_root" 2>/dev/null || echo 0)"
groups="--clear-groups"
if [ "$uid" = 0 ] || [ "$uid" = "$(id -u nerva)" ]; then     # root's: no hub has started on it yet
    uid="$(id -u nerva)"; gid="$(id -g nerva)"; groups="--init-groups"
fi
exec setpriv --reuid="$uid" --regid="$gid" "$groups" \
    --inh-caps=-all --bounding-set=-all --no-new-privs -- "$@"
