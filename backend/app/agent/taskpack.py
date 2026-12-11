"""Task pack (ADR 0013, C1): the files a task probably needs, loaded by code into the task message.

Every live run began with 3 to 5 steps of `read_file` / `list_dir`, and each of those steps re-sent the whole
conversation. Like Aider (files plus a repo map with the request) and Agentless (find the place first, then fix), code
picks the files and hands their contents over at the start: the planner's `files_hint` and the files the user
mentioned, else the files that best match the code terms in the task. No model call is made.

The files are read with the same sandbox operation as `read_file`, and their hashes are recorded in the run's tool
runtime, so the model can edit them without reading them again.
"""

from __future__ import annotations

import re
from typing import Any

from app.agent.context import TaskBrief
from app.agent.tools.runtime import SECRET_GLOBS, ToolError, ToolRuntime
from app.core.logging import get_logger

log = get_logger(__name__)

MAX_FILES = 4
MAX_LINES = 250  # per file; the model reads the rest with read_file(offset=...)
MAX_CHARS = 24_000  # all files together, about 6k tokens
MAX_TERMS = 8
MAX_FOCUS_FILES = 20  # files the planner's repo map lists first (ADR 0014)
# The pack is its own user message after the task (ADR 0013): once the run has moved on, `mask_old_results` hides it
# like an old tool result, so it is not re-sent on every step; a fresh retry drops it.
PACK_HEADER = (
    "## FILES as they were when this run started (already counted as read; read_file only what is missing; after you "
    "edit a file, trust your edit, not this copy)"
)
HEADER = PACK_HEADER

_BACKTICK = re.compile(r"`([^`\n]{2,80})`")
_PATH = re.compile(
    r"(?<![\w/.-])((?:[\w.-]+/)*[\w-]+\.(?:py|pyi|js|jsx|mjs|ts|tsx|go|rs|java|kt|rb|php|cs|c|h|cc|cpp|hpp|swift|"
    r"scala|sql|sh|vue|svelte|toml|ya?ml|json))\b"
)
# Words that look like code: snake_case, camelCase / PascalCase with an inner capital, or a name followed by "(".
_SNAKE = re.compile(r"\b[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+\b")
_CAMEL = re.compile(r"\b[a-z]+[A-Z][A-Za-z0-9]*\b|\b[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*\b")
_CALL = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]{2,})\(")
_WORD = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")


def code_terms(text: str) -> tuple[list[str], list[str]]:
    """(file paths, code identifiers) named in a task text, in order of appearance."""
    paths = list(dict.fromkeys(_PATH.findall(text)))
    terms: list[str] = []
    for m in _BACKTICK.findall(text):
        m = m.strip().rstrip("()")
        if _PATH.fullmatch(m):
            paths.append(m)
        elif _WORD.match(m):
            terms.append(m.split(".")[-1])
    terms += _SNAKE.findall(text) + _CAMEL.findall(text) + _CALL.findall(text)
    path_words = {p.rsplit("/", 1)[-1].split(".")[0] for p in paths}
    terms = [t for t in dict.fromkeys(terms) if len(t) >= 3 and t not in path_words]
    return list(dict.fromkeys(paths)), terms[:MAX_TERMS]


def rank_matches(rg_output: str) -> list[str]:
    """Files from `rg --count-matches` output (path:count), most matches first."""
    counts: list[tuple[int, str]] = []
    for line in rg_output.splitlines():
        path, _, n = line.rpartition(":")
        if path and n.isdigit():
            counts.append((int(n), path.removeprefix("./")))
    return [p for _, p in sorted(counts, key=lambda c: (-c[0], c[1]))]


async def locate(runtime: ToolRuntime, text: str) -> list[str]:
    """Files that the task text names, then the files that best match its code terms (ripgrep, whole words)."""
    paths, terms = code_terms(text)
    if not terms:
        return paths
    cmd = ["rg", "--count-matches", "--word-regexp", "--fixed-strings", "--no-messages", "--color", "never"]
    for g in (*([] if runtime.ctx.allow_secrets else SECRET_GLOBS), "!*.lock", "!*.min.*", "!*.map"):
        cmd += ["--glob", g]
    for t in terms:
        cmd += ["-e", t]
    cmd += ["--", "."]
    res = await runtime.ctx.manager.exec(runtime.ctx.container, cmd, workdir=runtime.ctx.root, timeout_s=30)
    if res.exit_code not in (0, 1):
        return paths
    return list(dict.fromkeys([*paths, *rank_matches(res.stdout)]))


def _numbered(content: str, start: int) -> str:
    return "\n".join(f"{i:>5}\t{line}" for i, line in enumerate(content.splitlines(), start))


def _task_text(task: TaskBrief) -> str:
    return "\n".join([task.title, task.description, *task.acceptance])


async def focus_files(runtime: ToolRuntime, task: TaskBrief) -> list[str]:
    """The files a request is most likely about: those it names (and the user's @mentions), then the best ripgrep
    matches for its code terms. The planner's repo map lists them first (ADR 0014). Never raises."""
    hints = [f for f in task.files_hint if f]
    try:
        found = [*hints, *await locate(runtime, _task_text(task))]
    except Exception as exc:  # a better ranking only: the map is still built without it
        log.info("taskpack.focus_skipped", error_type=type(exc).__name__)
        found = hints
    return list(dict.fromkeys(found))[:MAX_FOCUS_FILES]


async def build_task_pack(runtime: ToolRuntime, task: TaskBrief, located: list[str] | None = None) -> str:
    """The FILES block for the task message, or "" when nothing useful was found. Never raises.

    `located`: files already found for this task (`focus_files`), so the search does not run twice."""
    try:
        files = list(dict.fromkeys(f for f in task.files_hint if f))
        if len(files) < 2:
            if located is None:
                located = await locate(runtime, _task_text(task))
            files += [f for f in located if f not in files]
        parts: list[str] = []
        total = 0
        for path in files[:MAX_FILES]:
            block = await _file_block(runtime, path)
            if not block:
                continue
            if total + len(block) > MAX_CHARS:
                if parts:
                    break
                block = block[:MAX_CHARS] + "\n[... cut; read_file for the rest]"
            parts.append(block)
            total += len(block)
        return HEADER + "\n\n" + "\n\n".join(parts) if parts else ""
    except Exception as exc:  # a head start only: the model can still search and read
        log.info("taskpack.skipped", error_type=type(exc).__name__)
        return ""


async def _file_block(runtime: ToolRuntime, path: str) -> str:
    try:
        rep: dict[str, Any] = await runtime.preload(path, MAX_LINES)
    except ToolError:
        return ""
    if rep.get("binary") or not str(rep.get("content", "")).strip():
        return ""
    total, end = int(rep.get("total_lines", 0)), int(rep.get("end", 0))
    more = f"lines 1-{end} of {total}; read_file(offset={end + 1}) for more"
    extent = more if end < total else f"{total} lines"
    content = str(rep["content"])
    if not re.match(r"^\s*\d+\t", content):  # the sandbox returns numbered lines; number them if it did not
        content = _numbered(content, 1)
    return f"### {rep['path']} ({extent})\n{content}"
