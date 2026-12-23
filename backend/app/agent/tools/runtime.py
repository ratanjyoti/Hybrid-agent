"""Tool runtime: runs the model's tool calls in the session sandbox (plan section 5.6).

- read-only tools (read, search, list, repo map, diff) in one reply run concurrently, at most 6 at once; every other
  tool runs alone, in the order the model sent it (so writes to one path and `bash` calls keep their order)
- read-before-edit: `write_file` and `str_replace` send the sha256 recorded by `read_file` in this run; the sandbox
  refuses the edit if the file changed since
- `bash` passes the command policy first (plan 12); "ask" commands need the approval hook (M5), otherwise they are
  refused; output streams as `tool.output` events; the stop button kills the process group
- outputs to the model are shortened to the first 2,000 + last 8,000 characters
- every call emits `tool.started` / `tool.completed` (+ `file.changed`) and is stored in `tool_calls`
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import posixpath
import re
import shlex
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from app.agent.schemas import FinishArgs
from app.agent.tools.specs import (
    ARGS,
    READ_ONLY,
    AskUserArgs,
    BashArgs,
    FinishToolArgs,
    GitDiffArgs,
    ListDirArgs,
    ReadFileArgs,
    RepoMapArgs,
    RunTestsArgs,
    SearchArgs,
    StrReplaceArgs,
    TodoWriteArgs,
    WriteFileArgs,
)
from app.core.ids import new_id
from app.core.logging import get_logger, redact_text
from app.events.writer import Coalescer, EventSink, split_utf8
from app.llm.client import ToolCall
from app.sandbox.detect import VerifyConfig
from app.sandbox.manager import ExecResult, SandboxError, SandboxManager
from app.sandbox.output import (
    CUT_LINE_MARKER,
    clean_command_output,
    cut_read_window,
    read_footer,
    shape_command_output,
    truncate_for_model,
)
from app.sandbox.policy import classify
from app.sandbox.secret_files import SECRET_GLOBS as SECRET_GLOBS  # re-exported (taskpack)
from app.sandbox.secret_files import SECRET_PATHSPECS, is_secret

log = get_logger(__name__)

MAX_PARALLEL = 6
LIVE_OUTPUT_CAP = 200_000  # characters of live output per tool call; the model gets its own shortened copy
TEST_EXCERPT_CHARS = 6000
REPOMAP = "/opt/agent-tools/repomap.py"
TESTREPORT = "/opt/agent-tools/testreport.py"
JUNIT = "/tmp/ca-junit.xml"  # noqa: S108 - inside the sandbox (tmpfs)
CUT_LINE_ERROR = (
    "the new text contains the marker read_file puts at the end of a line it cut ([... N more characters on this "
    "line]). Writing it would lose the rest of that line. Edit around the cut line with str_replace, or change it "
    "with bash (sed, python)."
)

ApprovalHook = Callable[[str, dict[str, Any]], Awaitable[bool]]
AskUserHook = Callable[[str], Awaitable[str]]  # question -> the tool result text (ADR 0053)


# ADR 0051: what a test run leaves in the worktree (caches, coverage data, reports) is not a change to the project.
_TEST_ARTIFACT = re.compile(
    r"(^|/)(__pycache__|\.pytest_cache|\.hypothesis|\.mypy_cache|\.ruff_cache|htmlcov|\.nyc_output|\.tox|\.nox"
    r"|\.benchmarks|playwright-report|test-results)/"
    r"|(^|/)(\.coverage(\..+)?|coverage\.(xml|json|lcov|out)|cover\.out|lcov\.info|\.testmondata"
    r"|\.?junit[^/]*\.xml|test-results[^/]*\.xml)$"
    r"|\.py[co]$|\.py,cover$"
)
# Only when the file is new (untracked): names a project can also use for its own files. A `coverage/` folder is
# usually a coverage report (Jest, nyc), but `app/coverage/rules.py` is source; a new report file in it is not.
_NEW_TEST_ARTIFACT = re.compile(
    r"(^|/)coverage/([^/]+/)*[^/]*\.(html|css|js|json|info|xml|png|svg|txt)$|(^|/)report\.xml$"
)


def is_test_artifact(path: str, status: str = "") -> bool:
    """`status`: the file's git status code ("??" for an untracked file)."""
    if _TEST_ARTIFACT.search(path):
        return True
    return status.strip() == "??" and bool(_NEW_TEST_ARTIFACT.search(path))


class ToolError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class FileEvent:
    path: str
    change: str  # added | modified | deleted
    additions: int = 0
    deletions: int = 0
    diff: str | None = None  # first lines of the unified diff, for the edit card (plan 7.5)


@dataclass
class ToolResult:
    call_id: str
    name: str
    args: dict[str, Any] | None
    status: str  # ok | error | denied | cancelled | timeout
    content: str
    exit_code: int | None = None
    summary: str = ""
    duration_ms: int = 0
    finish: FinishArgs | None = None
    files: list[FileEvent] = field(default_factory=list)
    tests: dict[str, Any] | None = None
    parse_error: bool = False
    mutating: bool = False

    def message(self) -> dict[str, Any]:
        return {"role": "tool", "tool_call_id": self.call_id, "content": self.content or "(no output)"}


@dataclass
class ToolContext:
    manager: SandboxManager
    container: Any
    root: str  # absolute worktree path inside the sandbox
    run_id: str
    events: EventSink
    verify: VerifyConfig
    cancel: asyncio.Event
    allow_secrets: bool = False
    approve: ApprovalHook | None = None
    ask_user: AskUserHook | None = None
    priority_files: list[str] = field(default_factory=list)
    on_result: Callable[[int, ToolResult], Awaitable[None]] | None = None  # persists `tool_calls` rows
    # Detects the checks again from the worktree and updates `verify` in place (ADR 0050).
    refresh_verify: Callable[[], Awaitable[bool]] | None = None


def _err(call: ToolCall, code: str, message: str, status: str = "error") -> ToolResult:
    return ToolResult(
        call.id, call.name, call.args, status, f"Error ({code}): {message}", summary=message[:200]
    )


def summarize_args(call: ToolCall) -> str:
    a = call.args or {}
    name = call.name
    text: str
    if name in {"read_file", "write_file", "str_replace"}:
        text = str(a.get("path", ""))
        if name == "read_file" and int(a.get("offset", 1) or 1) > 1:
            text += f" (from line {a.get('offset')})"
    elif name == "search":
        text = f"{a.get('pattern', '')!s} in {a.get('path', '.')!s}"
    elif name == "list_dir":
        text = str(a.get("path", "."))
    elif name == "bash":
        text = str(a.get("command", ""))
    elif name == "run_tests":
        text = str(a.get("target") or "all tests")
    elif name == "todo_write":
        text = f"{len(a.get('items') or [])} items"
    elif name == "finish":
        text = str(a.get("status", ""))
    elif name == "ask_user":
        text = str(a.get("question", ""))
    elif name == "repo_map":
        text = ", ".join(a.get("paths") or []) or "whole repo"
    else:
        text = ""
    return redact_text(text)[:300]


def redact_args(args: dict[str, Any]) -> dict[str, Any]:
    """Args for the `tool_calls` table: secrets redacted, long strings cut to 2,000 characters."""
    out: dict[str, Any] = {}
    for k, v in args.items():
        if isinstance(v, str):
            v = redact_text(v)
            out[k] = v if len(v) <= 2000 else v[:2000] + f"... [{len(v) - 2000} characters cut]"
        else:
            out[k] = v
    return out


# ------------------------------------------------------------------ test output parsing

_PYTEST_COUNTS = re.compile(r"(\d+) (passed|failed|errors?|skipped)")
# A bash command that runs tests (ADR 0031): its counts are recorded like run_tests', so the loop knows when the
# executor's tests passed. Models often run pytest through bash (live QA T08, 2026-12-13: 9 bash runs, 1 run_tests).
_TEST_COMMAND = re.compile(
    r"(?:^|[\s;&|(])(?:pytest|py\.test|python3? -m (?:pytest|unittest)|vitest|jest|mocha|go test|cargo test"
    r"|(?:npm|pnpm|yarn|bun)(?: run)? test|npx (?:vitest|jest|mocha)|rspec|phpunit|tox|nox|dotnet test"
    r"|mvn(?:w)? test|\.?/?gradlew? test)(?=$|[\s;&|)])"
)


def runs_tests(command: str) -> bool:
    return _TEST_COMMAND.search(command) is not None


_UNITTEST_RAN = re.compile(r"^Ran (\d+) tests?", re.M)
_UNITTEST_FAILED = re.compile(r"^FAILED \(([^)]*)\)", re.M)
_UNITTEST_ID = re.compile(r"^(?:FAIL|ERROR): (\S+) \(([\w.]+)\)", re.M)
_PYTEST_ID = re.compile(r"^(?:FAILED|ERROR) (\S+::\S+)", re.M)
_JEST_COUNTS = re.compile(r"Tests:\s+(?:(\d+) failed, )?(?:(\d+) skipped, )?(?:(\d+) passed, )?(\d+) total")


def parse_test_output(output: str, exit_code: int, report: dict[str, Any] | None = None) -> dict[str, Any]:
    """Counts and failing ids from a JUnit report when there is one, else from pytest/unittest/jest text output."""
    if report and report.get("found"):
        return {
            "exit_code": exit_code,
            "passed": int(report.get("passed", 0)),
            "failed": int(report.get("failed", 0)),
            "errors": int(report.get("errors", 0)),
            "skipped": int(report.get("skipped", 0)),
            "failing": sorted(report.get("failing") or []),
            "source": "junit",
        }
    counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    failing: set[str] = set()
    source = "text"
    ran = _UNITTEST_RAN.search(output)
    if ran:
        total = int(ran.group(1))
        bad = _UNITTEST_FAILED.search(output)
        if bad:
            for part in bad.group(1).split(","):
                k, _, v = part.strip().partition("=")
                if k == "failures":
                    counts["failed"] = int(v)
                elif k == "errors":
                    counts["errors"] = int(v)
                elif k == "skipped":
                    counts["skipped"] = int(v)
        else:
            m = re.search(r"OK \(skipped=(\d+)\)", output)
            counts["skipped"] = int(m.group(1)) if m else 0
        counts["passed"] = max(total - counts["failed"] - counts["errors"] - counts["skipped"], 0)
        failing.update(
            f"{cls}.{name}" if not cls.endswith(name) else cls for name, cls in _UNITTEST_ID.findall(output)
        )
        source = "unittest"
    elif (jest := _JEST_COUNTS.search(output)) is not None:
        counts["failed"] = int(jest.group(1) or 0)
        counts["skipped"] = int(jest.group(2) or 0)
        counts["passed"] = int(jest.group(3) or 0)
        source = "jest"
    else:
        for n, kind in _PYTEST_COUNTS.findall(output):
            key = "errors" if kind.startswith("error") else kind
            counts[key] = int(n)
        failing.update(_PYTEST_ID.findall(output))
        if any(counts.values()):
            source = "pytest"
    return {"exit_code": exit_code, **counts, "failing": sorted(failing), "source": source}


# ------------------------------------------------------------------ live output


DIFF_HEAD_LINES = 12


def _diff_head(diff: object) -> str | None:
    """The first changed lines of a unified diff (headers dropped), for the transcript's edit card."""
    if not isinstance(diff, str) or not diff:
        return None
    lines = [ln for ln in diff.splitlines() if not ln.startswith(("---", "+++"))]
    return "\n".join(lines[:DIFF_HEAD_LINES]) or None


class OutputStream:
    """Coalesces command output into `tool.output` events of at most 4 kB, per stream."""

    def __init__(self, events: EventSink, call_id: str) -> None:
        self.events = events
        self.call_id = call_id
        self.sent = 0
        self.capped = False
        self._buffers: dict[str, Coalescer] = {}

    async def add(self, stream: str, text: str) -> None:
        buf = self._buffers.get(stream)
        if buf is None:

            async def _flush(chunk: str, _stream: str = stream) -> None:
                await self._send(_stream, chunk)

            buf = Coalescer(_flush, interval_s=0.25, max_chars=4000)
            self._buffers[stream] = buf
        await buf.add(text)

    async def _send(self, stream: str, text: str) -> None:
        if self.capped:
            return
        if self.sent + len(text) > LIVE_OUTPUT_CAP:
            text = text[: max(LIVE_OUTPUT_CAP - self.sent, 0)]
            self.capped = True
        for piece in split_utf8(text):
            await self.events.emit("tool.output", {"call_id": self.call_id, "chunk": piece, "stream": stream})
        self.sent += len(text)
        if self.capped:
            await self.events.emit(
                "tool.output",
                {
                    "call_id": self.call_id,
                    "chunk": "\n[live output stopped here; the full result is in the run]\n",
                    "stream": "stderr",
                },
            )

    async def close(self) -> None:
        for buf in self._buffers.values():
            await buf.flush()


# ------------------------------------------------------------------ runtime


class ToolRuntime:
    def __init__(self, ctx: ToolContext, allowed: Iterable[str]) -> None:
        self.ctx = ctx
        self.allowed = frozenset(allowed)
        self.read_hashes: dict[str, str] = {}
        self._sem = asyncio.Semaphore(MAX_PARALLEL)
        self._state: dict[str, tuple[str, str]] | None = (
            None  # path -> (status, content hash), see worktree_state
        )
        # ADR 0051: the worktree when the task began (its orchestrator sets it): what earlier tasks and turns left
        # there is not this task's change. None: compare with the last checkpoint.
        self.baseline: dict[str, tuple[str, str]] | None = None

    # -------------------------------------------------------------- scheduling
    async def execute(self, calls: list[ToolCall], step: int) -> list[ToolResult]:
        results: dict[int, ToolResult] = {}
        batch: list[tuple[int, ToolCall]] = []

        async def run_batch() -> None:
            if not batch:
                return
            outs = await asyncio.gather(*(self._run_one(c, step) for _i, c in batch))
            for (i, _c), r in zip(batch, outs, strict=True):
                results[i] = r
            batch.clear()

        for i, call in enumerate(calls):
            if call.name in READ_ONLY and call.parse_error is None:
                batch.append((i, call))
                continue
            await run_batch()
            results[i] = await self._run_one(call, step)
        await run_batch()
        return [results[i] for i in range(len(calls))]

    async def _run_one(self, call: ToolCall, step: int) -> ToolResult:
        started = time.monotonic()
        await self.ctx.events.emit(
            "tool.started",
            {
                "run_id": self.ctx.run_id,
                "call_id": call.id,
                "tool": call.name,
                "args_summary": summarize_args(call),
            },
        )
        result = await self._dispatch(call)
        result.duration_ms = int((time.monotonic() - started) * 1000)
        for f in result.files:
            await self.ctx.events.emit(
                "file.changed",
                {
                    "path": f.path,
                    "change": f.change,
                    "additions": f.additions,
                    "deletions": f.deletions,
                    "run_id": self.ctx.run_id,
                    "call_id": call.id,
                    "diff": f.diff,
                },
            )
        await self.ctx.events.emit(
            "tool.completed",
            {
                "call_id": call.id,
                "run_id": self.ctx.run_id,
                "tool": call.name,
                "status": result.status,
                "exit_code": result.exit_code,
                "summary": result.summary,
                "duration_ms": result.duration_ms,
            },
        )
        if self.ctx.on_result is not None:
            await self.ctx.on_result(step, result)
        return result

    async def _dispatch(self, call: ToolCall) -> ToolResult:
        if self.ctx.cancel.is_set():
            return _err(call, "cancelled", "The run was stopped before this tool ran", status="cancelled")
        if call.parse_error is not None:
            r = _err(
                call,
                "invalid_json",
                f"the arguments are not valid JSON ({call.parse_error}). Send the call again with valid JSON.",
            )
            r.parse_error = True
            return r
        if call.name not in self.allowed:
            return _err(
                call,
                "unknown_tool",
                f"{call.name} is not available. Tools: {', '.join(sorted(self.allowed))}",
            )
        try:
            args = ARGS[call.name].model_validate(call.args)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or 'arguments'}: {e['msg']}" for e in exc.errors()[:5]
            )
            return _err(call, "invalid_arguments", problems)
        handler: Callable[[ToolCall, Any], Awaitable[ToolResult]] = getattr(self, f"_t_{call.name}")
        try:
            if call.name in READ_ONLY:
                async with self._sem:
                    return await handler(call, args)
            return await handler(call, args)
        except ToolError as exc:
            return _err(call, exc.code, exc.message)
        except SandboxError as exc:
            return _err(call, exc.code, exc.message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("tool.failed", tool=call.name, run_id=self.ctx.run_id)
            return _err(call, "internal", f"{call.name} failed: {type(exc).__name__}")

    # -------------------------------------------------------------- helpers
    def _abs(self, rel: str | None) -> str:
        rel = (rel or ".").strip() or "."
        if rel.startswith("/"):
            raise ToolError("bad_path", "Paths are relative to the project root")
        root = self.ctx.root.rstrip("/")
        full = posixpath.normpath(posixpath.join(root, rel))
        if full != root and not full.startswith(root + "/"):
            raise ToolError("path_outside", f"{rel} is outside the project")
        return full

    def _rel(self, rel: str) -> str:
        full = self._abs(rel)
        root = self.ctx.root.rstrip("/")
        return "." if full == root else full[len(root) + 1 :]

    async def _fileops(self, request: dict[str, Any]) -> dict[str, Any]:
        reply = await self.ctx.manager.fileops(
            self.ctx.container, {"root": self.ctx.root, "allow_secrets": self.ctx.allow_secrets, **request}
        )
        if not reply.get("ok"):
            raise ToolError(str(reply.get("error", "failed")), str(reply.get("message", "operation failed")))
        return reply

    async def _sh(self, script: str, timeout_s: float = 60) -> ExecResult:
        return await self.ctx.manager.exec(
            self.ctx.container, ["bash", "-c", script], workdir=self.ctx.root, timeout_s=timeout_s
        )

    async def _stream(
        self, call: ToolCall, command: str, workdir: str, timeout_s: float
    ) -> tuple[ExecResult, bool]:
        """Run a command with live output; the stop button kills it. Returns (result, cancelled)."""
        out = OutputStream(self.ctx.events, call.id)
        key = new_id().lower()
        task = asyncio.create_task(
            self.ctx.manager.exec_stream(
                self.ctx.container,
                command,
                workdir=workdir,
                timeout_s=timeout_s,
                on_output=out.add,
                exec_key=key,
            )
        )
        stop = asyncio.create_task(self.ctx.cancel.wait())
        cancelled = False
        try:
            await asyncio.wait({task, stop}, return_when=asyncio.FIRST_COMPLETED)
            if not task.done():
                cancelled = True
                await self.ctx.manager.kill(key)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(asyncio.shield(task), timeout=15)
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
                return ExecResult(exit_code=-1, stdout="", stderr="stopped", killed=True), True
            res = task.result()
        finally:
            stop.cancel()
            await out.close()
        return res, cancelled or res.killed

    async def worktree_state(self) -> dict[str, tuple[str, str]]:
        """Changed and untracked files vs HEAD: path -> (git status code, content hash or 'deleted')."""
        script = (
            "git -c core.quotepath=off status --porcelain=v1 --untracked-files=all | "
            'while IFS= read -r line; do p="${line:3}"; case "$p" in *\' -> \'*) p="${p##* -> }";; esac; '
            'if [ -f "$p" ]; then h=$(git hash-object -- "$p" 2>/dev/null); else h=deleted; fi; '
            'printf \'%s\\t%s\\t%s\\n\' "${line:0:2}" "$h" "$p"; done'
        )
        res = await self._sh(script)
        state: dict[str, tuple[str, str]] = {}
        for line in res.stdout.splitlines():
            parts = line.split("\t", 2)
            if len(parts) == 3:
                state[parts[2]] = (parts[0], parts[1])
        return state

    async def _numstat(self, paths: list[str]) -> dict[str, tuple[int, int]]:
        if not paths:
            return {}
        quoted = " ".join(shlex.quote(p) for p in paths)
        script = (
            f"for p in {quoted}; do "
            'if git ls-files --error-unmatch -- "$p" >/dev/null 2>&1; then '
            'git diff HEAD --numstat -- "$p" | awk -v p="$p" \'{print $1"\\t"$2"\\t"p}\'; '
            'elif [ -f "$p" ]; then printf \'%s\\t0\\t%s\\n\' "$(wc -l < "$p" | tr -d \' \')" "$p"; fi; done'
        )
        res = await self._sh(script)
        stats: dict[str, tuple[int, int]] = {}
        for line in res.stdout.splitlines():
            a, _, rest = line.partition("\t")
            d, _, p = rest.partition("\t")
            stats[p] = (int(a) if a.isdigit() else 0, int(d) if d.isdigit() else 0)
        return stats

    async def changed_files_since(self, before: dict[str, tuple[str, str]]) -> list[FileEvent]:
        after = await self.worktree_state()
        self._state = after
        changed = [p for p in set(before) | set(after) if before.get(p) != after.get(p)]
        if not changed:
            return []
        stats = await self._numstat([p for p in changed if after.get(p, ("", "deleted"))[1] != "deleted"])
        events = []
        for p in sorted(changed):
            if p not in after or after[p][1] == "deleted":
                kind = "deleted"
            elif p not in before and after[p][0].strip() in {"??", "A"}:
                kind = "added"
            else:
                kind = "modified"
            adds, dels = stats.get(p, (0, 0))
            events.append(FileEvent(p, kind, adds, dels))
        return events

    async def progress_marker(self) -> str:
        """A fingerprint of the worktree (for the no-progress detector)."""
        if self._state is None:
            self._state = await self.worktree_state()
        return json.dumps(sorted(self._state.items()))

    async def has_changes(self) -> bool:
        """The worktree differs from where the task began (`baseline`, else the last checkpoint), files a test run
        leaves behind aside (ADR 0051). A change an earlier run of the same task made counts."""
        if self._state is None:
            self._state = await self.worktree_state()
        now, base = self._state, self.baseline or {}
        for p in now.keys() | base.keys():
            if now.get(p) != base.get(p) and not is_test_artifact(p, (now.get(p) or base[p])[0]):
                return True
        return False

    def _mark_files_changed(self) -> None:
        self._state = None

    def _remember_hash(self, asked: str, rep: dict[str, Any]) -> None:
        """Record a file's hash under the path the model gave and under the real path the sandbox answered with. They
        differ for a symlink (CLAUDE.md -> AGENTS.md), and an edit looks the hash up by the path the model gives."""
        self.read_hashes[str(rep["path"])] = self.read_hashes[asked] = str(rep["sha256"])

    async def preload(self, path: str, limit: int) -> dict[str, Any]:
        """Read the head of a file for the task pack (ADR 0013) and record it as read, like `read_file` does."""
        rel = self._rel(path)
        rep = await self._fileops({"op": "read", "path": rel, "offset": 1, "limit": limit})
        self._remember_hash(rel, rep)
        return rep

    # -------------------------------------------------------------- tools
    async def _t_read_file(self, call: ToolCall, a: ReadFileArgs) -> ToolResult:
        rep = await self._fileops(
            {"op": "read", "path": self._rel(a.path), "offset": a.offset, "limit": a.limit}
        )
        path = str(rep["path"])
        self._remember_hash(self._rel(a.path), rep)
        if rep.get("binary"):
            return ToolResult(
                call.id, call.name, call.args, "ok", str(rep["content"]), summary=f"{path} (binary)"
            )
        total = int(rep.get("total_lines", 0))
        if total == 0:
            return ToolResult(
                call.id, call.name, call.args, "ok", f"{path} is empty.", summary=f"{path} (empty)"
            )
        start, end = int(rep.get("offset", a.offset)), int(rep.get("end", 0))
        content = str(rep["content"])
        if start > total:
            content = f"{path} has {total} lines; offset {start} is past the end."
        else:
            content, end = cut_read_window(content, start, end)
            if end < total:
                content += read_footer(start, end, total)
        return ToolResult(
            call.id,
            call.name,
            call.args,
            "ok",
            content,
            summary=f"{path}: lines {start}-{end}",
        )

    async def _t_write_file(self, call: ToolCall, a: WriteFileArgs) -> ToolResult:
        rel = self._rel(a.path)
        if CUT_LINE_MARKER.search(a.content):
            raise ToolError("cut_line", CUT_LINE_ERROR)
        rep = await self._fileops(
            {"op": "write", "path": rel, "content": a.content, "expected_sha256": self.read_hashes.get(rel)}
        )
        path = str(rep["path"])
        self._remember_hash(rel, rep)
        self._mark_files_changed()
        created = bool(rep.get("created"))
        adds, dels = int(rep.get("additions", 0)), int(rep.get("deletions", 0))
        line = f"{'Created' if created else 'Replaced'} {path} (+{adds} -{dels})"
        content = line if created else line + "\n" + str(rep.get("diff", ""))
        return ToolResult(
            call.id,
            call.name,
            call.args,
            "ok",
            truncate_for_model(content),
            summary=line,
            files=[
                FileEvent(path, "added" if created else "modified", adds, dels, _diff_head(rep.get("diff")))
            ],
            mutating=True,
        )

    async def _t_str_replace(self, call: ToolCall, a: StrReplaceArgs) -> ToolResult:
        rel = self._rel(a.path)
        if len(CUT_LINE_MARKER.findall(a.new_str)) > len(CUT_LINE_MARKER.findall(a.old_str)):
            raise ToolError("cut_line", CUT_LINE_ERROR)
        rep = await self._fileops(
            {
                "op": "str_replace",
                "path": rel,
                "old_str": a.old_str,
                "new_str": a.new_str,
                "replace_all": a.replace_all,
                "expected_sha256": self.read_hashes.get(rel),
            }
        )
        path = str(rep["path"])
        self._remember_hash(rel, rep)
        self._mark_files_changed()
        adds, dels = int(rep.get("additions", 0)), int(rep.get("deletions", 0))
        line = f"Edited {path} (+{adds} -{dels})"
        return ToolResult(
            call.id,
            call.name,
            call.args,
            "ok",
            truncate_for_model(line + "\n" + str(rep.get("diff", ""))),
            summary=line,
            files=[FileEvent(path, "modified", adds, dels, _diff_head(rep.get("diff")))],
            mutating=True,
        )

    async def _t_search(self, call: ToolCall, a: SearchArgs) -> ToolResult:
        cmd = [
            "rg",
            "--line-number",
            "--no-heading",
            "--color",
            "never",
            "--max-columns",
            "300",
            "--max-columns-preview",
        ]
        if not a.case_sensitive:
            cmd.append("--ignore-case")
        if not a.regex:
            cmd.append("--fixed-strings")
        if a.glob:
            cmd += ["--glob", a.glob]
        if not self.ctx.allow_secrets:
            for g in SECRET_GLOBS:
                cmd += ["--glob", g]
        rel = self._rel(a.path)
        if rel != ".":
            # ripgrep searches a file named on its command line whatever the globs say, and follows a symlink given
            # there: check the path, and where it leads, like read_file does (fileops refuses one that leaves).
            if not self.ctx.allow_secrets and is_secret(rel):
                raise ToolError("secret_file", f"{rel} looks like a secret file and is not searched")
            st = await self._fileops({"op": "stat", "path": rel})
            if not self.ctx.allow_secrets and st.get("exists") and is_secret(str(st.get("path", ""))):
                raise ToolError("secret_file", f"{rel} leads to a secret file and is not searched")
        cmd += ["--", a.pattern, rel]
        res = await self.ctx.manager.exec(self.ctx.container, cmd, workdir=self.ctx.root, timeout_s=60)
        if res.exit_code == 1:
            return ToolResult(call.id, call.name, call.args, "ok", "No matches.", summary="0 matches")
        if res.exit_code != 0:
            raise ToolError("search_failed", (res.stderr or res.stdout).strip()[:500] or "ripgrep failed")
        lines = res.stdout.splitlines()
        shown = lines[: a.max_results]
        content = "\n".join(shown)
        if len(lines) > len(shown):
            content += f"\n[{len(lines) - len(shown)} more matches not shown; narrow the search]"
        return ToolResult(
            call.id, call.name, call.args, "ok", truncate_for_model(content), summary=f"{len(lines)} matches"
        )

    async def _t_list_dir(self, call: ToolCall, a: ListDirArgs) -> ToolResult:
        rep = await self._fileops(
            {"op": "list_dir", "path": self._rel(a.path), "depth": a.depth, "max_entries": 500}
        )
        entries = rep.get("entries") or []
        lines = [f"{e['path']}/" if e.get("type") == "dir" else str(e["path"]) for e in entries]
        content = "\n".join(lines) or "(empty)"
        if rep.get("truncated"):
            content += f"\n[{int(rep.get('total', 0)) - len(lines)} more entries; list a subfolder]"
        return ToolResult(call.id, call.name, call.args, "ok", content, summary=f"{len(lines)} entries")

    async def _t_repo_map(self, call: ToolCall, a: RepoMapArgs) -> ToolResult:
        request = {
            "root": self.ctx.root,
            "paths": [self._rel(p) for p in a.paths] if a.paths else None,
            "priority": self.ctx.priority_files,
            "max_tokens": a.max_tokens,
        }
        res = await self.ctx.manager.exec(
            self.ctx.container,
            ["python3", REPOMAP],
            workdir=self.ctx.root,
            stdin=json.dumps(request).encode(),
            timeout_s=120,
        )
        try:
            rep = json.loads(res.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise ToolError("repo_map_failed", (res.stderr or "no output")[-300:]) from exc
        text = str(rep.get("map") or "") or "No source files with symbols found."
        return ToolResult(
            call.id,
            call.name,
            call.args,
            "ok",
            text,
            summary=f"{rep.get('files', 0)} files, {rep.get('symbols', 0)} symbols",
        )

    async def _t_bash(self, call: ToolCall, a: BashArgs) -> ToolResult:
        workdir = self._abs(a.workdir)
        decision = classify(a.command, self.ctx.root)
        if decision.action == "deny":
            return _err(call, "blocked", f"command blocked by policy: {decision.reason}", status="denied")
        if decision.action == "ask":
            approved = False
            if self.ctx.approve is not None:
                approved = await self.ctx.approve(
                    "command", {"command": a.command, "reason": decision.reason}
                )
            if not approved:
                return _err(
                    call,
                    "not_approved",
                    f"this command needs the user's approval ({decision.reason})",
                    status="denied",
                )
        before = self._state if self._state is not None else await self.worktree_state()
        res, cancelled = await self._stream(call, a.command, workdir, a.timeout_s)
        files = await self.changed_files_since(before)
        head = f"exit code: {res.exit_code}"
        if res.timed_out:
            head += f" (timed out after {a.timeout_s} s; the command was killed)"
        if cancelled:
            head += " (stopped by the user)"
        status = (
            "cancelled"
            if cancelled
            else "timeout"
            if res.timed_out
            else "ok"
            if res.exit_code == 0
            else "error"
        )
        tests = None
        if status in {"ok", "error"} and runs_tests(a.command):
            parsed = parse_test_output(res.output, res.exit_code)
            if parsed["passed"] or parsed["failed"] or parsed["errors"]:  # not `pip install pytest`
                tests = {**parsed, "command": a.command}
        return ToolResult(
            call.id,
            call.name,
            call.args,
            status,
            head + "\n" + (shape_command_output(res.output).strip() or "(no output)"),
            exit_code=res.exit_code,
            summary=head,
            files=files,
            tests=tests,
            mutating=True,
        )

    def _test_command(self, target: str | None) -> tuple[str, bool]:
        cfg = self.ctx.verify
        if target:
            if cfg.test_narrow:
                return cfg.test_narrow.replace("{target}", shlex.quote(target)), True
            if not cfg.test:
                raise ToolError("no_test_command", self._no_tests_message())
            return " && ".join(cfg.test), False
        if not cfg.test:
            raise ToolError("no_test_command", self._no_tests_message())
        return " && ".join(cfg.test), False

    @staticmethod
    def _no_tests_message() -> str:
        return (
            "no test command is configured for this project. Add .agent/agent.yaml with `test: [...]`, or ask the "
            "user to set it in the project settings."
        )

    async def _t_run_tests(self, call: ToolCall, a: RunTestsArgs) -> ToolResult:
        if not self.ctx.verify.test and self.ctx.refresh_verify is not None:
            await self.ctx.refresh_verify()  # this run may have written the project's first tests (ADR 0050)
        command, narrowed = self._test_command(a.target)
        await self._sh(f"rm -f {JUNIT}")
        timeout = float(self.ctx.verify.timeouts.get("test", 900))
        res, cancelled = await self._stream(call, command, self.ctx.root, timeout)
        report: dict[str, Any] | None = None
        if "--junitxml" in command:
            rep = await self.ctx.manager.exec(
                self.ctx.container, ["python3", TESTREPORT, JUNIT], timeout_s=60
            )
            with contextlib.suppress(json.JSONDecodeError):
                report = json.loads(rep.stdout or "{}")
        tests = parse_test_output(res.output, res.exit_code, report)
        tests["command"] = command
        verdict = "passed" if res.exit_code == 0 else "failed"
        if cancelled:
            verdict = "stopped"
        elif res.timed_out:
            verdict = "timed out"
        lines = [
            f"tests {verdict} (exit code {res.exit_code}): {tests['passed']} passed, {tests['failed']} failed, "
            f"{tests['errors']} errors, {tests['skipped']} skipped",
        ]
        if a.target and not narrowed:
            lines.append("No narrowed test command is configured, so the whole suite ran.")
        if tests["failing"]:
            lines.append("failing: " + ", ".join(tests["failing"][:50]))
        excerpt = clean_command_output(res.output).strip()[-TEST_EXCERPT_CHARS:]
        content = "\n".join(lines) + "\n\n" + (excerpt or "(no output)")
        status = (
            "cancelled"
            if cancelled
            else "timeout"
            if res.timed_out
            else "ok"
            if res.exit_code == 0
            else "error"
        )
        return ToolResult(
            call.id,
            call.name,
            call.args,
            status,
            truncate_for_model(content),
            exit_code=res.exit_code,
            summary=lines[0],
            tests=tests,
        )

    async def _t_git_diff(self, call: ToolCall, a: GitDiffArgs) -> ToolResult:
        specs = " ".join(shlex.quote(s) for s in SECRET_PATHSPECS) if not self.ctx.allow_secrets else ""
        if a.staged:
            script = f"git diff --cached --no-color -- . {specs}"
        else:
            script = (
                f"git diff HEAD --no-color -- . {specs}; "
                f"git ls-files --others --exclude-standard -z -- . {specs} | head -z -n 20 | "
                "xargs -0 -r -I{} git diff --no-color --no-index -- /dev/null {}; true"
            )
        res = await self._sh(script)
        text = res.stdout.strip()
        if not text:
            return ToolResult(
                call.id,
                call.name,
                call.args,
                "ok",
                "No changes since the last checkpoint.",
                summary="no changes",
            )
        files = len(re.findall(r"^diff --git ", text, re.M))
        return ToolResult(
            call.id, call.name, call.args, "ok", truncate_for_model(text), summary=f"{files} files"
        )

    async def _t_todo_write(self, call: ToolCall, a: TodoWriteArgs) -> ToolResult:
        items = [i.model_dump() for i in a.items]
        await self.ctx.events.emit("todo.updated", {"run_id": self.ctx.run_id, "items": items})
        done = sum(1 for i in a.items if i.status == "done")
        return ToolResult(
            call.id,
            call.name,
            call.args,
            "ok",
            f"Todo list updated ({done}/{len(items)} done).",
            summary=f"{done}/{len(items)} done",
        )

    async def _t_ask_user(self, call: ToolCall, a: AskUserArgs) -> ToolResult:
        if self.ctx.ask_user is None:
            raise ToolError(
                "unavailable", "ask_user is not available in this run; decide yourself or finish blocked"
            )
        # ADR 0053: the hook waits for the user and returns the tool result: the answer, or "decide yourself".
        text = await self.ctx.ask_user(a.question.strip())
        return ToolResult(call.id, call.name, call.args, "ok", text, summary=text[:200])

    async def _t_finish(self, call: ToolCall, a: FinishToolArgs) -> ToolResult:
        finish = FinishArgs(status=a.status, summary=a.summary, reason=a.reason, dispute=a.dispute)
        text = (
            "Run finished. The system will now verify the work."
            if a.status == "done"
            else "Run finished as blocked."
        )
        return ToolResult(
            call.id, call.name, call.args, "ok", text, summary=f"{a.status}: {a.summary}"[:200], finish=finish
        )
