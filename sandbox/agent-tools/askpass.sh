#!/bin/sh
# One-time GIT_ASKPASS helper for private clones. The token comes from the environment of the single `git clone`
# exec (CA_GIT_TOKEN); it is never written to disk or logged.
case "$1" in
  Username*) printf '%s\n' "x-access-token" ;;
  *) printf '%s\n' "${CA_GIT_TOKEN:-}" ;;
esac
