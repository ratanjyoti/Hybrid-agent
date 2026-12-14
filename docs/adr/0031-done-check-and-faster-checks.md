# ADR 0031: Done check for the executor, and a faster model for checks

- Status: accepted
- Date: 2026-12-14

## Context
A live QA run on 2026-12-13 (hybrid profile, evaluation tasks T03, T07 and T08, $0 paid) found two kinds of waste.

**The executor did not stop when the work was done.** On T08, MiniMax's tests passed by about step 34. It then kept
checking by hand and never called `finish`. At step 37 the 240k-token run budget ran out (E5), and the restart
spent 27 more steps checking the same work again. About 15 of those steps read the installed library's source in
site-packages. T08 used 64 executor calls and 479k input tokens, 73% of the tokens in the whole run. The loop could
not tell that the tests had passed: the executor ran pytest through `bash`, and only `run_tests` recorded test
results.

**The checks waited on Kimi.** Kimi K3.1 Pro was first for the logic check (`checker`) and the sampled review
(`reviewer_lite`). The `llm_calls` table shows these latencies:

| Role | Model | Calls | Median | Max |
|---|---|---|---|---|
| checker | Kimi K3.1 Pro | 3 | 173 s | 316 s |
| checker | Nemotron 3 Ultra | 32 | 29 s | 170 s |
| reviewer_lite | Kimi K3.1 Pro | 8 | 83 s | 282 s |
| reviewer_lite | Nemotron 3 Ultra | 1 | 24 s | 24 s |

None of these calls failed. Both models are free on NVIDIA NIM, at 40 requests a minute per key.

## Decision
1. **Done check in the executor loop** (`agent/loop.py`):
   - The loop remembers the worktree fingerprint at the first passing test run. Passing means exit code 0, at least
     one test passed, none failed and no errors.
   - A later file change or a failing run clears it. Running the same passing tests again does not restart the count.
   - After `done_check_steps` steps without a change (default 3), one note asks the model to call `finish`, or to
     make the change that is still missing.
   - After as many steps again, the run ends as finished, and the system's own checks run (verifier, logic check,
     review). If they fail, their feedback starts a new loop as before. The new loop does not count the old passing
     tests.
   - If the run budget (E5) or the loop detector (E4) stops a run in this state, the run also ends as finished. The
     work is checked instead of restarted.
   - Setting: `done_check_steps` in `routing.yaml` (0 turns it off). The log line `run.done_check` records each case.
2. **`bash` records test runs.** A `bash` command that runs a known test runner (pytest, unittest, vitest, jest,
   mocha, go test, cargo test, npm/pnpm/yarn/bun test and others) has its output parsed like `run_tests`. The
   result counts only if the output shows passed, failed or error counts, so `pip install pytest` is not a test run.
3. **The executor prompt** asks for `finish` as soon as the tests pass after the last edit. It also says to read an
   installed library's source only when an error points into it.
4. **Nemotron 3 Ultra first for `checker` and `reviewer_lite`** in the hybrid and open_only profiles, with Kimi
   next. The checker already leaves out the executor's model, so Kimi checks the code when Nemotron 3 Ultra wrote
   it. Nemotron 3 Ultra was chosen over Nemotron 3.5 Super VL, which is faster in intake but has no checker or
   review history, and is a smaller model (120B, against Ultra's 550B).
5. **The owner's Models page override for hybrid `reviewer_lite`** (database `settings` row `routing`) put Kimi
   first. With the owner's approval it changed from `[kimi-k3.1-pro, glm-5.3, nemotron-3-ultra, claude-haiku-5-5]`
   to `[nemotron-3-ultra, kimi-k3.1-pro, glm-5.3, claude-haiku-5-5]`. Its other roles did not change. "Reset to
   defaults" on the Models page removes the whole override.

## Consequences
- A run whose tests pass stops within about 6 steps of the last edit, instead of running out its budget and
  restarting. On T08 that would have saved the 27-step restart and a few steps of run 1: roughly 30 calls and
  200k+ input tokens.
- The executor's own green tests can be narrow (one test file). Ending the run then hands the work to the full
  checks sooner. If something is missing, the checks fail and the executor gets their feedback: one extra
  verifier cycle, still cheaper than idle steps.
- Logic checks and reviews should take seconds to tens of seconds instead of minutes. Nemotron 3 Ultra's quality
  as a checker is not measured against Kimi's. A later evaluation run should compare how many real bugs each one
  finds. Until then, Kimi remains the second choice in both roles.
- More load on Nemotron 3 Ultra, which is also the hybrid devops_executor's second model and the advisor's fourth.
  With three NIM keys there is room, and a rate-limited call falls through to Kimi.
