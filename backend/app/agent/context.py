"""Message layout and prompt caching (plan section 5.7).

1. system: shared rules + role prompt. Cache breakpoint 1 (tool definitions, sorted by name, precede it).
2. user: project context: AGENTS.md / CLAUDE.md or the README head (max ~4k tokens), the repo map (max ~2k tokens),
   the verification commands. Cache breakpoint 2. Built from the worktree at its current commit and reused until the
   checkpoint changes. The planner's map lists the files that match the request first (ADR 0014); its prefix is
   planner-only anyway, because the system prompt differs per role. On an endpoint that caches nothing, an executor
   run sends a slim part 2 after its first file change: no README and no repo map (ADR 0045).
3. user: plan excerpt + the task + the handoff (if any).
4. the conversation of this run.

Parts 1 and 2 hold no timestamps, IDs or anything else that changes between tasks of the same project and role.
"""

from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from app.agent.prompts import system_prompt
from app.agent.schemas import Handoff
from app.sandbox.detect import STAGES, VerifyConfig
from app.sandbox.manager import SandboxManager

INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md")
README_FILES = ("README.md", "README.rst", "README.txt", "README")
MAX_INSTRUCTION_CHARS = 16_000  # about 4k tokens: AGENTS.md / CLAUDE.md, written for agents
# About 1.5k tokens: a README is mostly for people, and it is sent on every step (ADR 0013).
MAX_README_CHARS = 6_000
REPO_MAP_TOKENS = 2000
REPOMAP = "/opt/agent-tools/repomap.py"
PREFIX_PARTS = 3  # system, project context, task: never compacted


@dataclass
class TaskBrief:
    title: str
    description: str = ""
    acceptance: list[str] = field(default_factory=list)
    files_hint: list[str] = field(default_factory=list)
    key: str = ""  # the plan's task id (t1, t2...)
    todo: bool = True  # offer todo_write (ADR 0013: not for small tasks, where it only adds steps)
    advice: str = ""  # the advisor's fix plan (ADR 0013), rendered after the handoff


def _verify_lines(verify: VerifyConfig) -> list[str]:
    lines = []
    for stage in STAGES:
        cmds = getattr(verify, stage)
        if cmds:
            lines.append(f"- {stage}: " + " && ".join(cmds))
    if verify.test_narrow:
        lines.append(f"- one test: {verify.test_narrow}")
    return lines or ["- none configured (no automatic checks; .agent/agent.yaml can define them)"]


def render_project_context(
    instructions: str, source: str, repo_map: str, verify: VerifyConfig, *, focused: bool = False
) -> str:
    parts = ["# Project context"]
    if instructions:
        text = instructions.strip()
        limit = MAX_INSTRUCTION_CHARS if source.rsplit("/", 1)[-1] in INSTRUCTION_FILES else MAX_README_CHARS
        if len(text) > limit:
            text = text[:limit] + "\n[... cut ...]"
        parts.append(f"## Project instructions ({source})\n{text}")
    else:
        parts.append("## Project instructions\n(none found: no AGENTS.md, CLAUDE.md or README)")
    heading = "## Repo map (files that match the request first)" if focused else "## Repo map"
    parts.append(heading + "\n" + (repo_map.strip() or "(no source files with symbols)"))
    parts.append("## Verification commands\n" + "\n".join(_verify_lines(verify)))
    return "\n\n".join(parts) + "\n"


README_SLIM = (
    "## Project instructions\n({source} was shown at the start of this run and is left out of later steps to save "
    "tokens; read_file it if you need it again.)"
)
REPO_MAP_SLIM = (
    "## Repo map\n(Shown at the start of this run and left out of later steps to save tokens: call repo_map or "
    "search to look around.)"
)
SLIM_MIN_CHARS = 400  # a smaller saving is not worth a changed prefix


def slim_project_context(text: str) -> str | None:
    """The project context without the README and the repo map, or None when there is nothing worth leaving out
    (ADR 0045). Instructions written for agents (AGENTS.md, CLAUDE.md) and the verification commands stay.

    Parses the layout `render_project_context` writes; the README text comes before the two headings searched for
    from the end, so its own headings cannot be mistaken for them."""
    head = "# Project context\n\n## Project instructions"
    map_at = text.rfind("\n\n## Repo map")
    verify_at = text.rfind("\n\n## Verification commands\n")
    if not text.startswith(head) or map_at < 0 or verify_at < map_at:
        return None
    instructions = text[len("# Project context\n\n") : map_at]
    first = instructions.split("\n", 1)[0]
    source = first[len("## Project instructions (") : -1] if first.endswith(")") and "(" in first else ""
    if source and source.rsplit("/", 1)[-1] not in INSTRUCTION_FILES:
        instructions = README_SLIM.format(source=source)
    slim = "\n\n".join(["# Project context", instructions, REPO_MAP_SLIM]) + text[verify_at:]
    return slim if len(text) - len(slim) >= SLIM_MIN_CHARS else None


class ProjectContextCache:
    """Project context per (worktree, commit, verify config, map priority). Small in-process LRU."""

    def __init__(self, size: int = 64) -> None:
        self.size = size
        self._items: OrderedDict[str, str] = OrderedDict()

    async def get(
        self,
        manager: SandboxManager,
        container: Any,
        root: str,
        verify: VerifyConfig,
        *,
        priority: Sequence[str] = (),
    ) -> str:
        """`priority`: files the repo map lists first (the planner's request focus, ADR 0014); empty for executors."""
        head = await manager.exec(container, ["git", "rev-parse", "HEAD"], workdir=root, timeout_s=30)
        commit = head.stdout.strip() or "none"
        vhash = hashlib.sha1(json.dumps(verify.to_dict(), sort_keys=True).encode()).hexdigest()  # noqa: S324
        key = f"{getattr(container, 'name', '')}:{root}:{commit}:{vhash}"
        if priority:
            key += ":" + hashlib.sha1("\n".join(priority).encode()).hexdigest()  # noqa: S324
        if key in self._items:
            self._items.move_to_end(key)
            return self._items[key]
        text = await build_project_context(manager, container, root, verify, priority=priority)
        self._items[key] = text
        while len(self._items) > self.size:
            self._items.popitem(last=False)
        return text


async def build_project_context(
    manager: SandboxManager, container: Any, root: str, verify: VerifyConfig, *, priority: Sequence[str] = ()
) -> str:
    instructions, source = "", ""
    for name in (*INSTRUCTION_FILES, *README_FILES):
        rep = await manager.fileops(
            container, {"op": "read_raw", "root": root, "path": name, "max_bytes": 200_000}
        )
        if rep.get("ok") and not rep.get("binary") and not rep.get("too_large") and rep.get("content"):
            # An AGENTS.md that is a symlink resolves to its target's path; keep the name found, so the instructions
            # still count as written for agents (the larger limit, and they stay when the context is slimmed).
            instructions = str(rep["content"])
            source = name if name in INSTRUCTION_FILES else str(rep.get("path", name))
            break
    res = await manager.exec(
        container,
        ["python3", REPOMAP],
        workdir=root,
        stdin=json.dumps(
            {"root": root, "paths": None, "priority": list(priority), "max_tokens": REPO_MAP_TOKENS}
        ).encode(),
        timeout_s=120,
    )
    try:
        repo_map = str(json.loads(res.stdout or "{}").get("map") or "")
    except json.JSONDecodeError:
        repo_map = ""
    return render_project_context(instructions, source, repo_map, verify, focused=bool(priority))


def render_handoff(h: Handoff) -> str:
    lines = [
        f"## HANDOFF from an earlier attempt ({h.trigger or 'new run'}, model {h.from_model or 'unknown'})"
    ]
    if h.files_touched:
        lines.append(
            "Files touched: "
            + ", ".join(f"{f.path} (+{f.additions} -{f.deletions})" for f in h.files_touched)
        )
    if h.last_verification is not None:
        lv = h.last_verification
        lines.append(f"Last verification: stage {lv.stage} failed")
        if lv.failing_tests:
            lines.append("Failing tests: " + ", ".join(lv.failing_tests))
        if lv.excerpt:
            lines.append("Output excerpt:\n" + lv.excerpt)
        if lv.feedback:
            lines.append("What the check said:\n" + lv.feedback)
    if h.attempt_history:
        lines.append("Earlier failed checks (oldest first):\n" + "\n".join(h.attempt_history))
    elif h.signatures_seen:
        lines.append("Error signatures seen: " + ", ".join(h.signatures_seen))
    if h.approaches_tried:
        lines.append("Approaches tried:\n" + "\n".join(f"- {a}" for a in h.approaches_tried))
    if h.diff:
        lines.append("Current diff:\n" + h.diff)
    return "\n".join(lines)


def task_message(task: TaskBrief, plan_excerpt: str = "", handoff: Handoff | None = None) -> str:
    parts = []
    if plan_excerpt:
        parts.append("## PLAN (excerpt)\n" + plan_excerpt.strip())
    header = f"## TASK {task.key}" if task.key else "## TASK"
    body = [header + "\n" + task.title.strip()]
    if task.description.strip():
        body.append(task.description.strip())
    if task.acceptance:
        body.append("Acceptance criteria:\n" + "\n".join(f"- {a}" for a in task.acceptance))
    if task.files_hint:
        body.append("Files that probably matter: " + ", ".join(task.files_hint))
    parts.append("\n\n".join(body))
    if handoff is not None:
        parts.append(render_handoff(handoff))
    if task.advice.strip():
        parts.append(
            "## ADVICE from the advisor (a stronger model that read the task"
            + (" and the failed attempt" if handoff is not None else "")
            + "). Follow it unless the code shows it is wrong:\n"
            + task.advice.strip()
        )
    return "\n\n".join(parts)


def _has_text(content: Any) -> bool:
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        return any(isinstance(b, dict) and str(b.get("text", "")).strip() for b in content)
    return False


def with_rolling_cache(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The messages with a third cache breakpoint on the newest message that has text (ADR 0013, F1).

    Parts 1 and 2 carry fixed breakpoints; without this one, Claude bills the whole conversation after them at the full
    input price on every step. With it, each step reads all earlier steps from the cache. The marker is dropped for
    models that cache automatically (`prepare_messages`), and `state.messages` itself is never changed.
    """
    out = list(messages)
    for i in range(len(out) - 1, PREFIX_PARTS - 2, -1):  # down to the task message (part 3)
        if out[i].get("cache"):
            return out
        if _has_text(out[i].get("content")):
            out[i] = {**out[i], "cache": True}
            return out
    return out


def build_messages(
    role: str, project_context: str, task_text: str, *, system_extra: str = ""
) -> list[dict[str, Any]]:
    """Parts 1-3 of the layout. `cache` marks the two cache breakpoints (the client turns them into cache_control)."""
    return [
        {"role": "system", "content": system_prompt(role, extra=system_extra), "cache": True},
        {"role": "user", "content": project_context, "cache": True},
        {"role": "user", "content": task_text},
    ]
