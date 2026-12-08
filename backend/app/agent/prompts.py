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
    "planner": "planner",
    "open_executor": "executor",
    "frontier_executor": "executor",
    "devops_executor": "executor",
    "rescue": "executor",
    "reviewer": "reviewer",
    "ask": "ask",
    "small": "compaction",
}


@cache
def load(name: str) -> str:
    return (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8").strip()


def system_prompt(role: str, *, extra: str = "") -> str:
    """Shared rules + the role's prompt (+ a fixed extra block such as a JSON schema)."""
    parts = ["Rules:\n" + load("shared"), load(ROLE_PROMPT.get(role, role))]
    if extra:
        parts.append(extra.strip())
    return "\n\n".join(parts) + "\n"
