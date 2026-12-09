# Evaluation tasks (Phase 1)

The 10 sample tasks of plan Appendix D, used by the evaluation harness (plan section 15).

## Layout

```
evals/
  tasks/T01.yaml ... T10.yaml     one file per task
  fixtures/repos/<repo>/          starting repositories (each has its own passing tests and .agent/agent.yaml)
    py-todo-api/                  FastAPI + sqlite3 todo API (T01-T04, T10)
    ts-utils/                     TypeScript helpers + Vitest (T05-T07)
    py-cli/                       Typer bookmarks CLI (T08, T09)
  fixtures/hidden/<id>/           hidden tests, copied into the repo root after the agent finishes
  fixtures/solutions/<id>/        reference solution: full replacement files at repo-relative paths
  verify_tasks.sh                 checks that every task is well-formed and solvable
```

## Task file format

All fields are required. Paths are relative to the folder that contains `evals/`.

```yaml
id: T01
repo: evals/fixtures/repos/py-todo-api
setup: ["pip install -q -e .[dev]"]       # run in the repo root before the agent starts
prompt: >-
  Add filtering by completion state to GET /todos ...
hidden_tests: evals/fixtures/hidden/T01  # contents copied to the repo root, keeping relative paths
solution: evals/fixtures/solutions/T01   # reference solution, never shown to the agent
test_command: "pytest -q tests/hidden"   # run with bash in the repo root; exit code 0 = resolved
timeout_s: 1200
difficulty: easy                         # easy | medium | hard
tags: [python, fastapi, feature]
```

## How the runner uses a task

1. Create a fresh project from `repo` and run `setup`.
2. Run the agent session with `prompt` (Build mode, plans auto-approved).
3. Copy everything under `hidden_tests` into the repo root (`tests/hidden/...`). The hidden tests only check behaviour
   that the prompt states, and they are self-contained (own fixtures, no network, no real sleeping).
4. Run `test_command`; exit code 0 means resolved. If the session's own verifier passed but this fails, it is a
   false pass.

`solution` is only used by `verify_tasks.sh` (and by people reviewing the tasks); it must never be copied into an
agent's workspace.

## Checking the tasks

`verify_tasks.sh` runs inside the sandbox image. For each task, in a fresh copy of its repo, it checks that the repo's
own checks pass, that the hidden tests fail before the change, and that the repo's checks and the hidden tests pass
after the reference solution is copied in:

```
MSYS_NO_PATHCONV=1 docker run --rm -v "$(cygpath -w "$PWD")/evals:/evals:ro" coding-agent-sandbox:latest \
  bash /evals/verify_tasks.sh /evals            # optional: task ids, e.g. T01 T05; VERBOSE=1 prints logs
```

(On Linux or macOS use `-v "$PWD/evals:/evals:ro"`.) On a slow network, keep the package caches between runs with
`-u root -v coding-agent-evals-cache:/cache -e PIP_CACHE_DIR=/cache/pip -e npm_config_cache=/cache/npm`. Expected output: one line per task,
`T01 base-tests=pass hidden-before=fail hidden-after=pass`; the exit code is non-zero if any line differs.

## Adding a task

Add `tasks/<id>.yaml`, hidden tests under `fixtures/hidden/<id>/tests/hidden/` (unique file names), the reference
solution under `fixtures/solutions/<id>/`, then run `verify_tasks.sh`. Generated files (`node_modules`,
`*.egg-info`, `__pycache__`) must never be written into `fixtures/`: always work on a copy inside a container.
