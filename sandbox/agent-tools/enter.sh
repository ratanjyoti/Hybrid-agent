#!/bin/sh
# Hosted sandboxes only (ADR 0049): one machine holds all projects and sessions of one visitor. Runs one command as USER,
# who sees one project, with a /tmp and a home folder of its session (SLOT) and no way back to root.
# Runs as root: enter.sh VOLUME SLOT RUN USER NETWORK WORKDIR command [args...]
#   /ca/VOLUME/workspace, /ca/VOLUME/home/SLOT   on the visitor's drive: they stay
#   /var/lib/ca/VOLUME/SLOT/tmp                  on this machine: gone when it stops
#   /sys/fs/cgroup/ca/VOLUME/SLOT/RUN            every process of the command, so that slot.sh can end them all
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin # never the agent's own folder: this part runs as root
volume=$1 slot=$2 run=$3 user=$4 network=$5 dir=$6
case "$volume$slot$run" in '' | *[!A-Za-z0-9_-]*)
  echo "bad name" >&2
  exit 125
  ;;
esac
files=/ca/$volume temp=/var/lib/ca/$volume/$slot
netns=/run/netns/$slot

if [ "${CA_INSIDE:-}" != 1 ]; then # first pass: outside the mount namespace that only this command sees
  if [ ! -d "$files/workspace" ]; then
    echo "ca: this project has no files" >&2
    exit 125
  fi
  group=/sys/fs/cgroup/ca/$volume/$slot/$run
  mkdir -p "$group"
  echo $$ >"$group/cgroup.procs"
  if [ ! -d "$files/home/$slot" ] || [ ! -d "$temp/tmp" ]; then
    (
      flock 9
      mkdir -p -m 0711 "$files/home" "/var/lib/ca/$volume"
      if [ ! -d "$files/home/$slot" ]; then
        rm -rf "$files/home/.$slot"
        cp -a /etc/skel "$files/home/.$slot"
        chown -R agent:agent "$files/home/.$slot"
        chmod 0700 "$files/home/.$slot"
        mv "$files/home/.$slot" "$files/home/$slot"
      fi
      mkdir -p -m 0700 "$temp" # other sessions cannot look inside
      mkdir -p "$temp/tmp"
      chmod 1777 "$temp/tmp" # owned by root: only then does the sticky bit keep users out of each other's files
    ) 9>/var/lib/ca/.lock
  fi
  set -- unshare --mount --propagation private -- "$0" "$@"
  if [ "$network" = none ]; then # a network of the session's own, with nothing in it but localhost
    (
      flock 9
      if [ ! -e "$netns" ]; then
        ip netns add "$slot"
        ip -n "$slot" link set lo up
      fi
    ) 9>/var/lib/ca/.lock
    set -- nsenter --net="$netns" -- "$@"
  fi
  export CA_INSIDE=1
  exec "$@"
fi

unset CA_INSIDE
shift 6
mount --bind "$files/workspace" /workspace
mount --bind "$temp/tmp" /tmp
mount --bind "$temp/tmp" /var/tmp
if [ "$user" = agent ]; then
  mount --bind "$files/home/$slot" /home/agent
  home=/home/agent path=/home/agent/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
else
  home=/nonexistent path=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
fi
cd "$dir"
exec setpriv --reuid="$user" --regid="$user" --init-groups --inh-caps=-all --ambient-caps=-all --bounding-set=-all \
  --no-new-privs -- env -u SUDO_COMMAND -u SUDO_USER -u SUDO_UID -u SUDO_GID -u SUDO_HOME -u MAIL -u LOGNAME \
  HOME="$home" PATH="$path" USER="$user" "$@"
