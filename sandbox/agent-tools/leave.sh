#!/bin/sh
# Hosted sandboxes only (ADR 0048): end every process of one session and remove its /tmp and home folder.
# Runs as root: leave.sh SLOT
set -u
PATH=/usr/sbin:/usr/bin:/sbin:/bin
slot=$1
case "$slot" in '' | *[!A-Za-z0-9_-]*)
  echo "bad slot name" >&2
  exit 125
  ;;
esac
for p in /proc/[0-9]*; do
  # The mounts that enter.sh made show whose process it is; the process cannot change them.
  if grep -q "/var/lib/ca/$slot/tmp /tmp " "$p/mountinfo" 2>/dev/null; then
    kill -KILL "${p#/proc/}" 2>/dev/null
  fi
done
rm -rf -- "/var/lib/ca/$slot"
