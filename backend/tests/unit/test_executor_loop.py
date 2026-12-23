"""Executor loop paths (plan 5.5) with the FakeModel, a stub tool runtime and an in-memory store."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.agent.context import build_messages, render_project_context, slim_project_context
from app.agent.loop import (
    DECLINED,
    DONE_NOTE,
    EMPTY_NOTE,
    EMPTY_RETRY_MAX_TOKENS,
    EMPTY_TURN,
    WRITE_NOTE,
    LoopDeps,
    OutcomeKind,
    RunState,
    executor_loop,
)
from app.agent.schemas import FinishArgs
from app.agent.tools.runtime import ToolResult
from app.agent.tools.specs import tools_for
from app.core.settings import Settings
from app.events.writer import MemoryEventSink
from app.llm.budget import BudgetReached, BudgetStatus
from app.llm.client import LlmResult, ModelClient, ToolCall
from app.llm.fake import FakeModel
from app.registry.registry import Registry
from app.registry.schema import Budget, RegistryFile, load_registry_file, load_routing_file
from app.sandbox.detect import VerifyConfig

BACKEND = Path(__file__).resolve().parents[2]
FILE = load_registry_file(BACKEND / "config" / "models.yaml")
DEFAULTS = load_routing_file(BACKEND / "config" / "routing.yaml").defaults


class StubRuntime:
    """Answers every tool call with a canned result; str_replace changes the 'worktree'."""

    def __init__(self) -> None:
        self.marker = 0
        self.steps: list[list[str]] = []

    async def execute(self, calls: list[ToolCall], step: int) -> list[ToolResult]:
        self.steps.append([c.name for c in calls])
        out = []
        for c in calls:
            r = ToolResult(c.id, c.name, c.args, "ok", f"{c.name} ok")
            if c.parse_error is not None:
                r.status, r.parse_error, r.content = "error", True, "Error (invalid_json)"
            elif c.name == "finish":
                r.finish = FinishArgs.model_validate(c.args or {})
            elif c.name == "str_replace":
                r.mutating = True
                self.marker += 1
            elif c.name == "run_tests":  # target "fail": a failing run; anything else passes (ADR 0031)
                failed = int((c.args or {}).get("target") == "fail")
                r.tests = {"exit_code": failed, "passed": 3, "failed": failed, "errors": 0, "failing": []}
            elif c.name == "bash":
                r.mutating = True  # a command could change files; this one does not
            out.append(r)
        return out

    async def progress_marker(self) -> str:
        return str(self.marker)

    async def has_changes(self) -> bool:  # ADR 0051: 0 is the last checkpoint
        return self.marker > 0


class MemoryStore:
    def __init__(self, reached: BudgetReached | None = None) -> None:
        self.calls: list[LlmResult] = []
        self.messages: list[str] = []
        self.unhealthy: list[str] = []
        self.reached = reached

    async def record_call(self, state: RunState, result: LlmResult) -> tuple[Decimal, Decimal]:
        self.calls.append(result)
        return (
            sum((c.costs.cost_usd for c in self.calls), Decimal(0)),
            sum((c.costs.ref_cost_usd for c in self.calls), Decimal(0)),
        )

    async def add_assistant_message(self, state: RunState, message_id: str, text: str) -> None:
        self.messages.append(text)

    async def check_budgets(self, state: RunState) -> BudgetReached | None:
        return self.reached

    async def mark_unhealthy(self, endpoint_id: str, reason: str) -> None:
        self.unhealthy.append(endpoint_id)


def write_script(tmp_path: Path, name: str, steps: str) -> FakeModel:
    (tmp_path / f"{name}.yaml").write_text(
        f"name: {name}\nroles:\n  open_executor:\n{steps}", encoding="utf-8"
    )
    return FakeModel(tmp_path)


def make(
    fake: FakeModel,
    tag: str,
    *,
    budget: Budget | None = None,
    store: MemoryStore | None = None,
    window: int = 100_000,
    env_mode: str = "fake",
    registry_file: RegistryFile = FILE,
) -> tuple[RunState, LoopDeps, MemoryEventSink, StubRuntime, MemoryStore]:
    reg = Registry(file=registry_file, settings=Settings(LLM_MODE=env_mode), env={})  # type: ignore[arg-type]
    client = ModelClient(reg, fake=fake)
    state = RunState(
        run_id="run1",
        session_id="s1",
        project_id="p1",
        task_id="t1",
        role="open_executor",
        model_key="fake-open",
        tier="open",
        effective_window=window,
        budget=budget or Budget(max_steps=40, max_attempts=2, max_usd=Decimal("0.15")),
        messages=build_messages("open_executor", "# Project context\n", f"## TASK\n[fake:{tag}] do it"),
        tools=tools_for("open_executor"),
    )
    sink, runtime, st = MemoryEventSink(), StubRuntime(), store or MemoryStore()
    deps = LoopDeps(client, runtime, sink, st, asyncio.Event(), DEFAULTS)  # type: ignore[arg-type]
    return state, deps, sink, runtime, st


async def test_finish_done(tmp_path: Path) -> None:
    fake = write_script(
        tmp_path,
        "done",
        "    - say: Working.\n      tools: [{name: read_file, args: {path: a.py}}, {name: search, args: {pattern: x}}]\n"
        "    - tools: [{name: str_replace, args: {path: a.py, old_str: a, new_str: b}}]\n"
        "    - tools: [{name: finish, args: {status: done, summary: All good.}}]\n",
    )
    state, deps, sink, runtime, store = make(fake, "done")
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED and out.summary == "All good."
    assert runtime.steps == [["read_file", "search"], ["str_replace"], ["finish"]]
    assert state.steps == 3 and len(store.calls) == 3 and store.messages == ["Working."]
    assert sink.types().count("cost.updated") == 3 and "message.delta" in sink.types()
    assert state.cost_usd > 0 and state.messages[-1]["role"] == "tool"  # finish gets its tool result too


async def test_blocked_plan_conflict(tmp_path: Path) -> None:
    fake = write_script(
        tmp_path,
        "blocked",
        "    - tools: [{name: finish, args: {status: blocked, reason: plan_conflict, summary: Needs a new API.}}]\n",
    )
    state, deps, *_ = make(fake, "blocked")
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.BLOCKED and out.reason == "plan_conflict"


async def test_nudge_then_final_answer(tmp_path: Path) -> None:
    fake = write_script(tmp_path, "talk", "    - say: I think it is fine.\n    - say: Really done.\n")
    state, deps, *_ = make(fake, "talk")
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED and out.summary == "Really done."
    assert {"role": "user", "content": "Continue with tools, or call finish()."} in state.messages


async def test_parse_errors_switch_endpoint(tmp_path: Path) -> None:
    fake = write_script(
        tmp_path,
        "broken",
        "    - raw_tool_call: {name: read_file, arguments: '{bad'}\n"
        "    - raw_tool_call: {name: read_file, arguments: '{worse'}\n",
    )
    state, deps, _sink, _rt, store = make(fake, "broken")
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.TOOL_ERRORS and state.steps == 2
    assert store.unhealthy == ["fake-open"]


async def test_run_cost_and_step_budgets(tmp_path: Path) -> None:
    steps = "".join(f"    - tools: [{{name: read_file, args: {{path: f{i}.py}}}}]\n" for i in range(10))
    fake = write_script(tmp_path, "explore", steps)
    state, deps, *_ = make(fake, "explore", budget=Budget(max_steps=3, max_attempts=1, max_usd=Decimal("5")))
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.BUDGET and "step budget of 3" in (out.reason or "") and state.steps == 3
    state, deps, *_ = make(
        fake, "explore", budget=Budget(max_steps=30, max_attempts=1, max_usd=Decimal("0.000001"))
    )
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.BUDGET and "cost budget" in (out.reason or "") and state.steps == 1


async def test_session_budget_stops_before_the_call(tmp_path: Path) -> None:
    fake = write_script(tmp_path, "any", "    - say: hi\n")
    reached = BudgetReached(BudgetStatus("session", Decimal("10"), Decimal("10.5")))
    state, deps, sink, _rt, store = make(fake, "any", store=MemoryStore(reached))
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.BUDGET_STOP and out.error_code == "budget_reached"
    assert store.calls == []
    err = next(e for e in sink.events if e.type == "error")
    assert err.payload["code"] == "budget_reached" and "SESSION_BUDGET_USD" in err.payload["message"]


async def test_cancel_before_and_during_the_call(tmp_path: Path) -> None:
    fake = write_script(tmp_path, "any", "    - say: hi\n")
    state, deps, *_ = make(fake, "any")
    deps.cancel.set()
    assert (await executor_loop(state, deps)).kind == OutcomeKind.CANCELLED

    state, deps, *_ = make(fake, "any")

    async def slow_complete(*args: Any, **kwargs: Any) -> LlmResult:
        await asyncio.sleep(30)
        raise AssertionError("not cancelled")

    deps.client.complete = slow_complete  # type: ignore[method-assign]
    task = asyncio.create_task(executor_loop(state, deps))
    await asyncio.sleep(0.05)
    deps.cancel.set()
    out = await asyncio.wait_for(task, 2)
    assert out.kind == OutcomeKind.CANCELLED


async def test_no_model_available_is_an_error(tmp_path: Path) -> None:
    fake = write_script(tmp_path, "any", "    - say: hi\n")
    state, deps, sink, *_ = make(fake, "any", env_mode="live")
    state.model_key = "minimax-m3.1-flash"
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.ERROR and out.error_code == "no_model_available"
    assert sink.events[-1].type == "error"


async def test_context_too_large_compacts_once_then_stops(tmp_path: Path) -> None:
    fake = write_script(tmp_path, "any", "    - say: hi\n")
    state, deps, *_ = make(fake, "any", window=10)  # everything is too large for a 10-token window
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.CONTEXT and state.compacted


@pytest.mark.parametrize("repeat", [3])
async def test_loop_outcome(tmp_path: Path, repeat: int) -> None:
    steps = "    - tools: [{name: search, args: {pattern: same}}]\n" * 5
    fake = write_script(tmp_path, "loop", steps)
    state, deps, *_ = make(fake, "loop")
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.LOOP and state.steps == repeat


# ---------------------------------------------------------------------- ADR 0031: the done check
EDIT = "    - tools: [{name: str_replace, args: {path: a.py, old_str: a, new_str: b}}]\n"
PASS = "    - tools: [{name: run_tests, args: {target: tests/test_a.py}}]\n"
FAIL = "    - tools: [{name: run_tests, args: {target: fail}}]\n"


def reads(n: int, start: int = 0) -> str:
    """Steps that read a new file each: new information, so the loop detector stays quiet."""
    return "".join(
        f"    - tools: [{{name: read_file, args: {{path: f{i}.py}}}}]\n" for i in range(start, start + n)
    )


async def test_done_check_notes_then_finishes(tmp_path: Path) -> None:
    """Live QA T08: the tests passed, then the model kept checking by hand. After 3 steps a note asks for finish;
    after 3 more the run ends as finished, and the system's checks run."""
    fake = write_script(tmp_path, "green", EDIT + PASS + reads(10))
    state, deps, *_ = make(fake, "green")
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED and state.steps == 8  # green at step 2, 6 steps without a change
    assert "the tests passed and no file changed since for 6 steps" in (out.reason or "")
    notes = [m for m in state.messages if m["role"] == "user" and "call finish now" in str(m["content"])]
    assert notes == [{"role": "user", "content": DONE_NOTE.format(step=2)}]
    assert state.messages.index(notes[0]) > 0 and out.summary  # the note came once, after step 5


async def test_running_the_passing_tests_again_does_not_restart_the_count(tmp_path: Path) -> None:
    again = "".join(f"    - tools: [{{name: run_tests, args: {{target: {t}}}}}]\n" for t in ("tests/", "."))
    script = (
        EDIT
        + PASS
        + reads(1)
        + again.splitlines(True)[0]
        + reads(1, 1)
        + again.splitlines(True)[1]
        + reads(5, 2)
    )
    fake = write_script(tmp_path, "rerun", script)
    state, deps, *_ = make(fake, "rerun")
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED and state.steps == 8 and state.green_step == 2
    assert [m for m in state.messages if "call finish now" in str(m["content"])] == [
        {"role": "user", "content": DONE_NOTE.format(step=2)}
    ]


async def test_a_change_after_the_passing_tests_or_a_failing_run_is_not_done(tmp_path: Path) -> None:
    finish = "    - tools: [{name: finish, args: {status: done, summary: Finished myself.}}]\n"
    fake = write_script(tmp_path, "changed", EDIT + PASS + reads(2) + EDIT + reads(6, 2) + finish)
    state, deps, *_ = make(fake, "changed")
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED and out.summary == "Finished myself." and state.steps == 12
    assert not any("call finish now" in str(m["content"]) for m in state.messages if m["role"] == "user")
    fake = write_script(tmp_path, "red", EDIT + FAIL + reads(6) + finish)
    state, deps, *_ = make(fake, "red")
    out = await executor_loop(state, deps)
    assert out.summary == "Finished myself." and state.green_marker is None


async def test_a_budget_or_loop_stop_after_passing_tests_checks_the_work(tmp_path: Path) -> None:
    """Live QA T08: E5 at step 37 right after green tests started a 27-step restart. Now the work is checked."""
    budget = Budget(max_steps=3, max_attempts=1, max_usd=Decimal("5"))
    fake = write_script(tmp_path, "spent", EDIT + PASS + reads(5))
    state, deps, *_ = make(fake, "spent", budget=budget)
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED and "step budget of 3 reached, but the tests passed" in (
        out.reason or ""
    )
    fake = write_script(tmp_path, "spent_red", EDIT + FAIL + reads(5))
    state, deps, *_ = make(fake, "spent_red", budget=budget)
    assert (await executor_loop(state, deps)).kind == OutcomeKind.BUDGET  # failing tests: E5 as before
    same = "    - tools: [{name: search, args: {pattern: same}}]\n" * 3
    fake = write_script(tmp_path, "loop_green", EDIT + PASS + same + reads(3))
    state, deps, *_ = make(fake, "loop_green")
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED and "called 3 times" in (out.reason or "")


async def test_feedback_after_finish_starts_without_the_old_passing_tests(tmp_path: Path) -> None:
    """A new loop on the same run follows a failed check or review: the executor's own green no longer counts."""
    fake = write_script(tmp_path, "again", reads(3))
    budget = Budget(max_steps=2, max_attempts=1, max_usd=Decimal("5"))
    state, deps, *_ = make(fake, "again", budget=budget)
    state.steps, state.green_marker, state.green_step = 2, "0", 1
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.BUDGET and state.green_marker is None


async def test_done_check_off(tmp_path: Path) -> None:
    fake = write_script(tmp_path, "off", EDIT + PASS + reads(8))
    state, deps, *_ = make(fake, "off")
    deps.defaults = deps.defaults.model_copy(update={"done_check_steps": 0})
    await executor_loop(state, deps)
    assert state.steps >= 10 and not any("call finish now" in str(m["content"]) for m in state.messages)


async def test_passing_tests_before_any_change_do_not_end_the_run(tmp_path: Path) -> None:
    """Live 2026-12-22 (ADR 0051): on a follow-up bug report the executor ran the old tests first. They passed, as
    they did not cover the bugs. It then read and planned, and six steps later the done check ended the run with no
    file changed: the old tests passed again and the task passed with every bug still there. Now only passing tests
    after a change count, and the note to start writing comes at step 8 as for any run that only reads."""
    fake = write_script(tmp_path, "early", PASS + reads(10) + EDIT + PASS + reads(10, 10))
    state, deps, *_ = make(fake, "early")
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED and state.steps == 19 and state.green_step == 13
    assert "the tests passed and no file changed since for 6 steps" in (out.reason or "")
    assert write_notes(state) == [{"role": "user", "content": WRITE_NOTE.format(steps=8)}]
    assert [m for m in state.messages if "call finish now" in str(m["content"])] == [
        {"role": "user", "content": DONE_NOTE.format(step=13)}
    ]

    # The budget and the loop detector stop such a run as before (E5, E4): nothing was changed to check.
    budget = Budget(max_steps=3, max_attempts=1, max_usd=Decimal("5"))
    fake = write_script(tmp_path, "early_spent", PASS + reads(5))
    state, deps, *_ = make(fake, "early_spent", budget=budget)
    assert (await executor_loop(state, deps)).kind == OutcomeKind.BUDGET and state.green_marker is None
    same = "    - tools: [{name: search, args: {pattern: same}}]\n" * 3
    fake = write_script(tmp_path, "early_loop", PASS + same + reads(3))
    state, deps, *_ = make(fake, "early_loop")
    assert (await executor_loop(state, deps)).kind == OutcomeKind.LOOP


async def test_a_change_an_earlier_run_or_loop_left_counts(tmp_path: Path) -> None:
    """ADR 0051 review: an escalated run, a restart or a rescue starts on the change an earlier run of the task made.
    Its passing tests count, so the done check and the E4/E5 rules still check the work instead of restarting it."""
    fake = write_script(tmp_path, "inherited", PASS + reads(10))
    state, deps, _, runtime, _ = make(fake, "inherited")
    runtime.marker = 1  # the worktree already holds the earlier run's diff
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED and state.steps == 7 and state.green_step == 1
    assert "the tests passed and no file changed since for 6 steps" in (out.reason or "")

    # A feedback loop of the same run, after the change made in its first loop: the passing tests count again.
    fake = write_script(tmp_path, "again2", EDIT + PASS + FINISH + PASS + reads(10))
    state, deps, *_ = make(fake, "again2")
    assert (await executor_loop(state, deps)).summary == "Done."
    state.messages.append({"role": "user", "content": "The logic check failed: ..."})
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED and "for 6 steps" in (out.reason or "") and state.green_step == 4


def test_files_a_test_run_leaves_are_not_a_change() -> None:
    from app.agent.tools.runtime import is_test_artifact

    for p in [
        ".coverage",
        ".coverage.host.123",
        "coverage.xml",
        "junit.xml",
        "tests/__pycache__/test_a.cpython-315.pyc",
        ".pytest_cache/v/cache/lastfailed",
        ".hypothesis/examples/x",
        "htmlcov/index.html",
        "web/coverage/lcov.info",
        "pkg/mod.pyc",
        "coverage.json",
        "coverage.lcov",
        "lcov.info",
        "cover.out",
        ".tox/py315/log/x.log",
        ".testmondata",
        "test-results/.last-run.json",
        "cronsched/cron.py,cover",
    ]:
        assert is_test_artifact(p, "??"), p
        assert is_test_artifact(p, " M"), p
    for p in [
        "cronsched/cron.py",
        "tests/test_cron.py",
        "coverage_report.py",
        "docs/coverage.md",
        "pyproject.toml",
        "tests/test_coverage.py",
    ]:
        assert not is_test_artifact(p, "??"), p
    # A `coverage/` folder is usually a report, but can be source: only new report-like files in it are artifacts.
    assert is_test_artifact("coverage/index.html", "??") and is_test_artifact(
        "coverage/lcov-report/a.css", "??"
    )
    assert not is_test_artifact("app/coverage/rules.py", "??")
    assert not is_test_artifact("app/coverage/rules.js", " M") and not is_test_artifact("report.xml", " M")
    assert is_test_artifact("report.xml", "??")


def _runtime(now: dict[str, tuple[str, str]], baseline: dict[str, tuple[str, str]] | None) -> Any:
    from app.agent.tools.runtime import ToolRuntime

    rt = ToolRuntime.__new__(ToolRuntime)
    rt._state, rt.baseline = dict(now), baseline
    return rt


async def test_the_done_check_counts_only_this_tasks_changes() -> None:
    """Review finding: compared with HEAD, a failed or stopped earlier task's leftovers counted as this task's
    change, so a follow-up that only read and ran the tests ended as done again (ADR 0051)."""
    left = {"cron.py": (" M", "h1"), "notes.txt": ("??", "h2")}
    assert await _runtime(left, None).has_changes()  # no baseline: against the last checkpoint
    assert not await _runtime(left, dict(left)).has_changes()  # leftovers of an earlier task
    assert await _runtime({**left, "cron.py": (" M", "h3")}, dict(left)).has_changes()  # edited again
    assert await _runtime({"notes.txt": ("??", "h2")}, dict(left)).has_changes()  # an edit undone is a change
    assert await _runtime({**left, "new.py": ("??", "h4")}, dict(left)).has_changes()
    with_cache = {**left, "__pycache__/cron.cpython-315.pyc": ("??", "h5"), "coverage.json": ("??", "h6")}
    assert not await _runtime(with_cache, dict(left)).has_changes()  # what the test run left
    assert not await _runtime({}, {}).has_changes()


# ---------------------------------------------------------------------- ADR 0034: the note to start writing
FINISH = "    - tools: [{name: finish, args: {status: done, summary: Done.}}]\n"


def write_notes(state: RunState) -> list[dict[str, Any]]:
    return [
        m for m in state.messages if m["role"] == "user" and "no file has changed yet" in str(m["content"])
    ]


async def test_a_run_that_only_reads_is_told_once_to_start_writing(tmp_path: Path) -> None:
    """Live 2026-12-14: MiniMax read for 17 and 20 steps on a three-file task and never wrote, until E5 twice."""
    fake = write_script(tmp_path, "reader", reads(12) + FINISH)
    state, deps, *_ = make(fake, "reader")
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED and state.steps == 13
    assert write_notes(state) == [{"role": "user", "content": WRITE_NOTE.format(steps=8)}]
    note = state.messages.index(write_notes(state)[0])
    tool_results_before = [m for m in state.messages[:note] if m["role"] == "tool"]
    assert len(tool_results_before) == 8  # sent once, right after the 8th step


async def test_no_note_when_the_run_changed_a_file_or_cannot_write(tmp_path: Path) -> None:
    fake = write_script(tmp_path, "writer", EDIT + reads(10) + FINISH)
    state, deps, *_ = make(fake, "writer")
    await executor_loop(state, deps)
    assert state.steps == 12 and state.changed and write_notes(state) == []

    fake = write_script(tmp_path, "asker", reads(10) + FINISH)
    state, deps, *_ = make(fake, "asker")
    state.tools = [t for t in state.tools if t["function"]["name"] not in ("write_file", "str_replace")]
    await executor_loop(state, deps)
    assert state.steps >= 10 and write_notes(state) == []

    fake = write_script(tmp_path, "off", reads(10) + FINISH)
    state, deps, *_ = make(fake, "off")
    deps.defaults = deps.defaults.model_copy(update={"write_note_steps": 0})
    await executor_loop(state, deps)
    assert state.steps == 11 and write_notes(state) == []


async def test_a_command_that_changes_nothing_does_not_count_as_a_change(tmp_path: Path) -> None:
    bash = "    - tools: [{name: bash, args: {command: ls}}]\n"
    fake = write_script(tmp_path, "lister", bash + reads(9) + FINISH)
    state, deps, *_ = make(fake, "lister")
    await executor_loop(state, deps)
    assert not state.changed and len(write_notes(state)) == 1


def ask_run(tmp_path: Path, name: str, steps: str) -> tuple[RunState, LoopDeps, MemoryEventSink, MemoryStore]:
    """An ask run (read-only tools, no finish) on a scripted model."""
    (tmp_path / f"{name}.yaml").write_text(f"name: {name}\nroles:\n  ask:\n{steps}", encoding="utf-8")
    state, deps, sink, _, store = make(FakeModel(tmp_path), name)
    state.role, state.tools = "ask", tools_for("ask")
    state.messages = build_messages("ask", "# Project context\n", f"## TASK\n[fake:{name}] create a game")
    return state, deps, sink, store


async def test_an_answer_lost_to_reasoning_ends_the_run_for_the_next_model(tmp_path: Path) -> None:
    # QA 2026-12-14 (ADR 0037): MiniMax as `ask` spent its whole limit on reasoning, wrote nothing, and the session
    # showed "Done" with no reply. Asking it again with more room took 11 more minutes and failed the same way, so the
    # run ends at once and the caller moves to the next model (and reports the error itself).
    state, deps, sink, store = ask_run(
        tmp_path, "lost", "    - say: Here is the game.\n      reasoning: 5000\n"
    )
    state.max_tokens = 1000  # the call's limit is below the reasoning the step needs
    out = await executor_loop(state, deps)
    assert (
        out.kind == OutcomeKind.ERROR
        and out.error_code == "empty_answer"
        and "reasoning" in (out.reason or "")
    )
    assert state.steps == 1 and state.max_tokens == 1000
    assert store.calls[0].text == "" and store.calls[0].usage.reasoning == 1000
    assert store.messages == [] and "error" not in sink.types()


async def test_an_answer_declined_in_the_middle_is_replaced_on_screen(tmp_path: Path) -> None:
    """ADR 0054: a Claude refusal empties the reply, but its first part was already streamed to the browser."""
    from dataclasses import replace

    fake = write_script(
        tmp_path,
        "declined",
        "    - say: Hidden.\n    - tools: [{name: finish, args: {status: done, summary: Done.}}]\n",
    )
    state, deps, sink, *_ = make(fake, "declined")
    real = deps.client.complete
    calls: list[int] = []

    async def declining(req: Any, *, on_delta: Any = None, on_retry: Any = None) -> LlmResult:
        result = await real(req)
        calls.append(1)
        if len(calls) > 1:
            return result
        await on_delta("Here is how to")
        empty = {"role": "assistant", "content": None}
        return replace(
            result, text="", tool_calls=[], finish_reason="content_filter", assistant_message=empty
        )

    deps.client.complete = declining  # type: ignore[method-assign]
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED and out.summary == "Done."
    completed = [e.payload for e in sink.events if e.type == "message.completed"]
    assert [c["text"] for c in completed] == [DECLINED]


async def test_an_answer_empty_twice_ends_as_empty_answer(tmp_path: Path) -> None:
    state, deps, sink, _ = ask_run(tmp_path, "mute", '    - say: ""\n' * 2)
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.ERROR and out.error_code == "empty_answer"
    assert state.steps == 2 and state.max_tokens is None  # it did not reason, so no extra room
    assert {"role": "user", "content": EMPTY_NOTE} in state.messages
    assert "error" not in sink.types()  # the caller reports it


async def test_an_empty_executor_reply_is_asked_again_then_nudged(tmp_path: Path) -> None:
    fake = write_script(tmp_path, "blank", '    - say: ""\n    - say: ""\n    - say: Done now.\n')
    state, deps, *_ = make(fake, "blank")
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED and out.summary == "Done now."
    assert {"role": "user", "content": EMPTY_NOTE} in state.messages
    assert {"role": "user", "content": "Continue with tools, or call finish()."} in state.messages


async def test_an_executor_that_reasoned_out_gets_room_to_think(tmp_path: Path) -> None:
    think = "    - reasoning: 5000\n"
    fake = write_script(
        tmp_path,
        "deep",
        think + think + "      tools: [{name: finish, args: {status: done, summary: Ok.}}]\n",
    )
    state, deps, *_ = make(fake, "deep")
    state.max_tokens = 1000
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED and out.summary == "Ok."
    assert state.steps == 2 and state.max_tokens == EMPTY_RETRY_MAX_TOKENS
    assert next(m["content"] for m in state.messages if m["role"] == "assistant") == EMPTY_TURN


# ---------------------------------------------------------------- ADR 0045: slim project context
CONTEXT = render_project_context(
    "# Demo\n\n## Install\n" + "People read this part. " * 60,
    "README.md",
    "".join(f"pkg/m{i}.py:\n  def f{i}(x)\n" for i in range(60)),
    VerifyConfig(test=["pytest -q"], test_narrow="pytest -q {target}"),
)
FINISH = "    - tools: [{name: finish, args: {status: done, summary: Done.}}]\n"


def _uncached() -> RegistryFile:
    """models.yaml with the fake open endpoint measured as caching nothing, as NIM MiniMax and Nemotron 3 Ultra are."""
    model = FILE.models["fake-open"]
    endpoints = [ep.model_copy(update={"prompt_cache": "none"}) for ep in model.endpoints]
    models = {**FILE.models, "fake-open": model.model_copy(update={"endpoints": endpoints})}
    return FILE.model_copy(update={"models": models})


UNCACHED = _uncached()


def _with_context(state: RunState, *, slim: bool) -> None:
    state.messages[1] = {**state.messages[1], "content": CONTEXT}
    state.slim_context = slim


def _spy(fake: FakeModel) -> list[str]:
    """The project context part of every call the fake model answers."""
    sent: list[str] = []
    respond = fake.respond

    def wrapped(**kw: Any) -> Any:
        content = kw["messages"][1]["content"]
        if isinstance(content, list):
            content = "".join(str(b.get("text", "")) for b in content)
        sent.append(str(content))
        return respond(**kw)

    fake.respond = wrapped  # type: ignore[method-assign]
    return sent


async def test_the_readme_and_repo_map_leave_after_the_first_change(tmp_path: Path) -> None:
    fake = write_script(tmp_path, "slim", reads(2) + EDIT + reads(1, 2) + FINISH)
    state, deps, *_ = make(fake, "slim", registry_file=UNCACHED)
    _with_context(state, slim=True)
    sent = _spy(fake)
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED and state.context_slimmed
    slim = state.messages[1]["content"]
    assert slim == slim_project_context(CONTEXT) and len(slim) < len(CONTEXT) / 3
    assert "People read this part" not in slim and "def f1" not in slim
    assert "README.md was shown at the start" in slim and "call repo_map or search" in slim
    assert slim.endswith("## Verification commands\n- test: pytest -q\n- one test: pytest -q {target}\n")
    # The calls before the change sent the whole context, the ones after it the slim one.
    assert sent[:3] == [CONTEXT] * 3 and sent[3:] == [slim] * (len(sent) - 3)


async def test_a_cached_endpoint_or_the_setting_keeps_the_whole_context(tmp_path: Path) -> None:
    # Not asked for at the start; turned off; and asked for, but the endpoint that answered caches (fake-open is
    # `auto`), as when a run moves from NIM to a caching endpoint of the same model.
    for slim, setting, file in ((False, True, UNCACHED), (True, False, UNCACHED), (True, True, FILE)):
        fake = write_script(tmp_path, "keep", EDIT + reads(1) + FINISH)
        state, deps, *_ = make(fake, "keep", registry_file=file)
        _with_context(state, slim=slim)
        deps.defaults = DEFAULTS.model_copy(update={"slim_context_after_change": setting})
        await executor_loop(state, deps)
        assert state.messages[1]["content"] == CONTEXT


async def test_no_change_keeps_the_whole_context(tmp_path: Path) -> None:
    fake = write_script(tmp_path, "nochange", reads(3) + FINISH)
    state, deps, *_ = make(fake, "nochange", registry_file=UNCACHED)
    _with_context(state, slim=True)
    await executor_loop(state, deps)
    assert state.messages[1]["content"] == CONTEXT and not state.context_slimmed
