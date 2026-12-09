"""The escalation judge's input (ADR 0012): a short evidence table, not the run's history.

The judge is a small model bound to the `judge` role (a local model first, then free small endpoints). It is asked only
when the rules cannot tell progress from being stuck; its answer is advice that `escalation.apply_judge` checks.
"""

from __future__ import annotations

from app.agent.progress import Attempt, Delta

CORE_CHARS = 160


def _cell(text: str, limit: int) -> str:
    one = " ".join(text.split()).replace("|", "/")
    return one if len(one) <= limit else one[: limit - 1] + "…"


def evidence(
    *,
    task_title: str,
    model: str,
    attempts: list[Attempt],
    deltas: list[Delta],
    run_attempts: int,
    max_attempts: int,
    elapsed_min: float,
    limit_min: float,
    cost_usd: float,
    budget_usd: float,
) -> str:
    """The judge's user message: the task, the limits, and one row per failed attempt."""
    rows = [
        "| # | Stage | Failing | Passed | Fixed | Broke | Code changed | Similar to earlier | Error (normalised) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for i, (a, d) in enumerate(zip(attempts, deltas, strict=True), start=1):
        error = a.core.split("\n")
        core = " / ".join(ln for ln in error if not ln.startswith(("stage ", "tests ")))
        rows.append(
            f"| {i} | {a.stage} | {a.bad if a.bad is not None else '?'} | {a.passed if a.passed is not None else '?'} "
            f"| {len(d.fixed)} | {len(d.broke)} | {'yes' if d.code_changed else 'no'} "
            f"| {d.similarity:.2f} | {_cell(core, CORE_CHARS)} |"
        )
    env = next((a.env for a in reversed(attempts) if a.env is not None), None)
    lines = [
        f"Task: {_cell(task_title, 200)}",
        f"Current model: {model}. Attempt {run_attempts} of {max_attempts} in this run. "
        f"Time {elapsed_min:.0f} of {limit_min:.0f} min. Cost ${cost_usd:.2f} of ${budget_usd:.2f}.",
        "",
        *rows,
    ]
    if attempts:
        lines.append(f"\nLatest diff: {attempts[-1].diff_lines} changed lines.")
    if env is not None:
        lines.append(f"Environment check: {env.describe()}.")
    lines.append("\nWhat should happen next: continue, fix_environment, escalate or stop?")
    return "\n".join(lines)
