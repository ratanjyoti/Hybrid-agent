"""Message layout and prompt caching (plan section 5.7).

1. system: shared rules + role prompt. Cache breakpoint 1 (tool definitions, sorted by name, precede it).
2. user: project context: AGENTS.md / CLAUDE.md or the README head (max ~4k tokens), the repo map (max ~2k tokens),
   the verification commands. Cache breakpoint 2. Built from the worktree at its current commit and reused until the
   checkpoint changes.
3. user: plan excerpt + the task + the handoff (if any).
4. the conversation of this run.

Parts 1 and 2 hold no timestamps, IDs or anything else that changes between tasks of the same project and role.
"""

from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from app.agent.prompts import system_prompt
from app.agent.schemas import Handoff
from app.sandbox.detect import STAGES, VerifyConfig
from app.sandbox.manager import SandboxManager

INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md")
README_FILES = ("README.md", "README.rst", "README.txt", "README")
MAX_INSTRUCTION_CHARS = 16_000  # about 4k tokens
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


def _verify_lines(verify: VerifyConfig) -> list[str]:
    lines = []
    for stage in STAGES:
        cmds = getattr(verify, stage)
        if cmds:
            lines.append(f"- {stage}: " + " && ".join(cmds))
    if verify.test_narrow:
        lines.append(f"- one test: {verify.test_narrow}")
    return lines or ["- none configured (no automatic checks; .agent/agent.yaml can define them)"]


def render_project_context(instructions: str, source: str, repo_map: str, verify: VerifyConfig) -> str:
    parts = ["# Project context"]
    if instructions:
        text = instructions.strip()
        if len(text) > MAX_INSTRUCTION_CHARS:
            text = text[:MAX_INSTRUCTION_CHARS] + "\n[... cut ...]"
        parts.append(f"## Project instructions ({source})\n{text}")
    else:
        parts.append("## Project instructions\n(none found: no AGENTS.md, CLAUDE.md or README)")
    parts.append("## Repo map\n" + (repo_map.strip() or "(no source files with symbols)"))
    parts.append("## Verification commands\n" + "\n".join(_verify_lines(verify)))
    return "\n\n".join(parts) + "\n"


class ProjectContextCache:
    """Project context per (worktree, commit, verify config). Small in-process LRU."""

    def __init__(self, size: int = 64) -> None:
        self.size = size
        self._items: OrderedDict[str, str] = OrderedDict()

    async def get(self, manager: SandboxManager, container: Any, root: str, verify: VerifyConfig) -> str:
        head = await manager.exec(container, ["git", "rev-parse", "HEAD"], workdir=root, timeout_s=30)
        commit = head.stdout.strip() or "none"
        vhash = hashlib.sha1(json.dumps(verify.to_dict(), sort_keys=True).encode()).hexdigest()  # noqa: S324
        key = f"{getattr(container, 'name', '')}:{root}:{commit}:{vhash}"
        if key in self._items:
            self._items.move_to_end(key)
            return self._items[key]
        text = await build_project_context(manager, container, root, verify)
        self._items[key] = text
        while len(self._items) > self.size:
            self._items.popitem(last=False)
        return text


async def build_project_context(
    manager: SandboxManager, container: Any, root: str, verify: VerifyConfig
) -> str:
    instructions, source = "", ""
    for name in (*INSTRUCTION_FILES, *README_FILES):
        rep = await manager.fileops(
            container, {"op": "read_raw", "root": root, "path": name, "max_bytes": 200_000}
        )
        if rep.get("ok") and not rep.get("binary") and not rep.get("too_large") and rep.get("content"):
            instructions, source = str(rep["content"]), str(rep.get("path", name))
            break
    res = await manager.exec(
        container,
        ["python3", REPOMAP],
        workdir=root,
        stdin=json.dumps(
            {"root": root, "paths": None, "priority": [], "max_tokens": REPO_MAP_TOKENS}
        ).encode(),
        timeout_s=120,
    )
    try:
        repo_map = str(json.loads(res.stdout or "{}").get("map") or "")
    except json.JSONDecodeError:
        repo_map = ""
    return render_project_context(instructions, source, repo_map, verify)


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
    if h.signatures_seen:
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
    return "\n\n".join(parts)


def build_messages(
    role: str, project_context: str, task_text: str, *, system_extra: str = ""
) -> list[dict[str, Any]]:
    """Parts 1-3 of the layout. `cache` marks the two cache breakpoints (the client turns them into cache_control)."""
    return [
        {"role": "system", "content": system_prompt(role, extra=system_extra), "cache": True},
        {"role": "user", "content": project_context, "cache": True},
        {"role": "user", "content": task_text},
    ]
