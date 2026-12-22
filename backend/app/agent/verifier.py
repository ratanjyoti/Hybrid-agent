"""Verifier ladder (plan 5.10): setup (once per sandbox start or lock-file change), build, lint, typecheck, test,
acceptance. Stops at the first failed stage. Every stage is stored in `verifications` and streamed as
`verification.started` / `verification.completed`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import shlex
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.loop import RunCancelled
from app.agent.signature import error_signature
from app.agent.tools.runtime import JUNIT, TESTREPORT, parse_test_output
from app.core.ids import new_id
from app.core.logging import get_logger
from app.db.models import Verification
from app.events.writer import EventSink
from app.sandbox.detect import VerifyConfig
from app.sandbox.manager import ExecResult, SandboxManager
from app.sandbox.output import clean_command_output

log = get_logger(__name__)

EXCERPT_CHARS = 6000
FEEDBACK_CHARS = 4000
LADDER = ("setup", "build", "lint", "typecheck", "test", "acceptance")
NO_CHECKS = (
    "No automatic checks were found. They are detected from a requirements file, pyproject.toml or package.json in "
    "the project root (with its tests), or set in .agent/agent.yaml, and are looked for again before each check."
)
LOCK_FILES = "pyproject.toml requirements*.txt package.json package-lock.json pnpm-lock.yaml yarn.lock uv.lock poetry.lock"


@dataclass
class StageResult:
    stage: str
    status: str  # passed, failed, skipped, error
    command: str = ""
    excerpt: str = ""
    failing_tests: list[str] = field(default_factory=list)
    signature: str | None = None
    duration_ms: int = 0
    tests: dict[str, Any] | None = None


@dataclass
class VerificationReport:
    stages: list[StageResult] = field(default_factory=list)
    no_checks: bool = False

    @property
    def failed(self) -> StageResult | None:
        return next((s for s in self.stages if s.status in {"failed", "error"}), None)

    @property
    def passed(self) -> bool:
        return self.failed is None

    @property
    def signature(self) -> str:
        f = self.failed
        return f.signature or "" if f else ""

    @property
    def tests(self) -> dict[str, Any] | None:
        return next((s.tests for s in reversed(self.stages) if s.tests is not None), None)

    def feedback(self) -> str:
        """The message for E1 (reflect): the failed stage, trimmed."""
        f = self.failed
        if f is None:
            return ""
        lines = [f"The automatic checks failed at the {f.stage} stage.", f"Command: {f.command}"]
        if f.failing_tests:
            lines.append("Failing tests: " + ", ".join(f.failing_tests[:30]))
        excerpt = f.excerpt[-FEEDBACK_CHARS:]
        lines.append(f"Output (last part):\n```\n{excerpt}\n```")
        lines.append("Fix the cause, run the relevant checks yourself, then call finish().")
        return "\n".join(lines)


# First words of a whole command (rather than a bare test id) in a `test` acceptance item.
COMMAND_STARTS = frozenset(
    [
        "python",
        "python3",
        "pytest",
        "npm",
        "npx",
        "pnpm",
        "yarn",
        "node",
        "go",
        "cargo",
        "uv",
        "poetry",
        "make",
        "bash",
        "sh",
    ]
)


def narrow_test_command(value: str, test_narrow: str) -> str:
    """The command for one `test` acceptance item.

    Planners sometimes write the whole command ("python -m unittest -q tests.test_a") where a test id belongs. Wrapping
    that in `test_narrow` again gives a command that cannot pass whatever the code does, so the template's own prefix is
    stripped, and any other whole command is run as it is.
    """
    prefix = test_narrow.split("{target}", 1)[0].strip()
    if prefix and value.startswith(prefix + " "):
        value = value[len(prefix) :].strip().strip("'\"")
    elif " " in value and value.split(None, 1)[0] in COMMAND_STARTS:
        return value
    return test_narrow.replace("{target}", shlex.quote(value))


def acceptance_commands(acceptance: list[Any], cfg: VerifyConfig) -> list[str]:
    """Commands for the task's acceptance criteria. A `test` item needs `test_narrow`; else it is left to `test`."""
    out: list[str] = []
    for item in acceptance or []:
        if isinstance(item, str):
            kind, value = "command", item
        elif isinstance(item, dict):
            kind, value = str(item.get("kind") or "command"), str(item.get("value") or "")
        else:
            continue
        value = value.strip()
        if not value:
            continue
        if kind == "test":
            if cfg.test_narrow:
                out.append(narrow_test_command(value, cfg.test_narrow))
        else:
            out.append(value)
    return out


class Verifier:
    def __init__(
        self,
        manager: SandboxManager,
        container: Any,
        root: str,
        cfg: VerifyConfig,
        *,
        events: EventSink,
        cancel: asyncio.Event,
        sessionmaker: async_sessionmaker[AsyncSession] | None,
        refresh: Callable[[], Awaitable[bool]] | None = None,
    ) -> None:
        self.manager, self.container, self.root, self.cfg = manager, container, root, cfg
        self.events, self.cancel, self.sessionmaker = events, cancel, sessionmaker
        # Detects the checks again from the worktree and updates `cfg` in place (ADR 0050): the run may have added
        # the project's first tests, a requirements file or a package.json.
        self.refresh = refresh

    def _commands(self, stage: str, acceptance: list[Any]) -> list[str]:
        if stage == "acceptance":
            return [*self.cfg.acceptance, *acceptance_commands(acceptance, self.cfg)]
        return list(getattr(self.cfg, stage))

    async def _setup_needed(self) -> tuple[bool, str]:
        if not self.cfg.setup:
            return False, ""
        script = (
            f"cd {shlex.quote(self.root)} && "
            f"{{ printf '%s\\n' {shlex.quote(json.dumps(self.cfg.setup))}; cat {LOCK_FILES} 2>/dev/null; }} | sha1sum"
        )
        res = await self.manager.sh(self.container, script, check=False, timeout_s=30)
        marker = f"/tmp/ca-setup-{(res.stdout.split() or ['x'])[0][:16]}"  # noqa: S108 - sandbox tmpfs
        exists = await self.manager.sh(self.container, f"test -f {marker}", check=False, timeout_s=10)
        return exists.exit_code != 0, marker

    async def _exec(self, command: str, limit_s: float) -> ExecResult:
        key = new_id()
        job = asyncio.create_task(
            self.manager.exec_stream(
                self.container, command, workdir=self.root, timeout_s=limit_s, exec_key=key
            )
        )
        stop = asyncio.create_task(self.cancel.wait())
        try:
            await asyncio.wait({job, stop}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stop.cancel()
        if not job.done():
            await self.manager.kill(key)
            with contextlib.suppress(Exception):
                await job
            raise RunCancelled
        return job.result()

    async def run_tests(
        self, command: str, limit_s: float, *, fresh_report: bool = False
    ) -> tuple[ExecResult, dict[str, Any]]:
        """Run one test command; counts and failing ids come from its JUnit report when it writes one."""
        if fresh_report or "--junitxml" in command:
            await self.manager.sh(self.container, f"rm -f {JUNIT}", check=False, timeout_s=10)
        res = await self._exec(command, limit_s)
        report = None
        if "--junitxml" in command:
            rep = await self.manager.exec(self.container, ["python3", TESTREPORT, JUNIT], timeout_s=60)
            with contextlib.suppress(json.JSONDecodeError):
                report = json.loads(rep.stdout or "{}")
        return res, parse_test_output(res.output, res.exit_code, report)

    async def _stage(self, stage: str, commands: list[str]) -> StageResult:
        timeout = float(self.cfg.timeouts.get(stage if stage != "acceptance" else "test", 900))
        started = time.monotonic()
        outputs: list[str] = []
        failing: list[str] = []
        tests: dict[str, Any] | None = None
        status = "passed"
        command = ""
        for command in commands:
            if stage in {"test", "acceptance"}:
                res, parsed = await self.run_tests(command, timeout, fresh_report=stage == "test")
                if stage == "test":
                    tests = {**parsed, "command": command}
                failing = list(parsed.get("failing") or [])
            else:
                res = await self._exec(command, timeout)
            outputs.append(f"$ {command}\n{res.output.strip()}")
            if res.timed_out:
                status = "error"
                outputs.append(f"[timed out after {int(timeout)} s]")
                break
            if res.exit_code != 0:
                status = "failed"
                break
        output = "\n\n".join(outputs)
        excerpt = clean_command_output(output)[-EXCERPT_CHARS:]
        sig = error_signature(stage, failing, output) if status != "passed" else None
        return StageResult(
            stage,
            status,
            command,
            excerpt,
            failing if status != "passed" else [],
            sig,
            int((time.monotonic() - started) * 1000),
            tests,
        )

    async def record(self, task_id: str | None, run_id: str | None, r: StageResult) -> None:
        if self.sessionmaker is not None and task_id:
            async with self.sessionmaker() as db:
                db.add(
                    Verification(
                        task_id=task_id,
                        run_id=run_id,
                        stage=r.stage,
                        status=r.status,
                        command=r.command,
                        output_excerpt=r.excerpt,
                        failing_tests=r.failing_tests,
                        signature=r.signature,
                        duration_ms=r.duration_ms,
                    )
                )
                await db.commit()
        await self.events.emit(
            "verification.completed",
            {
                "task_id": task_id,
                "run_id": run_id,
                "stage": r.stage,
                "status": r.status,
                "command": r.command,
                "failing_tests": r.failing_tests,
                "excerpt": r.excerpt[-1500:] if r.status != "passed" else "",
                "signature": r.signature,
                "duration_ms": r.duration_ms,
            },
        )

    async def run(self, task_id: str | None, run_id: str | None, acceptance: list[Any]) -> VerificationReport:
        report = VerificationReport()
        if self.refresh is not None:
            await self.refresh()
        for stage in LADDER:
            marker = ""
            if stage == "setup":
                needed, marker = await self._setup_needed()
                if not needed:
                    continue
            commands = self._commands(stage, acceptance)
            if not commands:
                continue
            await self.events.emit(
                "verification.started",
                {
                    "task_id": task_id,
                    "run_id": run_id,
                    "stage": stage,
                    "status": "running",
                    "command": commands[0],
                },
            )
            result = await self._stage(stage, commands)
            if stage == "setup" and result.status == "passed" and marker:
                await self.manager.sh(self.container, f"touch {marker}", check=False, timeout_s=10)
            report.stages.append(result)
            await self.record(task_id, run_id, result)
            if result.status != "passed":
                break
        if not report.stages:
            report.no_checks = True
            skipped = StageResult(
                "none",
                "skipped",
                excerpt=NO_CHECKS,
            )
            report.stages.append(skipped)
            await self.record(task_id, run_id, skipped)
        return report

    async def started(self, task_id: str | None, run_id: str | None, stage: str) -> None:
        await self.events.emit(
            "verification.started",
            {"task_id": task_id, "run_id": run_id, "stage": stage, "status": "running"},
        )
