# ADR 0009: Evaluation harness v1 (M9)

- Status: accepted
- Date: 2026-12-09

## Context
Plan section 15 describes the task format, the runner, the metrics, the statistics, the CLI and the `/evals` UI. It
leaves open several things:
- how the runner drives sessions
- how a run pins a routing profile
- what demo mode does with the tasks
- how the owner's approval of a real run is recorded
- what "the session's own verifier passed" means

## Decision
1. **One runner, in-process.** `app/evals/runner.py::EvalRunner` imports each task repo, creates the session and its
   first message, and calls `run_session_turn` directly with plans auto-approved. It does not queue a job per task.
   The CLI (`python -m app.evals.run`) and the `run_eval` job (started from the Evals page) both use it. As a result,
   a run does not compete with user sessions for worker slots, and the runner can wait for each task with its
   `timeout_s`. Only one run may be active at a time.
2. **Evaluation projects are ordinary projects with `settings.kind = "eval"`.** The project pins its profile with
   `settings.routing_profile`, which `SessionTurn._load` applies through `Registry.with_profile`. Project lists and
   the session sidebar leave these projects and their sessions out; the Evals page links to them. Session
   containers are removed after each task. Volumes are kept, so a transcript and its workspace can still be
   inspected.
3. **Hidden tests run after the agent finishes.** They are copied into the session worktree, and the task's
   `setup` runs again, followed by its `test_command`, in the session's sandbox.
   - `resolved` is the test command's exit code 0.
   - `own_verifier_passed` means the session's last `test` or `acceptance` check passed and every task of the
     session passed.
   - A false pass is `own_verifier_passed` with `resolved` false.
4. **Task files gain an optional `solution` folder** (a reference solution: whole files at repo paths). This adds a
   field to the plan's format. `evals/verify_tasks.sh` uses the solution to prove each task:
   - its base tests pass
   - its hidden tests fail before the change
   - its hidden tests pass after the change

   Demo mode uses the same solution.
5. **Demo mode is a pipeline test, not a measurement.** With `LLM_MODE=fake` the runner generates one script per
   task (`[fake:eval-<id>]`). The script reads the files the solution changes, writes them and finishes. To keep the
   profiles apart, the `frontier_only` profile runs the executor and ask roles on the demo frontier model. Costs
   therefore differ between profiles, and resolve rates do not (both apply the same solution).
6. **Approval of real runs.** In live mode the CLI starts only with `--yes`. The API requires
   `approved_estimate_usd` to be at least the current estimate; the New run dialog sends it only after the owner
   ticks the approval box. Every run has a required cost cap. Once spending reaches the cap, the remaining tasks are
   recorded as skipped. The estimate is deliberately high:
   - token budgets by difficulty
   - priced at the models each profile would pick now
   - a 1.5x margin

   Free trial endpoints count as USD 0.
7. **Statistics have no SciPy.**
   - McNemar's exact test is the two-sided binomial tail computed with `math.comb`.
   - The bootstrap uses 2,000 resamples with a fixed seed and resamples pairs together.
   - Non-inferiority uses a 5-point margin on the lower bound of the resolve-rate difference.
   - The first profile is compared with each of the others.

8. **Dataset details beyond Appendix D.**
   - Task files carry a `solution` field: the folder of full replacement files used by demo mode and by
     `evals/verify_tasks.sh`.
   - Setup commands use `pip install -q -e .[dev]`.
   - The Python fixtures pin httpx2, not httpx, because Starlette's TestClient now prefers httpx2.
   - `verify_tasks.sh` checks every task three ways: the repo's own tests pass, the hidden tests fail before the
     solution, and they pass after it.
9. **Shared package cache for eval runs.**
   - Every item installs the same fixture dependencies, and on a slow link that took minutes per item.
   - The runner mounts one named volume, `EVAL_CACHE_VOLUME` (default `coding-agent-evals-cache`), over each eval
     sandbox's `/workspace/.cache`. `SandboxManager.ensure_cache_volume` creates it and hands it to the sandbox user
     once, using a short root container with no network and only the ownership capabilities.
   - User projects keep their own cache on the project volume, so they never share packages with each other.

## Consequences
- The fake-mode acceptance run (10 tasks x 2 profiles) exercises the real sandbox, verifier, hidden tests and
  statistics without spending anything.
- Eval volumes accumulate. They are small, but delete old eval projects through the API to reclaim them.
- A worker restart during a run marks the run failed. The API reports it as failed once its job is interrupted.
