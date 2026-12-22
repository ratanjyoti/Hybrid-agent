"""Handoff builder (plan 5.8): built by code from the run and the database; only `approaches_tried` comes from the
small model (Appendix A.7)."""

from __future__ import annotations

import json
import re
from typing import Any

from app.agent.compaction import PACK_PREFIX
from app.agent.schemas import FileStat, Handoff, LastVerification

MAX_DIFF_LINES = 300
MAX_LOG_CHARS = 12_000
MAX_EXCERPT_CHARS = 3_000
MAX_FEEDBACK_CHARS = 8000  # ADR 0052: the logic check's feedback, test code included
MAX_HISTORY_LINES = 8
_DIFF_FILE = re.compile(r"^diff --git a/(.+?) b/(.+)$")
_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.*\S)")


def diff_stats(diff: str) -> list[FileStat]:
    """Files and +/- line counts from a unified diff."""
    stats: list[FileStat] = []
    current: FileStat | None = None
    for line in diff.splitlines():
        m = _DIFF_FILE.match(line)
        if m:
            current = FileStat(path=m.group(2))
            stats.append(current)
            continue
        if current is None or line.startswith(("+++", "---")):
            continue
        if line.startswith("+"):
            current.additions += 1
        elif line.startswith("-"):
            current.deletions += 1
    return stats


def trim_diff(diff: str) -> str:
    """The diff when it has at most 300 lines; else empty (the file list with stats stands in)."""
    lines = diff.splitlines()
    return diff if len(lines) <= MAX_DIFF_LINES else ""


def run_log(messages: list[dict[str, Any]]) -> str:
    """A compact log of a run's conversation (after the 3 prefix messages) for the approaches-tried summary."""
    out: list[str] = []
    for m in messages[3:]:
        role = m.get("role")
        if role == "assistant":
            text = str(m.get("content") or "").strip()
            if text:
                out.append(f"ASSISTANT: {text[:600]}")
            for call in m.get("tool_calls") or []:
                fn = call.get("function") or {}
                out.append(f"TOOL CALL {fn.get('name')}: {str(fn.get('arguments') or '')[:300]}")
        elif role == "tool":
            out.append(f"TOOL RESULT: {str(m.get('content') or '')[:400]}")
        elif role == "user" and not str(m.get("content") or "").startswith(PACK_PREFIX):
            out.append(f"USER: {str(m.get('content') or '')[:800]}")
    text = "\n".join(out)
    return text[-MAX_LOG_CHARS:]


def parse_bullets(text: str, limit: int = 5) -> list[str]:
    bullets = [m.group(1) for line in text.splitlines() if (m := _BULLET.match(line))]
    return bullets[:limit]


FEEDBACK_TAIL_CHARS = 2000


def cut_middle(text: str, limit: int, tail: int = FEEDBACK_TAIL_CHARS) -> str:
    """Keep the head and the tail of a long text. The logic check's feedback ends with why the checker kept its tests
    and how to object to one (ADR 0052): a head-only cut lost exactly that part."""
    if len(text) <= limit:
        return text
    marker = "\n[...]\n"
    return text[: limit - tail - len(marker)] + marker + text[-tail:]


def build_handoff(
    *,
    task: dict[str, Any],
    plan_excerpt: str,
    diff: str,
    stage: str | None,
    failing_tests: list[str],
    excerpt: str,
    signatures: list[str],
    approaches: list[str],
    trigger: str,
    from_model: str,
    attempt_history: list[str] | None = None,
    feedback: str = "",
) -> Handoff:
    last = (
        LastVerification(
            stage=stage,
            failing_tests=failing_tests,
            excerpt=excerpt[-MAX_EXCERPT_CHARS:],
            feedback=cut_middle(feedback, MAX_FEEDBACK_CHARS),
        )
        if stage
        else None
    )
    return Handoff(
        task=json.loads(json.dumps(task, default=str)),
        plan_excerpt=plan_excerpt,
        files_touched=diff_stats(diff),
        diff=trim_diff(diff),
        last_verification=last,
        signatures_seen=signatures,
        approaches_tried=approaches,
        attempt_history=list(attempt_history or [])[-MAX_HISTORY_LINES:],
        trigger=trigger,
        from_model=from_model,
    )
