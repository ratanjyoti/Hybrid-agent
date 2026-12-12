"""The planner's context and budget (ADR 0014): a repo map focused on the request, hidden old reads with a larger keep,
a wrap-up note instead of a hard budget stop, and cache reads counted at their price weight."""

from __future__ import annotations

import dataclasses
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.agent.compaction import MASK_MARK
from app.agent.context import ProjectContextCache, TaskBrief, render_project_context
from app.agent.loop import (
    NOT_RUN,
    WRAP_UP,
    WRAP_UP_CALLS,
    OutcomeKind,
    RunState,
    _near_budget,
    budget_tokens,
    executor_loop,
)
from app.agent.runner import run_budget
from app.agent.taskpack import MAX_FOCUS_FILES, build_task_pack, focus_files
from app.agent.tools.specs import tools_for
from app.llm.usage import TokenUsage
from app.registry.schema import Budget
from app.router.engine import get_router
from app.sandbox.detect import VerifyConfig
from tests.unit.test_executor_loop import make, write_script
from tests.unit.test_lean_tokens import LongRuntime, PackRuntime, tool_contents


def reads(n: int, start: int = 0) -> str:
    return "".join(f"    - tools: [{{name: read_file, args: {{path: f{i}.py}}}}]\n" for i in range(start, n))


def planner_like(state: RunState, budget: Budget) -> RunState:
    """A run that ends with a final answer (no finish tool) and wraps up near its budget, as start_run sets it up."""
    state.tools = tools_for("planner")
    state.budget = budget
    state.wrap_up = True
    return state


def user_texts(state: RunState) -> list[str]:
    return [m["content"] for m in state.messages if m.get("role") == "user" and isinstance(m["content"], str)]


# ---------------------------------------------------------------- the token budget counts cache reads at 1/10


def test_budget_tokens_weight_cache_reads() -> None:
    assert budget_tokens(TokenUsage(input_uncached=100, cache_read=1000, cache_write=50, output=999)) == 250
    assert budget_tokens(TokenUsage(cache_read=1)) == 1  # rounded up: a call never counts as free
    assert budget_tokens(TokenUsage(input_uncached=300)) == 300  # endpoints without a cache: unchanged


# ---------------------------------------------------------------- wrap-up instead of a hard stop


async def test_planner_wraps_up_and_answers_instead_of_hitting_the_token_budget(tmp_path: Path) -> None:
    # The first read uses the whole (tiny) token budget. The planner is told to stop reading; its next tool call is
    # not run; then it answers.
    fake = write_script(tmp_path, "wrap", reads(2) + "    - json: {title: Plan}\n")
    state, deps, _, runtime, _ = make(fake, "wrap")
    budget = Budget(max_steps=15, max_attempts=1, max_usd=Decimal("5"), max_input_tokens=1)
    out = await executor_loop(planner_like(state, budget), deps)
    assert out.kind == OutcomeKind.FINISHED and json.loads(out.summary) == {"title": "Plan"}
    assert state.wrapped_at == 1 and state.steps == 3
    assert runtime.steps == [["read_file"]]  # only the read before the note ran
    assert user_texts(state).count(WRAP_UP) == 1
    assert tool_contents(state.messages) == ["read_file ok", NOT_RUN]


async def test_wrap_up_gives_up_after_its_calls(tmp_path: Path) -> None:
    fake = write_script(tmp_path, "stubborn", reads(10))
    state, deps, _, runtime, _ = make(fake, "stubborn")
    budget = Budget(max_steps=15, max_attempts=1, max_usd=Decimal("5"), max_input_tokens=1)
    out = await executor_loop(planner_like(state, budget), deps)
    assert out.kind == OutcomeKind.BUDGET
    assert f"no final answer within {WRAP_UP_CALLS} calls after the wrap-up note" in (out.reason or "")
    assert state.steps == 1 + WRAP_UP_CALLS and runtime.steps == [["read_file"]]
    assert tool_contents(state.messages)[1:] == [NOT_RUN] * WRAP_UP_CALLS


async def test_the_last_step_of_the_step_budget_is_kept_for_the_answer(tmp_path: Path) -> None:
    fake = write_script(tmp_path, "steps", reads(2) + "    - json: {title: Plan}\n")
    state, deps, _, runtime, _ = make(fake, "steps")
    budget = Budget(max_steps=3, max_attempts=1, max_usd=Decimal("5"))
    out = await executor_loop(planner_like(state, budget), deps)
    assert out.kind == OutcomeKind.FINISHED and state.wrapped_at == 2 and state.steps == 3
    assert runtime.steps == [["read_file"], ["read_file"]]
    assert user_texts(state)[-1] == WRAP_UP


async def test_executor_runs_still_stop_at_their_budget(tmp_path: Path) -> None:
    # E5 escalation depends on BUDGET for executors: no wrap-up note there.
    fake = write_script(tmp_path, "exec", reads(5))
    state, deps, *_ = make(fake, "exec", budget=Budget(max_steps=3, max_attempts=1, max_usd=Decimal("5")))
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.BUDGET and "step budget of 3" in (out.reason or "")
    assert WRAP_UP not in user_texts(state) and state.wrapped_at is None


def test_near_budget_on_cost_tokens_and_steps(tmp_path: Path) -> None:
    fake = write_script(tmp_path, "near", reads(1))
    state, *_ = make(fake, "near")
    state.budget = Budget(max_steps=15, max_attempts=1, max_usd=Decimal("1.00"), max_input_tokens=100_000)
    assert not _near_budget(state)
    state.cost_usd = Decimal("0.70")
    assert _near_budget(state)
    state.cost_usd = Decimal(0)
    state.input_tokens = 70_000
    assert _near_budget(state)
    state.input_tokens = 0
    state.steps = 14
    assert _near_budget(state)


# ---------------------------------------------------------------- masking with the planner's keep count


async def test_planner_masking_keeps_its_newest_five_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.agent.loop.MASK_FILE_KEEP_CHARS", 0)  # the keep-N rule alone (no file views)
    steps = reads(8) + "    - tools: [{name: finish, args: {status: done, summary: ok}}]\n"
    fake = write_script(tmp_path, "keep5", steps)
    state, deps, *_ = make(fake, "keep5")
    state.caches, state.mask_keep = False, 5
    deps = dataclasses.replace(deps, runtime=LongRuntime())  # type: ignore[arg-type]
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED
    contents = tool_contents(state.messages)
    # 8 reads are in by the last request; 3 are older than the newest 5 (an executor would hide 5 of them).
    assert len(contents) == 9 and len([c for c in contents if c.startswith(MASK_MARK)]) == 3


# ---------------------------------------------------------------- the focused repo map


async def test_focus_files_lists_named_files_then_the_best_matches() -> None:
    rt = PackRuntime({}, rg="./c.py:1\n./a.py:3\n")
    brief = TaskBrief("Plan the request.", description="Fix parse_config in the loader", files_hint=["m.py"])
    assert await focus_files(rt, brief) == ["m.py", "a.py", "c.py"]  # type: ignore[arg-type]
    many = "".join(f"./f{i}.py:{100 - i}\n" for i in range(40))
    assert len(await focus_files(PackRuntime({}, rg=many), brief)) == MAX_FOCUS_FILES  # type: ignore[arg-type]


async def test_focus_files_never_raises() -> None:
    async def broken(*_: Any, **__: Any) -> Any:
        raise OSError("sandbox gone")

    manager = SimpleNamespace(exec=broken)
    rt = SimpleNamespace(ctx=SimpleNamespace(manager=manager, container="c", root="/w", allow_secrets=False))
    brief = TaskBrief("Plan", description="Fix parse_config", files_hint=["m.py"])
    assert await focus_files(rt, brief) == ["m.py"]  # type: ignore[arg-type]


async def test_task_pack_reuses_the_located_files() -> None:
    rt = PackRuntime({"a.py": "def parse_config(): ...\n"}, rg="./a.py:3\n")
    pack = await build_task_pack(rt, TaskBrief("Fix parse_config"), located=["a.py"])  # type: ignore[arg-type]
    assert "### a.py" in pack and rt.commands == []  # no second search


class MapManager:
    """Just enough of SandboxManager for build_project_context: git HEAD, file reads and the repo map script."""

    def __init__(self) -> None:
        self.map_requests: list[dict[str, Any]] = []

    async def exec(self, container: Any, cmd: list[str], **kw: Any) -> SimpleNamespace:
        if cmd[:2] == ["git", "rev-parse"]:
            return SimpleNamespace(exit_code=0, stdout="abc123\n")
        self.map_requests.append(json.loads(kw["stdin"]))
        return SimpleNamespace(exit_code=0, stdout=json.dumps({"map": "a.py:\n  function f (L1)"}))

    async def fileops(self, container: Any, req: dict[str, Any]) -> dict[str, Any]:
        return {"ok": False}


async def test_project_context_ranks_the_focus_files_and_caches_per_focus() -> None:
    cache, manager, verify = ProjectContextCache(), MapManager(), VerifyConfig()
    plain = await cache.get(manager, "c", "/w", verify)  # type: ignore[arg-type]
    focused = await cache.get(manager, "c", "/w", verify, priority=["a.py", "b.py"])  # type: ignore[arg-type]
    assert [r["priority"] for r in manager.map_requests] == [[], ["a.py", "b.py"]]
    assert "## Repo map\n" in plain and "## Repo map (files that match the request first)\n" in focused
    # Each version is cached on its own; executors keep the byte-stable plain map.
    assert await cache.get(manager, "c", "/w", verify) == plain  # type: ignore[arg-type]
    assert await cache.get(manager, "c", "/w", verify, priority=["a.py", "b.py"]) == focused  # type: ignore[arg-type]
    assert len(manager.map_requests) == 2
    assert plain == render_project_context("", "", "a.py:\n  function f (L1)", verify)


# ---------------------------------------------------------------- ADR 0023: an open model in a frontier role


def test_open_model_in_a_frontier_role_gets_the_open_token_budget() -> None:
    d = get_router().defaults
    frontier, open_tokens = d.frontier_budget, d.open_budget.max_input_tokens
    assert frontier.max_input_tokens is not None and open_tokens is not None
    assert frontier.max_input_tokens < open_tokens  # the case seen on live eval T02 (150k vs 240k)
    raised = run_budget(frontier, "executor", "open", d)
    assert raised.max_input_tokens == open_tokens
    assert (raised.max_steps, raised.max_usd) == (frontier.max_steps, frontier.max_usd)  # the cost cap stays
    # A frontier model, a planner, a small model and a larger budget are left alone.
    assert run_budget(frontier, "executor", "frontier", d) == frontier
    assert run_budget(d.planner_budget or frontier, "planner", "open", d) == (d.planner_budget or frontier)
    assert run_budget(d.small_budget, "executor", "small", d) == d.small_budget
    big = frontier.model_copy(update={"max_input_tokens": open_tokens * 2})
    assert run_budget(big, "executor", "open", d) == big
