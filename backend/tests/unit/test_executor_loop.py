"""Executor loop paths (plan 5.5) with the FakeModel, a stub tool runtime and an in-memory store."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.agent.context import build_messages
from app.agent.loop import LoopDeps, OutcomeKind, RunState, executor_loop
from app.agent.schemas import FinishArgs
from app.agent.tools.runtime import ToolResult
from app.agent.tools.specs import tools_for
from app.core.settings import Settings
from app.events.writer import MemoryEventSink
from app.llm.budget import BudgetReached, BudgetStatus
from app.llm.client import LlmResult, ModelClient, ToolCall
from app.llm.fake import FakeModel
from app.registry.registry import Registry
from app.registry.schema import Budget, load_registry_file, load_routing_file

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
            out.append(r)
        return out

    async def progress_marker(self) -> str:
        return str(self.marker)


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
) -> tuple[RunState, LoopDeps, MemoryEventSink, StubRuntime, MemoryStore]:
    reg = Registry(file=FILE, settings=Settings(LLM_MODE=env_mode), env={})  # type: ignore[arg-type]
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
