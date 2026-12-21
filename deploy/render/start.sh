#!/bin/bash
# Starts Redis, the API (with the worker inside), the web server and Caddy, and stops the container when any of them
# ends, so Render restarts it.
set -euo pipefail

# Render gives the service's https address; set APP_ORIGIN yourself for a custom domain.
export APP_ORIGIN="${APP_ORIGIN:-${RENDER_EXTERNAL_URL:-}}"
public_port="${PORT:-10000}"

# The queue between the API and the worker, and short-lived counters. Nothing in it has to survive a restart: jobs,
# sessions and accounts are in Postgres. It listens on a file and not on a port: Render tries every open port of the
# container once a minute, and Redis takes that for an attack.
if [ -z "${REDIS_URL:-}" ]; then
  redis-server --port 0 --unixsocket /tmp/redis.sock --unixsocketperm 700 --dir /tmp --save "" --appendonly no --maxmemory 32mb \
    --maxmemory-policy volatile-lru --loglevel warning &
  export REDIS_URL=unix:///tmp/redis.sock
fi

(cd /web && PORT=3000 HOSTNAME=127.0.0.1 NODE_ENV=production NODE_OPTIONS="${NODE_OPTIONS:---max-old-space-size=128}" exec node server.js) &
(cd /app && exec python -m app.serve) &

# Caddy opens the public port last. Until then Render keeps a visitor who woke the sleeping site on its own waiting page,
# instead of showing them a site whose API does not answer yet.
answers() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
(until answers 8000 && answers 3000; do sleep 0.5; done; PORT="$public_port" exec caddy run --config /etc/caddy/Caddyfile) &

trap 'kill -TERM $(jobs -p) 2>/dev/null; wait; exit 0' TERM INT
code=0
wait -n || code=$?
echo "A server process ended (exit code $code); stopping the container." >&2
kill -TERM $(jobs -p) 2>/dev/null || true
wait || true
exit 1
