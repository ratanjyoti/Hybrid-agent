#!/usr/bin/env bash
# Temporary backend on this PC for the Vercel frontend (ADR 0019, docs/deploy.md). Run it in Git Bash.
#
#   scripts/vercel-tunnel.sh status    does the tunnel answer, and does the API answer through Vercel? (default)
#   scripts/vercel-tunnel.sh refresh   start a new quick tunnel, set BACKEND_ORIGIN on Vercel to it, redeploy
#   scripts/vercel-tunnel.sh watch     check every 60 s and run `refresh` when the tunnel is gone (Ctrl+C stops)
#
# A quick tunnel does not survive a sleep or a network drop: Cloudflare deletes it, and cloudflared then retries
# forever with "Unauthorized: Tunnel not found". Vercel answers 502 on /api/* until `refresh` runs.
# Needs Docker, Node and the Vercel CLI signed in (`vercel login`). The project is $VERCEL_PROJECT (default
# hybrid-agent). `refresh` redeploys the live production deployment, so local or unpushed changes are not shipped.
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1 # Git Bash on Windows: pass /api/... arguments unchanged

PROJECT="${VERCEL_PROJECT:-hybrid-agent}"
TUNNEL="${TUNNEL_CONTAINER:-ca-tunnel}"
NETWORK="${COMPOSE_NETWORK:-coding-agent_default}"
HEALTH=/api/v1/healthz

die() { echo "error: $*" >&2; exit 1; }
http_code() { curl -s -m 20 -o /dev/null -w '%{http_code}' "$1" || true; }
# json EXPR: read JSON on stdin, print the JS expression EXPR evaluated with the parsed value as d.
json() { node -e "let s='';process.stdin.on('data',c=>s+=c).on('end',()=>{const d=JSON.parse(s);const v=($1);process.stdout.write(v==null?'':String(v))})"; }
tunnel_address() { docker logs "$TUNNEL" 2>&1 | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' | tail -1 || true; }
production_url() {
  vercel project ls --format json 2>/dev/null | json "(d.projects||[]).find(p=>p.name==='$PROJECT')?.latestProductionUrl"
}

cmd_status() {
  local addr prod
  echo "tunnel container:  $(docker inspect -f '{{.State.Status}}' "$TUNNEL" 2>/dev/null || echo missing)"
  addr=$(tunnel_address)
  [[ -n "$addr" ]] && echo "tunnel address:    $addr  healthz $(http_code "$addr$HEALTH")"
  if docker logs --tail 3 "$TUNNEL" 2>&1 | grep -q 'Tunnel not found'; then
    echo "Cloudflare has deleted this quick tunnel. Run: scripts/vercel-tunnel.sh refresh"
  fi
  prod=$(production_url)
  [[ -n "$prod" ]] || die "Vercel project $PROJECT not found (signed in? vercel whoami)"
  echo "vercel production: $prod  healthz $(http_code "$prod$HEALTH")"
}

cmd_refresh() {
  local old addr="" code="" url prod
  vercel whoami >/dev/null 2>&1 || die "the Vercel CLI is not signed in: run vercel login"
  old=$(tunnel_address)
  # A new container each time, so a changed command line applies. HTTP/2 over TCP: on this network the default QUIC
  # (UDP) connection dropped every few minutes ("datagram manager error", 2026-12-22).
  docker rm -f "$TUNNEL" >/dev/null 2>&1 || true
  docker run -d --name "$TUNNEL" --network "$NETWORK" --restart unless-stopped \
    cloudflare/cloudflared:latest tunnel --no-autoupdate --protocol http2 --url http://api:8000 >/dev/null

  echo "Waiting for a new tunnel address..."
  for _ in $(seq 60); do
    addr=$(tunnel_address)
    [[ -n "$addr" && "$addr" != "$old" ]] && break
    addr=""
    sleep 1
  done
  [[ -n "$addr" ]] || die "no new tunnel address after 60 s (see: docker logs $TUNNEL)"

  echo "Tunnel $addr. Waiting for the API to answer through it..."
  for _ in $(seq 40); do
    code=$(http_code "$addr$HEALTH")
    [[ "$code" == 200 ]] && break
    sleep 3
  done
  [[ "$code" == 200 ]] || die "the API did not answer through the tunnel (last status $code). Is the api service up?"

  echo "Setting BACKEND_ORIGIN for production on the Vercel project $PROJECT..."
  vercel env add BACKEND_ORIGIN production --project "$PROJECT" --value "$addr" --force --yes >/dev/null
  url=$(vercel ls "$PROJECT" --environment production --status READY --format json 2>/dev/null |
    json "(d.deployments||[]).sort((a,b)=>b.createdAt-a.createdAt)[0]?.url")
  [[ -n "$url" ]] || die "no ready production deployment of $PROJECT to redeploy"
  echo "Redeploying the live production deployment $url..."
  vercel redeploy "$url" --target production >/dev/null

  prod=$(production_url)
  code=$(http_code "$prod$HEALTH")
  echo "$prod$HEALTH: $code"
  [[ "$code" == 200 ]] || die "production does not reach the API yet"
}

# After a sleep Cloudflare deletes the quick tunnel: refresh at once when cloudflared says so, or after 3 failed checks
# in a row (a network drop that does not recover). A failed refresh is tried again at the next check.
# WATCH_EVERY_S sets the interval; WATCH_DRY_RUN=1 only reports what it would do.
cmd_watch() {
  local every="${WATCH_EVERY_S:-60}" bad=0 addr code gone
  echo "$(date -u +%FT%TZ) watching $TUNNEL every ${every} s"
  while true; do
    addr=$(tunnel_address)
    code=000
    [[ -n "$addr" ]] && code=$(http_code "$addr$HEALTH")
    gone=no
    docker logs --tail 3 "$TUNNEL" 2>&1 | grep -q 'Tunnel not found' && gone=yes
    if [[ "$code" == 200 && "$gone" == no ]]; then
      bad=0
    else
      bad=$((bad + 1))
      echo "$(date -u +%FT%TZ) tunnel ${addr:-missing} answered $code (deleted by Cloudflare: $gone, failed checks: $bad)"
      if [[ "$gone" == yes || $bad -ge 3 ]]; then
        if [[ "${WATCH_DRY_RUN:-}" == 1 ]]; then
          echo "$(date -u +%FT%TZ) would refresh now (WATCH_DRY_RUN=1)"
        elif bash scripts/vercel-tunnel.sh refresh; then
          bad=0
          echo "$(date -u +%FT%TZ) refreshed"
        else
          echo "$(date -u +%FT%TZ) refresh failed; trying again at the next check"
        fi
      fi
    fi
    sleep "$every"
  done
}

case "${1:-status}" in
  status) cmd_status ;;
  refresh) cmd_refresh ;;
  watch) cmd_watch ;;
  *) die "usage: scripts/vercel-tunnel.sh [status|refresh|watch]" ;;
esac
