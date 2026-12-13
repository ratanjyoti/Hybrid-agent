"""Role prompts (plan section 5.9, Appendix A), stored as Markdown files next to this module.

Every system prompt is the shared rules followed by the role prompt. The text is byte-stable: no dates, IDs or other
values that change between calls (plan 5.7), so the system message can be a cache prefix. Values that change (the
request, the task, a handoff) go into user messages.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"

ROLE_PROMPT = {
    "intake": "intake",
    "intake_analyst": "intake_analyst",  # ADR 0029
    "planner": "planner",
    "open_executor": "executor",
    "frontier_executor": "executor",
    "devops_executor": "executor",
    "rescue": "executor",
    "cheap_executor": "executor",  # ADR 0028
    "reviewer": "reviewer",
    "ask": "ask",
    "small": "compaction",
    "judge": "judge",
    "planner_deep": "planner",
    "reviewer_lite": "reviewer",
    "advisor": "advisor",
    "checker": "checker",  # ADR 0016
    "checker_deep": "checker",
}
# ADR 0013 (F7): the paid executors get a short extra block (output is their most expensive part; ADR 0028 adds the
# cheap executor).
FRONTIER_EXECUTORS = frozenset({"frontier_executor", "devops_executor", "rescue", "cheap_executor"})


@cache
def load(name: str) -> str:
    return (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8").strip()


def system_prompt(role: str, *, extra: str = "") -> str:
    """Shared rules + the role's prompt (+ a fixed extra block such as a JSON schema)."""
    parts = ["Rules:\n" + load("shared"), load(ROLE_PROMPT.get(role, role))]
    if role in FRONTIER_EXECUTORS:
        parts.append(load("executor_frontier"))
    if extra:
        parts.append(extra.strip())
    return "\n\n".join(parts) + "\n"
