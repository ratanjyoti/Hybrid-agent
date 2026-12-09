#!/usr/bin/env bash
# Developer helper (macOS / Linux / Git Bash). Usage: scripts/dev.sh <command>
set -euo pipefail
cd "$(dirname "$0")/.."

DC="docker compose"
DC_DEV="docker compose -f docker-compose.yml -f docker-compose.dev.yml"

gen_secret() {
  # 48 random bytes, URL-safe base64 (no padding)
  head -c 48 /dev/urandom | base64 | tr '+/' '-_' | tr -d '=\n'
}

set_env_value() {
  # set_env_value KEY VALUE: replaces "KEY=" (empty) in .env, keeps comments.
  local key="$1" value="$2"
  if grep -qE "^${key}=[[:space:]]*(#.*)?$" .env; then
    awk -v k="$key" -v v="$value" 'BEGIN{FS=OFS="="} $1==k && ($2=="" || $2 ~ /^[[:space:]]*#/ || $2 ~ /^[[:space:]]+$/) {print k"="v; next} {print}' .env > .env.tmp && mv .env.tmp .env
  fi
}

cmd_init() {
  if [[ -f .env ]]; then
    echo ".env already exists; leaving it unchanged."
  else
    cp .env.example .env
    echo "Created .env from .env.example."
  fi
  set_env_value APP_SECRET_KEY "$(gen_secret)"
  set_env_value POSTGRES_PASSWORD "$(gen_secret | cut -c1-32)"
  set_env_value ADMIN_PASSWORD "$(gen_secret | cut -c1-20)"
  echo "Secrets generated where they were empty (values are not printed)."
  echo "Your admin password is in .env (ADMIN_PASSWORD). Add a model key, or set LLM_MODE=fake for demo mode."
}

case "${1:-help}" in
  init) cmd_init ;;
  sandbox) $DC --profile build build sandbox ;;
  up) $DC up -d --build ;;
  dev) $DC_DEV up --build ;;
  down) $DC down ;;
  logs) $DC logs -f api worker ;;
  ps) $DC ps ;;
  # Tests run in the worker service: it has the Docker socket the sandbox tests (marker `docker`) need.
  test) $DC run --rm --no-deps worker pytest -q "${@:2}" ;;
  test-all) $DC run --rm worker pytest -q -m "not live" "${@:2}" ;;
  lint)
    $DC run --rm --no-deps api sh -c "ruff check . && ruff format --check . && mypy"
    $DC_DEV run --rm --no-deps web sh -c "npm run lint && npm run typecheck && npm test"
    ;;
  gen-api) $DC_DEV run --rm web npm run gen:api ;;
  smoke) scripts/smoke.sh ;;
  e2e)
    # Browser tests need scripted models: run api and worker in demo mode, test, then restore the .env mode.
    LLM_MODE=fake $DC up -d --wait --force-recreate api worker
    set +e
    $DC --profile e2e run --rm --no-deps e2e npx playwright test "${@:2}"
    rc=$?
    set -e
    $DC up -d --wait --force-recreate api worker
    exit $rc ;;
  *)
    echo "Usage: scripts/dev.sh {init|sandbox|up|dev|down|logs|ps|test|test-all|lint|e2e|gen-api|smoke}"
    ;;
esac
