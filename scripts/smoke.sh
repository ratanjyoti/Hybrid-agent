#!/usr/bin/env bash
# Smoke check of a running stack: health through the proxy. Never calls models.
set -euo pipefail
cd "$(dirname "$0")/.."
PORT="$(grep -E '^APP_PORT=' .env 2>/dev/null | cut -d= -f2 | awk '{print $1}')"
PORT="${PORT:-3400}"
BASE="http://localhost:${PORT}"
echo "GET ${BASE}/api/v1/healthz"; curl -fsS "${BASE}/api/v1/healthz"; echo
echo "GET ${BASE}/api/v1/readyz"; curl -fsS "${BASE}/api/v1/readyz"; echo
echo "GET ${BASE}/ -> $(curl -s -o /dev/null -w '%{http_code}' "${BASE}/")"
docker compose ps --format 'table {{.Service}}\t{{.Status}}'
