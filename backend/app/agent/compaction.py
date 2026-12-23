"""Compaction (plan 5.7): at 70 % of the effective context, keep parts 1-3 and the last 6 messages, and replace the
middle with a summary from the small model (Appendix A.6). One compaction per run; the next trigger is E6.
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.agent.context import PREFIX_PARTS
from app.agent.prompts import system_prompt
from app.llm.client import LlmRequest, LlmResult, ModelClient
from app.llm.tokens import count_messages
from app.sandbox.output import shown_lines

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
    return {k: v for k, v in m.items() if k not in {"thinking_blocks", "reasoning_content", "block_order"}}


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


MASK_MARK = "[hidden to save tokens:"
# The start of taskpack.PACK_HEADER (not imported: that would be an import cycle).
PACK_PREFIX = "## FILES as they were when this run started"
_PACK_FILE = re.compile(r"^### (\S+) \(", re.M)
MASK_MIN_CHARS = 400  # shorter results cost little to keep
# The newest view of each part of each file stays whole up to this many characters in all (ADR 0025): a model that
# read 3-5 files in one step lost some of them two steps later and read them again and again (live, 2026-12-12).
# ADR 0032: 24,000 could not hold a source file and its test file (humanize's number.py and test_number.py came to
# about 33,000 characters as read), so one of the two was always hidden and the model read it again.
MASK_FILE_KEEP_CHARS = 40_000
WRITE_TOOLS = frozenset({"write_file", "str_replace"})
_ARG_KEYS = ("path", "pattern", "command", "target", "paths")


def _call_index(messages: list[dict[str, Any]]) -> dict[str, tuple[str, dict[str, Any]]]:
    out: dict[str, tuple[str, dict[str, Any]]] = {}
    for m in messages:
        for c in m.get("tool_calls") or []:
            fn = c.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except (TypeError, ValueError):
                args = {}
            out[str(c.get("id"))] = (str(fn.get("name", "tool")), args if isinstance(args, dict) else {})
    return out


def mask_stub(name: str, args: dict[str, Any], content: str) -> str:
    what = next((f"{k}={str(args[k])[:80]}" for k in _ARG_KEYS if args.get(k)), "")
    lines = content.count("\n") + 1
    head = content.strip().splitlines()[0][:120] if content.strip() else ""
    return (
        f"{MASK_MARK} {name}({what}), {lines} lines, first line: {head!r}. "
        "Run the tool again if you need this output.]"
    )


def read_range(args: dict[str, Any], content: str | None = None) -> tuple[int, int]:
    """The lines a read_file call showed: from its result's footer when the window was cut short (ADR 0026), else the
    lines it asked for (its defaults: offset 1, limit 400)."""
    shown = shown_lines(content) if content else None
    if shown is not None:
        return shown
    try:
        start = max(1, int(args.get("offset") or 1))
        limit = max(1, int(args.get("limit") or 400))
    except (TypeError, ValueError):
        start, limit = 1, 400
    return start, start + limit - 1


def covered_lines(start: int, end: int, ranges: list[tuple[int, int]]) -> int:
    """How many of the lines start..end the ranges show (overlapping ranges count once)."""
    spans = sorted((max(s, start), min(e, end)) for s, e in ranges if s <= end and start <= e)
    total, last = 0, start - 1
    for s, e in spans:
        if e > last:
            total += e - max(s, last + 1) + 1
            last = e
    return total


def pinned_file_views(messages: list[dict[str, Any]], tool_idx: list[int], budget: int) -> set[int]:
    """The read_file results that stay whole although they are old: newest first, the newest view of each part of each
    file, until `budget` characters are used. Not pinned: a view whose every line newer reads show again, and a view of
    a file that was written or edited after it (it no longer shows the file). A view that newer reads cover only in
    part stays (ADR 0032): hiding it also hid the lines no newer read showed, so the model had to read them again."""
    if budget <= 0:
        return set()
    calls = _call_index(messages)
    pinned: set[int] = set()
    used = 0
    views: dict[str, list[tuple[int, int]]] = {}
    written: set[str] = set()
    for i in reversed(tool_idx):
        name, args = calls.get(str(messages[i].get("tool_call_id")), ("tool", {}))
        path = str(args.get("path") or "")
        if not path:
            continue
        if name in WRITE_TOOLS:
            written.add(path)
            continue
        content = messages[i].get("content")
        if (
            name != "read_file"
            or path in written
            or not isinstance(content, str)
            or content.startswith(MASK_MARK)
        ):
            continue
        start, end = read_range(args, content)
        seen = views.setdefault(path, [])
        if covered_lines(start, end, seen) == end - start + 1:
            continue
        seen.append((start, end))
        if used + len(content) <= budget:
            used += len(content)
            pinned.add(i)
    return pinned


def mask_old_results(
    messages: list[dict[str, Any]],
    keep: int,
    min_batch: int = 1,
    hidden: list[tuple[str, dict[str, Any]]] | None = None,
    file_budget: int = 0,
) -> int:
    """Replace old tool results with a one-line stub, in place (ADR 0013, C4). Returns how many were hidden.

    The newest `keep` tool results stay whole. Older results longer than MASK_MIN_CHARS are hidden, but only once at
    least `min_batch` of them are waiting: an endpoint that caches the prefix then breaks its cache rarely, while one
    that does not cache (min_batch 1) stops paying for old outputs on every step. Like SWE-agent and OpenHands, this
    hides observations instead of summarising them: no model call, and the model can always run the tool again.
    `hidden` collects the (tool, args) of each result hidden here, so the loop detector can forget them.
    `file_budget` > 0: the newest file views stay whole up to that many characters (`pinned_file_views`, ADR 0025).
    """
    tool_idx = [i for i in range(PREFIX_PARTS, len(messages)) if messages[i].get("role") == "tool"]
    # Results after the newest assistant turn have not been shown to the model yet: never hide those. A step that
    # reads more files than `keep` otherwise lost some of them unseen, and the model read them again and again until
    # the loop detector stopped the run (live eval T02, 2026-12-12).
    last_turn = max(
        (i for i in range(PREFIX_PARTS, len(messages)) if messages[i].get("role") == "assistant"), default=-1
    )
    old = [i for i in (tool_idx[:-keep] if keep > 0 else tool_idx) if i < last_turn]
    # The task pack (the FILES message after the task) ages like a tool result: hidden once `keep` newer tool results
    # follow it.
    packs = [
        i
        for i in range(PREFIX_PARTS, len(messages))
        if messages[i].get("role") == "user" and str(messages[i].get("content", "")).startswith(PACK_PREFIX)
    ]
    newer = tool_idx[-keep:] if keep > 0 else []
    old = sorted({*old, *(i for i in packs if newer and len([t for t in tool_idx if t > i]) >= keep)})
    pinned = pinned_file_views(messages, tool_idx, file_budget)
    old = [i for i in old if i not in pinned]
    todo = [
        i
        for i in old
        if isinstance(messages[i].get("content"), str)
        and len(messages[i]["content"]) > MASK_MIN_CHARS
        and not messages[i]["content"].startswith(MASK_MARK)
    ]
    if not todo or len(todo) < min_batch:
        return 0
    calls = _call_index(messages)
    for i in todo:
        m = messages[i]
        if m.get("role") == "user":
            files = ", ".join(_PACK_FILE.findall(m["content"])) or "the task's files"
            stub = f"{MASK_MARK} the FILES loaded at the start ({files}). read_file them again if you need them.]"
            messages[i] = {**m, "content": stub}
            continue
        name, args = calls.get(str(m.get("tool_call_id")), ("tool", {}))
        messages[i] = {**m, "content": mask_stub(name, args, m["content"])}
        if hidden is not None:
            hidden.append((name, args))
    return len(todo)


def estimate_tokens(messages: list[dict[str, Any]]) -> int:
    """Uncorrected estimate (the executor loop uses a per-run `TokenEstimator`)."""
    return count_messages(messages)
