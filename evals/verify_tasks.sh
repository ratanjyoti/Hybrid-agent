#!/usr/bin/env bash
# Checks every evaluation task in evals/tasks/*.yaml. For each task, in a fresh copy of its repo:
#   1. run setup and the repo's own checks (.agent/agent.yaml: test, plus typecheck if present)  -> must pass
#   2. copy in the hidden tests, run test_command                                                  -> must fail
#   3. copy the reference solution over the repo, run the repo's checks and test_command           -> must pass
# Prints one line per task, e.g. "T01 base-tests=pass hidden-before=fail hidden-after=pass",
# and exits non-zero if any expectation is not met.
#
# Usage (inside the sandbox image, never on the host):
#   docker run --rm -v "<path>/evals:/evals:ro" coding-agent-sandbox:latest bash /evals/verify_tasks.sh /evals [T01 ...]
# Set VERBOSE=1 to print the log of every failed expectation.
set -uo pipefail

EVALS_ROOT="$(cd "${1:?usage: verify_tasks.sh <evals-root> [task-id ...]}" && pwd)"
shift
# Paths inside task files are relative to the folder that contains evals/.
BASE_DIR="$(dirname "$EVALS_ROOT")"
SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT
# Share downloads between tasks (the sandbox image disables pip's cache by default). Mount a volume and set
# PIP_CACHE_DIR / npm_config_cache to keep the caches between runs.
unset PIP_NO_CACHE_DIR
export PIP_CACHE_DIR="${PIP_CACHE_DIR:-$SCRATCH/pip-cache}" npm_config_cache="${npm_config_cache:-$SCRATCH/npm-cache}"
export PIP_DEFAULT_TIMEOUT="${PIP_DEFAULT_TIMEOUT:-60}" PIP_RETRIES="${PIP_RETRIES:-10}"

# A private copy of PyYAML for reading the task files; it is not visible to the repos under test.
TOOLS="$SCRATCH/tools"
pip install -q --disable-pip-version-check --target "$TOOLS" "pyyaml==6.0.4" >/dev/null 2>&1 \
  || { echo "could not install pyyaml" >&2; exit 2; }

# Prints the value of a key as shell-safe lines: a list gives one item per line, a string one line.
field() {  # field <yaml-file> <key>
  PYTHONPATH="$TOOLS" python3 - "$1" "$2" <<'PY'
import sys, yaml
data = yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}
value = data.get(sys.argv[2])
if value is None:
    sys.exit(0)
for item in (value if isinstance(value, list) else [value]):
    print(item)
PY
}

run_list() {  # run_list <dir> <log> <command>... : runs each command with bash, stops at the first failure
  local dir="$1" log="$2"; shift 2
  local cmd
  for cmd in "$@"; do
    [ -z "$cmd" ] && continue
    echo "\$ $cmd" >>"$log"
    (cd "$dir" && bash -c "$cmd") >>"$log" 2>&1 || return 1
  done
  return 0
}

repo_checks() {  # repo_checks <dir> <log>: the repo's own test and typecheck commands
  local dir="$1" log="$2" cmds=()
  mapfile -t cmds < <(field "$dir/.agent/agent.yaml" test; field "$dir/.agent/agent.yaml" typecheck)
  [ "${#cmds[@]}" -gt 0 ] || { echo "no test command in .agent/agent.yaml" >>"$log"; return 1; }
  run_list "$dir" "$log" "${cmds[@]}"
}

status=0
shopt -s nullglob
tasks=("$EVALS_ROOT"/tasks/*.yaml)
if [ "$#" -gt 0 ]; then
  tasks=(); for id in "$@"; do tasks+=("$EVALS_ROOT/tasks/$id.yaml"); done
fi
[ "${#tasks[@]}" -gt 0 ] || { echo "no task files found" >&2; exit 2; }

for task in "${tasks[@]}"; do
  id="$(field "$task" id)"
  for key in id repo setup prompt hidden_tests solution test_command timeout_s difficulty tags; do
    [ -n "$(field "$task" "$key")" ] || { echo "$id: missing field '$key'" >&2; status=1; }
  done
  repo="$BASE_DIR/$(field "$task" repo)"
  hidden="$BASE_DIR/$(field "$task" hidden_tests)"
  solution="$BASE_DIR/$(field "$task" solution)"
  test_command="$(field "$task" test_command)"
  mapfile -t setup < <(field "$task" setup)

  work="$SCRATCH/$id/repo"
  log="$SCRATCH/$id/log.txt"
  mkdir -p "$work"
  cp -r "$repo/." "$work/"
  : >"$log"

  # Python repos get their own virtual environment so tasks cannot affect each other.
  if [ -f "$work/pyproject.toml" ]; then
    python3 -m venv "$SCRATCH/$id/venv" >>"$log" 2>&1
    export VIRTUAL_ENV="$SCRATCH/$id/venv"
    export PATH="$VIRTUAL_ENV/bin:$PATH"
  fi

  base="fail"; before="pass"; after="fail"
  # Setup downloads packages: retry it so a flaky network is not reported as a broken task.
  setup_ok=0
  for attempt in 1 2 3; do
    if run_list "$work" "$log" "${setup[@]}"; then setup_ok=1; break; fi
    echo "--- setup attempt $attempt failed" >>"$log"
  done
  if [ "$setup_ok" = 1 ] && repo_checks "$work" "$log"; then base="pass"; fi

  echo "--- hidden tests copied in" >>"$log"
  cp -r "$hidden/." "$work/"
  run_list "$work" "$log" "$test_command" || before="fail"

  echo "--- solution copied in" >>"$log"
  cp -r "$solution/." "$work/"
  if repo_checks "$work" "$log" && run_list "$work" "$log" "$test_command"; then after="pass"; fi

  if [ -f "$work/pyproject.toml" ]; then
    export PATH="${PATH#"$VIRTUAL_ENV/bin:"}"
    unset VIRTUAL_ENV
  fi

  echo "$id base-tests=$base hidden-before=$before hidden-after=$after"
  if [ "$base" != pass ] || [ "$before" != fail ] || [ "$after" != pass ]; then
    status=1
    if [ "${VERBOSE:-0}" = 1 ]; then
      echo "----- $id log -----" >&2
      tail -n 80 "$log" >&2
    fi
  fi
done
exit "$status"
