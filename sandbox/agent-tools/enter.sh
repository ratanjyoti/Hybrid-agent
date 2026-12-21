#!/bin/sh
# Hosted sandboxes only (ADR 0048): one machine holds every session of a project. Runs one command as USER, with a /tmp
# and a home folder that belong to SLOT (one session) alone, and without any way back to root.
# Runs as root in a mount namespace of its own: unshare --mount enter.sh SLOT USER WORKDIR command [args...]
set -eu
user_path=$PATH
PATH=/usr/sbin:/usr/bin:/sbin:/bin # never the agent's own folder: this part runs as root
slot=$1 user=$2 dir=$3
shift 3
case "$slot" in '' | *[!A-Za-z0-9_-]*)
  echo "bad slot name" >&2
  exit 125
  ;;
esac
base=/var/lib/ca/$slot
if [ ! -e "$base/ready" ]; then
  mkdir -p -m 0711 /var/lib/ca
  mkdir -p -m 0700 "$base" # other sessions cannot look inside
  mkdir -p "$base/tmp" "$base/home"
  chmod 1777 "$base/tmp" # owned by root: only then does the sticky bit keep users out of each other's files
  cp -a /etc/skel/. "$base/home/"
  chown -R agent:agent "$base/home"
  : >"$base/ready"
fi
mount --bind "$base/tmp" /tmp
mount --bind "$base/home" /home/agent
cd "$dir"
exec setpriv --reuid="$user" --regid="$user" --init-groups --inh-caps=-all --bounding-set=-all --no-new-privs \
  -- /usr/bin/env PATH="$user_path" "$@"
