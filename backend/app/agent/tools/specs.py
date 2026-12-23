"""Tool definitions sent to the model (plan section 5.6), in OpenAI function format, sorted by name.

The argument models validate what the model sends; their defaults are the plan's defaults.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReadFileArgs(_Args):
    path: str
    offset: int = Field(default=1, ge=1)
    # ADR 0013: 400 lines by default (was 2,000). A read stays in the history for every later step; the model asks
    # for more with offset, or a larger limit, when it needs it.
    limit: int = Field(default=400, ge=1, le=5000)


class WriteFileArgs(_Args):
    path: str
    content: str


class StrReplaceArgs(_Args):
    path: str
    old_str: str
    new_str: str
    replace_all: bool = False


class SearchArgs(_Args):
    pattern: str
    path: str = "."
    glob: str | None = None
    regex: bool = True
    case_sensitive: bool = False
    max_results: int = Field(default=50, ge=1, le=1000)  # ADR 0013: was 200


class ListDirArgs(_Args):
    path: str = "."
    depth: int = Field(default=2, ge=1, le=6)


class RepoMapArgs(_Args):
    paths: list[str] | None = None
    max_tokens: int = Field(default=2000, ge=200, le=8000)


class BashArgs(_Args):
    command: str
    timeout_s: int = Field(default=120, ge=1, le=900)
    workdir: str = "."


class RunTestsArgs(_Args):
    target: str | None = None


class GitDiffArgs(_Args):
    staged: bool = False


class TodoItem(_Args):
    id: str
    text: str
    status: Literal["pending", "in_progress", "done"] = "pending"


class TodoWriteArgs(_Args):
    items: list[TodoItem]


class AskUserArgs(_Args):
    question: str


class FinishToolArgs(_Args):
    status: Literal["done", "blocked"]
    summary: str = ""
    reason: Literal["plan_conflict", "missing_info", "other"] | None = None
    dispute: str = ""  # ADR 0052


ARGS: dict[str, type[_Args]] = {
    "ask_user": AskUserArgs,
    "bash": BashArgs,
    "finish": FinishToolArgs,
    "git_diff": GitDiffArgs,
    "list_dir": ListDirArgs,
    "read_file": ReadFileArgs,
    "repo_map": RepoMapArgs,
    "run_tests": RunTestsArgs,
    "search": SearchArgs,
    "str_replace": StrReplaceArgs,
    "todo_write": TodoWriteArgs,
    "write_file": WriteFileArgs,
}

DESCRIPTIONS = {
    "ask_user": (
        "Ask the user one question and wait for the answer. Use it only when the work depends on a choice that only "
        "the user can make and a wrong guess would waste the work (which of two behaviours they want, a target "
        "number). Not for what the request, the code or the tests already say. One question per task: put every "
        "choice you need into it."
    ),
    "bash": (
        "Run a shell command (bash -lc) in the project sandbox. Returns the exit code and the output (long output is "
        "shortened in the middle). Some commands need the user's approval or are blocked."
    ),
    "finish": (
        "End this run. status=done when the task is complete (the system then verifies it); status=blocked with a "
        "reason when it cannot be done. dispute: only when a logic-check test you were given contradicts the user's "
        "request; say why, quoting the request."
    ),
    "git_diff": "Show the diff of the worktree against the last checkpoint (staged=true: only staged changes).",
    "list_dir": "List files and folders (ignored files excluded) up to `depth` levels, max 500 entries.",
    "read_file": (
        "Read a text file. Returns numbered lines from `offset` (1-based), up to `limit` lines. A long window ends at "
        "a whole line with a note naming the lines shown and the offset to read next; read on from there instead of "
        "reading the same lines again. You must read a file before you edit or replace it."
    ),
    "repo_map": "Summarise code symbols (classes, functions, methods) per file, most relevant files first.",
    "run_tests": (
        "Run the project's test command, or a narrowed run for `target` (a test file or test id). Returns passed and "
        "failed counts, failing test ids and an output excerpt."
    ),
    "search": (
        "Search file contents with ripgrep (respects .gitignore). Returns path:line:text matches. `regex=false` "
        "searches for the literal text."
    ),
    "str_replace": (
        "Replace `old_str` with `new_str` in a file you have read. `old_str` must match exactly and be unique unless "
        "replace_all is true. Keeps line endings. Returns a small diff."
    ),
    "todo_write": "Replace the visible todo list for this task (items with id, text and status).",
    "write_file": (
        "Create a file, or replace a file you have read and that has not changed since. Prefer str_replace for edits."
    ),
}

READ_ONLY = frozenset({"read_file", "search", "list_dir", "repo_map", "git_diff"})
ASK_TOOLS = ("git_diff", "list_dir", "read_file", "repo_map", "search")
EXECUTOR_TOOLS = (
    "bash",
    "finish",
    "git_diff",
    "list_dir",
    "read_file",
    "repo_map",
    "run_tests",
    "search",
    "str_replace",
    "todo_write",
    "write_file",
)
EXECUTOR_ROLES = frozenset(
    {"open_executor", "frontier_executor", "devops_executor", "rescue", "cheap_executor"}
)


def _schema(name: str) -> dict[str, Any]:
    params = ARGS[name].model_json_schema()
    params.pop("title", None)
    for prop in params.get("properties", {}).values():
        prop.pop("title", None)
    defs = params.get("$defs", {})
    for d in defs.values():
        d.pop("title", None)
        for prop in d.get("properties", {}).values():
            prop.pop("title", None)
    return {
        "type": "function",
        "function": {"name": name, "description": DESCRIPTIONS[name], "parameters": params},
    }


def tool_names(role: str, *, ask_user: bool = False, todo: bool = True) -> tuple[str, ...]:
    if role in EXECUTOR_ROLES:
        # ADR 0013: no to-do list on small tasks.
        names = [n for n in EXECUTOR_TOOLS if todo or n != "todo_write"]
        return tuple(sorted((*names, "ask_user"))) if ask_user else tuple(names)
    if role in {"ask", "planner", "planner_deep"}:
        return ASK_TOOLS
    return ()


def tools_for(role: str, *, ask_user: bool = False, todo: bool = True) -> list[dict[str, Any]]:
    """Tool definitions for a role, sorted by name (byte-stable: part of the cache prefix)."""
    return [_schema(n) for n in sorted(tool_names(role, ask_user=ask_user, todo=todo))]
