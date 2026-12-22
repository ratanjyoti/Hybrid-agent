# ruff: noqa: F811 - pytest injects the imported `stack` fixture by parameter name
"""ADR 0016 logic check, through the real API, worker loop and sandbox with FakeModel scripts:
a confirmed violation goes back to the executor and is re-run, a wrong test is set aside, and nothing testable asks
for a review. The checker's test files run in the sandbox and never reach the checkpoint.

Run in the worker service: `docker compose run --rm --no-deps worker pytest tests/integration/test_logic_check_scenarios.py`.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.db.models import LlmCall, Run, Verification
from app.sandbox.workspace import worktree_path
from tests.integration.test_m7_scenarios import _calc, _db_rows, _git_log, _task
from tests.integration.test_session_flow import (  # noqa: F401 - `stack` is a fixture
    Stack,
    _session_status,
    create_session,
    events_of,
    project_of,
    stack,
    wait_db,
)

pytestmark = [pytest.mark.integration, pytest.mark.docker]


async def _checks(task_id: str) -> list[Verification]:
    return await _db_rows(Verification, Verification.task_id == task_id, order=Verification.created_at)


async def _kinds(task_id: str) -> list[str]:
    runs = await _db_rows(Run, Run.task_id == task_id, order=Run.started_at)
    return [r.kind for r in runs]


async def _files(stack: Stack, sid: str) -> list[str]:
    container = await stack.manager.ensure_session_container(await project_of(sid), sid)
    assert container is not None
    res = await stack.manager.exec(
        container, ["sh", "-c", "git ls-files; git status --porcelain"], workdir=worktree_path(sid)
    )
    return res.stdout.splitlines()


async def test_a_confirmed_violation_goes_back_to_the_executor(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:m16_logic_violation] fix add() in the calculator")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=90)
    task = await _task(sid)
    assert task.status == "passed" and task.attempts == 2 and task.model_id == "fake-open"
    checks = await _checks(task.id)
    assert [(v.stage, v.status) for v in checks] == [
        ("test", "passed"),
        ("logic", "failed"),
        ("test", "passed"),
        ("logic", "passed"),
    ]
    found = checks[1]
    assert found.failing_tests and found.failing_tests[0].startswith("logic R1 #1")
    assert found.signature and "5 != 1" in found.output_excerpt
    assert "earlier now pass" in checks[3].output_excerpt  # round 2 re-ran the case, no new hunt
    kinds = await _kinds(task.id)
    assert kinds.count("logic_contract") == 1 and kinds.count("logic_hunt") == 1
    assert kinds.count("logic_confirm") == 1 and kinds.count("executor") == 1  # E1: the same run fixed it
    # The progress rules handled the failed case like a failed check.
    events = await events_of(sid)
    assessments: list[dict[str, Any]] = [e.payload for e in events if e.type == "task.assessment"]
    assert [(a["stage"], a["action"]) for a in assessments] == [("logic", "reflect")]
    assert "return a + b" in await _calc(stack, sid)
    assert (await _git_log(stack, sid))[0] == "agent: Fix add() in calc.py"
    assert not [f for f in await _files(stack, sid) if "logic_check" in f]  # the checker's files are gone
    assert task.summary and "Logic check: 1 independent test passed." in task.summary
    assert "Assumed: a and b are numbers" in task.summary


async def test_a_wrong_test_is_set_aside(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:m16_logic_wrong_test] fix add() in the calculator")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=90)
    task = await _task(sid)
    assert task.status == "passed" and task.attempts == 1
    checks = await _checks(task.id)
    assert [(v.stage, v.status) for v in checks] == [("test", "passed"), ("logic", "passed")]
    assert "strings are rejected: failed (test_wrong)" in checks[1].output_excerpt
    assert "a negative number keeps its sign: passed" in checks[1].output_excerpt
    assert (await _kinds(task.id)).count("logic_confirm") == 1
    assert task.summary and "Logic check: 1 independent test passed." in task.summary
    assert "Open questions: Should add() accept strings?" in task.summary
    assert not [f for f in await _files(stack, sid) if "logic_check" in f]


async def test_passing_tests_in_a_failed_file_are_evidence(stack: Stack) -> None:
    """ADR 0045: one file held a wrong test and a valid one. The valid one passed, so no review is asked for."""
    sid = await create_session(stack, "[fake:m45_logic_partly] fix add() in the calculator")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=90)
    task = await _task(sid)
    assert task.status == "passed" and task.attempts == 1
    checks = await _checks(task.id)
    assert [(v.stage, v.status) for v in checks] == [("test", "passed"), ("logic", "passed")]
    assert (
        "signs and types in one file: failed (test_wrong; 1 of its tests passed)" in checks[1].output_excerpt
    )
    assert task.summary and "Logic check: 1 independent test file passed in part." in task.summary


async def test_nothing_testable_asks_for_a_review(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:m16_logic_insufficient] fix add() in the calculator")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=90)
    task = await _task(sid)
    assert task.status == "passed" and task.attempts == 1
    checks = await _checks(task.id)
    assert [(v.stage, v.status) for v in checks] == [
        ("test", "passed"),
        ("logic", "skipped"),
        ("review", "passed"),
    ]
    assert "none of the checker's tests ran as valid tests" in checks[1].output_excerpt
    assert "the logic check could not test the change" in checks[2].command
    assert "logic_confirm" not in await _kinds(task.id)  # no failed test to look at again


async def test_a_review_that_ran_out_while_reasoning_is_asked_again_with_more_room(stack: Stack) -> None:
    # The reviewer needs 3000 tokens of reasoning; the review's 2000-token limit gives only reasoning and no text.
    sid = await create_session(stack, "[fake:review_reasoned_out] fix add() in the calculator")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=90)
    task = await _task(sid)
    assert task.status == "passed"
    checks = await _checks(task.id)
    assert [(v.stage, v.status) for v in checks] == [
        ("test", "passed"),
        ("logic", "skipped"),
        ("review", "passed"),
    ]
    reviews = [r for r in await _db_rows(Run, Run.task_id == task.id) if r.kind == "reviewer"]
    assert len(reviews) == 1 and reviews[0].steps == 2
    calls = await _db_rows(LlmCall, LlmCall.run_id == reviews[0].id, order=LlmCall.created_at)
    assert len(calls) == 2
    assert (calls[0].output_tokens, calls[0].reasoning_tokens) == (0, 2000)  # all reasoning, no answer
    assert calls[1].output_tokens > 0 and calls[1].reasoning_tokens == 3000  # room to think, then the review


async def test_an_objection_to_a_wrong_test_is_heard(stack: Stack) -> None:
    """ADR 0052 (live 2026-12-22: a wrong confirmed test was re-run on every attempt until the task failed on correct
    code). The executor objects in finish(dispute=...); the checker looks again, sets the test aside, and a review
    takes the place of the evidence that is gone."""
    sid = await create_session(stack, "[fake:m52_logic_dispute] fix add() in the calculator")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=120)
    task = await _task(sid)
    assert task.status == "passed" and task.model_id == "fake-open"
    checks = await _checks(task.id)
    assert [(v.stage, v.status) for v in checks] == [
        ("test", "passed"),
        ("logic", "failed"),
        ("test", "passed"),
        ("logic", "passed"),
        ("review", "passed"),
    ]
    assert "set aside 1 case(s) after the coding model's objection" in checks[3].output_excerpt
    assert "The request never asks for rounding." in checks[3].output_excerpt
    assert "set aside a failing test after the coding model's objection" in checks[4].command
    # Every fake model is one family, so the review had to run on the coding model's own family; it says so.
    assert checks[4].command.endswith("on the coding model's own model family")
    kinds = await _kinds(task.id)
    assert (
        kinds.count("logic_confirm") == 2 and kinds.count("logic_hunt") == 1 and kinds.count("executor") == 1
    )
    assert "return a + b" in await _calc(stack, sid)  # the code was not bent to the wrong test
    assert (
        task.summary
        and "set aside after the coding model's objection: R1: fractions are rounded" in task.summary
        and "Reviewed by fake-frontier, from the coding model's own model family" in task.summary
    )
    assert not [f for f in await _files(stack, sid) if "logic_check" in f or "rounding" in f]
