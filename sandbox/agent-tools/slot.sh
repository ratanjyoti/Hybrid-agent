#!/bin/sh
# Hosted sandboxes only (ADR 0049): the work around enter.sh that needs root.
#   slot.sh add VOLUME            make the folders of a project
#   slot.sh remove VOLUME         end its processes and delete its files
#   slot.sh leave VOLUME SLOT     end a session's processes and delete its /tmp and home folder
#   slot.sh stop VOLUME SLOT RUN  end one command with everything it started
#   slot.sh cpu                   the first line of /proc/stat: computing time since this machine started
set -u
PATH=/usr/sbin:/usr/bin:/sbin:/bin
action=$1 volume=${2:-} slot=${3:-} run=${4:-}
case "$volume$slot$run" in *[!A-Za-z0-9_-]*)
  echo "bad name" >&2
  exit 125
  ;;
esac
groups=/sys/fs/cgroup/ca

end_all() { # every process in the group and in the groups below it
  [ -e "$1/cgroup.kill" ] || return 0
  echo 1 >"$1/cgroup.kill"
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    grep -q '^populated 0' "$1/cgroup.events" && break
    sleep 0.1
  done
  find "$1" -depth -type d -exec rmdir {} + 2>/dev/null
  return 0
}

case "$action" in
add)
  : "${volume:?}"
  chmod 0700 /ca # the agent sees only the project that enter.sh gives it
  mkdir -p "/ca/$volume/home" "/ca/$volume/new"
  if [ ! -d "/ca/$volume/workspace" ]; then
    chown agent:agent "/ca/$volume/new"
    mv "/ca/$volume/new" "/ca/$volume/workspace"
  fi
  rmdir "/ca/$volume/new" 2>/dev/null
  [ -d "/ca/$volume/workspace" ]
  ;;
remove)
  : "${volume:?}"
  end_all "$groups/$volume"
  rm -rf -- "/ca/$volume" "/var/lib/ca/$volume"
  ;;
leave)
  : "${volume:?}" "${slot:?}"
  end_all "$groups/$volume/$slot"
  ip netns del "$slot" 2>/dev/null
  rm -rf -- "/ca/$volume/home/$slot" "/var/lib/ca/$volume/$slot"
  ;;
stop)
  : "${volume:?}" "${slot:?}" "${run:?}"
  end_all "$groups/$volume/$slot/$run"
  ;;
cpu)
  head -n 1 /proc/stat
  ;;
*)
  echo "unknown action" >&2
  exit 125
  ;;
esac
