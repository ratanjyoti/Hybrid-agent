"""Compaction (plan 5.7): at 70 % of the effective context, keep parts 1-3 and the last 6 messages, and replace the
middle with a summary from the small model (Appendix A.6). One compaction per run; the next trigger is E6.
"""

from __future__ import annotations

import json
from typing import Any

from app.agent.context import PREFIX_PARTS
from app.agent.prompts import system_prompt
from app.llm.client import LlmRequest, LlmResult, ModelClient

KEEP_TAIL = 6
TRANSCRIPT_MAX_CHARS = 120_000
SUMMARY_HEADER = "[Summary of the earlier part of this run, written when the context was compacted]"


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
    return ""


def render_transcript(messages: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for m in messages:
        role = m.get("role")
        if role == "assistant":
            text = _text(m.get("content")).strip()
            if text:
                lines.append(f"ASSISTANT: {text[:4000]}")
            for c in m.get("tool_calls") or []:
                fn = c.get("function") or {}
                lines.append(f"TOOL CALL {fn.get('name', '')}: {str(fn.get('arguments', ''))[:600]}")
        elif role == "tool":
            lines.append(f"TOOL RESULT: {_text(m.get('content'))[:2000]}")
        else:
            lines.append(f"USER: {_text(m.get('content'))[:4000]}")
    text = "\n".join(lines)
    return text[-TRANSCRIPT_MAX_CHARS:]


def split_for_compaction(messages: list[dict[str, Any]]) -> tuple[int, int] | None:
    """(start, cut) of the middle to summarise, or None when there is nothing to compact.

    The kept tail never starts with a tool result whose call would be summarised away.
    """
    start = min(PREFIX_PARTS, len(messages))
    cut = len(messages) - KEEP_TAIL
    while cut > start and messages[cut].get("role") == "tool":
        cut -= 1
    if cut <= start:
        return None
    return start, cut


def _strip_reasoning(m: dict[str, Any]) -> dict[str, Any]:
    # Thinking blocks are only valid in the conversation that produced them; after compaction the history differs.
    return {k: v for k, v in m.items() if k not in {"thinking_blocks", "reasoning_content"}}


async def compact(
    messages: list[dict[str, Any]], client: ModelClient, *, run_key: str, profile: str | None = None
) -> tuple[list[dict[str, Any]], LlmResult] | None:
    bounds = split_for_compaction(messages)
    if bounds is None:
        return None
    start, cut = bounds
    request = LlmRequest(
        role="small",
        messages=[
            {"role": "system", "content": system_prompt("small")},
            {"role": "user", "content": render_transcript(messages[start:cut])},
        ],
        max_tokens=1500,
        profile=profile,
        run_key=f"{run_key}:compaction",
    )
    result = await client.complete(request)
    summary = {"role": "user", "content": f"{SUMMARY_HEADER}\n{result.text.strip() or '(empty summary)'}"}
    new = [*messages[:start], summary, *(_strip_reasoning(m) for m in messages[cut:])]
    return new, result


def estimate_tokens(messages: list[dict[str, Any]]) -> int:
    return len(json.dumps(messages, default=str)) // 4
