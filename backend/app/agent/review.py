"""Review (E8, plan 5.4 and 5.8): when a diff must be reviewed, and the reviewer's input.

A review is required when the routing rule says so, when the task carries a risk tag, when the diff is larger than
`review_diff_lines_over`, or when the task is sampled (`review_sample_rate`). Sampling is seeded by the task id, so the
same task always gets the same answer (reproducible runs and tests).
"""

from __future__ import annotations

import random

from app.agent.schemas import ReviewResult

REVIEW_RISK_TAGS = frozenset(
    {"auth", "crypto", "payments", "migration", "concurrency", "public_api", "security", "data_deletion"}
)
MAX_REVIEW_DIFF_LINES = 1500


def review_reason(
    *,
    required: bool,
    risk_tags: list[str],
    diff_lines: int,
    task_id: str,
    sample_rate: float,
    lines_over: int,
) -> str | None:
    """Why this diff needs a review, or None."""
    if diff_lines == 0:
        return None
    if required:
        return "the routing rule requires a review"
    risky = sorted(REVIEW_RISK_TAGS & set(risk_tags))
    if risky:
        return "risk: " + ", ".join(risky)
    if diff_lines > lines_over:
        return f"large diff ({diff_lines} lines)"
    if sample_rate > 0 and random.Random(task_id).random() < sample_rate:
        return "sampled for quality control"
    return None


def review_message(task_text: str, plan_excerpt: str, diff: str) -> str:
    lines = diff.splitlines()
    if len(lines) > MAX_REVIEW_DIFF_LINES:
        diff = (
            "\n".join(lines[:MAX_REVIEW_DIFF_LINES])
            + f"\n[... {len(lines) - MAX_REVIEW_DIFF_LINES} lines cut ...]"
        )
    parts = []
    if plan_excerpt:
        parts.append("## PLAN (excerpt)\n" + plan_excerpt.strip())
    parts.append("## TASK\n" + task_text.strip())
    parts.append("## DIFF\n```diff\n" + diff + "\n```")
    return "\n\n".join(parts)


def blocking(result: ReviewResult) -> bool:
    return result.verdict == "request_changes" or any(i.severity == "blocker" for i in result.issues)


def review_feedback(result: ReviewResult) -> str:
    lines = ["The code review found problems that must be fixed before the task can pass:"]
    for i in result.issues:
        where = f"{i.file}:{i.line}" if i.file and i.line else i.file or "general"
        fix = f" Fix: {i.fix}" if i.fix else ""
        lines.append(f"- [{i.severity}] {where}: {i.message}.{fix}")
    lines.append("Fix the blocker issues, run the checks, then call finish().")
    return "\n".join(lines)


def review_excerpt(result: ReviewResult) -> str:
    if not result.issues:
        return "No issues."
    return "\n".join(
        f"[{i.severity}] {i.file}{':' + str(i.line) if i.line else ''} {i.message}" for i in result.issues
    )
