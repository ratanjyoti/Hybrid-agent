# ADR 0012: Progress-based escalation with environment checks and a small judge

- Status: accepted
- Date: 2026-12-09

## Context
Plan 5.4 escalates from the open executor on exact error signatures:
- E1 reflects once;
- E2 escalates when the same signature appears twice.

That breaks when the error text keeps changing. A model can keep producing new, slightly different failures, and every
one looks new. The loop then lives on `max_attempts` alone, and it cannot tell real progress (fewer failing tests) from
churn. It also spends frontier tokens on failures that no model can fix: a dead network, a full disk, a missing system
tool.

The owner proposed a three-stage check:
1. Embedding similarity between errors.
2. A deterministic progress analyzer.
3. A small local LLM judge (for example Qwen 7B) that suggests continue, fix the environment, escalate or stop.

Rules in code check the judge's advice and enforce the limits.

## Decision
1. **Similarity without embeddings.**
   - `signature.error_core()` normalises the failure (stage, exception, first app frame, failing tests, last 8 error
     lines), and `difflib.SequenceMatcher` compares cores. At 0.85 or above, two failures count as the same.
   - `loose_signature()` (stage, exception family, file) catches the same bug reworded.
   - Embeddings would add a model download and about 100 MB to the worker for little gain on short, normalised text.
2. **Progress analyzer** (`agent/progress.py`). Each failed check becomes an `Attempt` (stage reached, failing and
   passed counts, diff hash and size). `compare()` gives one verdict:
   - first;
   - progress: a later stage, fewer failures or more passes;
   - regression: an earlier stage, or tests that passed now fail;
   - stalled: no code change, or a similar error;
   - changed.
3. **Environment check** (`agent/envcheck.py`). The check spots network, disk or memory problems and missing tools or
   modules.
   - A missing project dependency gets one guided retry (trigger `ENV`).
   - Other environment problems stop the task, with the reason shown to the user. No model is billed for something it
     cannot fix.
4. **Deterministic rules decide first** (`escalation.assess`). The order:
   1. limits: 8 failed checks per task, or 30 minutes;
   2. environment;
   3. regression → escalate;
   4. an exact repeat → escalate;
   5. a loose repeat 3 times without progress → escalate;
   6. progress → keep reflecting, with 2 extra attempts allowed;
   7. stalled → escalate.
5. **The judge runs only for "changed"**, the one unclear case.
   - At most 2 calls per task.
   - It is a new registry role `judge`: `ollama-local` first, then free small endpoints (Haiku last in hybrid).
   - It answers a `JudgeVerdict` (action, reason, confidence) from an evidence table built by code, plus the user
     request (at most 1,500 characters).
   - `apply_judge` drops low-confidence answers (below 0.5), and caps "continue" at `max_attempts + 1`. If the judge
     fails, the rules decide.
6. **History in the handoff.** `Handoff.attempt_history` carries one line per failed check (at most 8), so the
   stronger model sees what was tried.
7. **New event `task.assessment`** (task_id, attempt, progress, action, trigger, reason; plus stage, detail,
   environment and judge). The UI ignores it for now; it is for logs and later display.

The review path (`after_check_failure`) is unchanged.

## Consequences
- Changing errors can no longer loop forever. Every path ends at a hard limit: failures, time or attempts.
- Real progress gets more open-model attempts before frontier spend; stalls and regressions escalate earlier.
- Environment faults stop cheaply, with a clear reason.
- The judge adds at most 2 small, usually local, calls per task. Tests use `fake-small`, so no paid calls.
- Threshold constants (0.85 similarity, 3 loose repeats, +2 progress bonus) are first guesses. Tune them with the M9
  evaluation.
