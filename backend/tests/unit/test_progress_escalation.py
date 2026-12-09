"""ADR 0012: environment check, progress analyzer, error similarity, the rules (`assess`) and the judge check."""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.context import render_handoff
from app.agent.envcheck import classify
from app.agent.escalation import (
    JUDGE_EXTRA,
    MAX_TASK_FAILURES,
    PROGRESS_BONUS,
    TASK_TIME_LIMIT_S,
    FailureFacts,
    apply_judge,
    assess,
)
from app.agent.judge import evidence
from app.agent.orchestrator import FailureLog
from app.agent.progress import Attempt, Delta, compare, similarity, snapshot
from app.agent.schemas import Handoff, JudgeVerdict
from app.agent.signature import error_core, error_signature, exception_family, loose_signature
from app.agent.verifier import StageResult, VerificationReport

PY_FAIL_A = """
tests/test_slug.py:12: in test_basic
    assert slugify("Hello World") == "hello-world"
E   AssertionError: assert 'Hello World' == 'hello-world'
FAILED tests/test_slug.py::test_basic - AssertionError
1 failed, 4 passed in 0.12s
"""
PY_FAIL_B = """
tests/test_slug.py:18: in test_unicode
    assert slugify("Café") == "cafe"
E   AssertionError: assert 'caf' == 'cafe'
FAILED tests/test_slug.py::test_unicode - AssertionError
1 failed, 4 passed in 0.31s
"""


def report(
    stage: str = "test",
    output: str = PY_FAIL_A,
    failing: list[str] | None = None,
    passed: int | None = 4,
    failed: int | None = 1,
) -> VerificationReport:
    failing = failing if failing is not None else ["tests/test_slug.py::test_basic"]
    tests: dict[str, Any] | None = (
        {"passed": passed, "failed": failed, "errors": 0, "failing": failing} if passed is not None else None
    )
    stages = [StageResult("lint", "passed")] if stage != "lint" else []
    stages.append(
        StageResult(
            stage,
            "failed",
            "pytest -q",
            output,
            failing,
            error_signature(stage, failing, output),
            10,
            tests if stage == "test" else None,
        )
    )
    return VerificationReport(stages)


def attempt(diff: str = "diff-1", **kw: Any) -> Attempt:
    return snapshot(report(**kw), diff)


def facts(
    cur: Attempt,
    earlier: list[Attempt] | None = None,
    *,
    run_attempts: int = 1,
    max_attempts: int = 2,
    role: str = "open_executor",
    elapsed_s: float = 60,
    env_fixes: int = 0,
    judge_calls: int = 0,
) -> FailureFacts:
    earlier = earlier or []
    return FailureFacts(
        attempt=cur,
        delta=compare(earlier, cur),
        earlier=earlier,
        run_attempts=run_attempts,
        max_attempts=max_attempts,
        role=role,
        elapsed_s=elapsed_s,
        env_fixes=env_fixes,
        judge_calls=judge_calls,
    )


# ------------------------------------------------------------------ signatures and similarity


def test_loose_signature_matches_the_same_kind_of_error() -> None:
    assert exception_family(PY_FAIL_A) == "assertion"
    # Different test, message and line: the exact signatures differ, the loose ones match.
    sig_a = error_signature("test", ["tests/test_slug.py::test_basic"], PY_FAIL_A)
    sig_b = error_signature("test", ["tests/test_slug.py::test_unicode"], PY_FAIL_B)
    assert sig_a != sig_b
    assert loose_signature("test", PY_FAIL_A) == loose_signature("test", PY_FAIL_B)
    assert loose_signature("test", PY_FAIL_A) != loose_signature("lint", PY_FAIL_A)


def test_error_core_drops_numbers_that_change() -> None:
    a = error_core("test", [], "E   ValueError: bad id 123456 at 0x7f3a2b\n")
    b = error_core("test", [], "E   ValueError: bad id 987654 at 0x11aa22\n")
    assert a == b
    assert similarity(a, b) == 1.0
    assert similarity(a, error_core("test", [], "E   KeyError: 'name'\n")) < 0.85


# ------------------------------------------------------------------ environment


@pytest.mark.parametrize(
    ("stage", "output", "kind"),
    [
        ("setup", "WARNING: Retrying ... NewConnectionError ... pypi.org ...", "network"),
        ("setup", "fatal: unable to access: Could not resolve host: github.com", "network"),
        ("test", "OSError: [Errno 28] No space left on device", "resources"),
        ("test", "bash: line 1: pytest: command not found", "missing_dependency"),
        ("build", "sh: 1: cargo: not found", "missing_tool"),
        ("test", "E   ModuleNotFoundError: No module named 'requests'", "missing_dependency"),
        ("test", "Error: Cannot find module 'lodash'", "missing_dependency"),
    ],
)
def test_environment_problems(stage: str, output: str, kind: str) -> None:
    issue = classify(stage, output)
    assert issue is not None and issue.kind == kind


@pytest.mark.parametrize(
    "output",
    [
        PY_FAIL_A,
        "Error: user not found",  # an application message, not a shell one
        "[timed out after 900 s]",  # usually an endless loop in the code
        "requests.exceptions.ConnectionError: Max retries exceeded with url: /api (http://localhost:8000)",
        "Error: Cannot find module './utils'",  # the project's own file
    ],
)
def test_code_failures_are_not_environment_problems(output: str) -> None:
    assert classify("test", output) is None


# ------------------------------------------------------------------ progress


def test_first_attempt() -> None:
    assert compare([], attempt()).verdict == "first"


def test_fewer_failing_tests_is_progress() -> None:
    prev = attempt(failing=["t::a", "t::b", "t::c"], passed=2, failed=3)
    cur = attempt(diff="diff-2", failing=["t::c"], passed=4, failed=1)
    d = compare([prev], cur)
    assert d.verdict == "progress"
    assert d.fixed == ("t::a", "t::b")


def test_failing_at_a_later_stage_is_progress() -> None:
    prev = attempt(stage="lint", output="app.py:3:1: F401 unused import", failing=[], passed=None)
    cur = attempt(diff="diff-2")
    assert compare([prev], cur).verdict == "progress"


def test_failing_at_an_earlier_stage_is_a_regression() -> None:
    prev = attempt()
    cur = attempt(diff="diff-2", stage="lint", output="app.py:3:1: E999 SyntaxError", failing=[], passed=None)
    assert compare([prev], cur).verdict == "regression"


def test_breaking_passing_tests_is_a_regression() -> None:
    prev = attempt(failing=["t::a"], passed=4, failed=1)
    cur = attempt(diff="diff-2", failing=["t::a", "t::b", "t::c"], passed=2, failed=3)
    d = compare([prev], cur)
    assert d.verdict == "regression"
    assert d.broke == ("t::b", "t::c")


def test_no_code_change_is_stalled() -> None:
    prev = attempt()
    cur = attempt(output=PY_FAIL_B, failing=["tests/test_slug.py::test_unicode"])  # same diff
    d = compare([prev], cur)
    assert d.verdict == "stalled" and not d.code_changed


def test_similar_error_after_a_code_change_is_stalled() -> None:
    prev = attempt()
    cur = attempt(diff="diff-2", output=PY_FAIL_A.replace("0.12s", "0.50s"))
    assert compare([prev], cur).verdict == "stalled"


def test_a_different_error_without_progress_is_changed() -> None:
    prev = attempt()
    other = "E   KeyError: 'title'\nsrc/app/models.py:40: in load\nFAILED tests/test_db.py::test_load - KeyError\n"
    cur = attempt(diff="diff-2", output=other, failing=["tests/test_db.py::test_load"])
    assert compare([prev], cur).verdict == "changed"


# ------------------------------------------------------------------ rules


def test_first_failure_reflects() -> None:
    assert assess(facts(attempt())).kind == "reflect"


def test_progress_earns_extra_attempts_up_to_the_bonus() -> None:
    prev = attempt(failing=["t::a", "t::b"], passed=3, failed=2)
    cur = attempt(diff="diff-2", failing=["t::b"], passed=4, failed=1)
    within = facts(cur, [prev], run_attempts=2, max_attempts=2)
    assert assess(within).kind == "reflect"  # the plain limit (2) would have escalated
    used = facts(cur, [prev], run_attempts=2 + PROGRESS_BONUS, max_attempts=2)
    action = assess(used)
    assert action.kind == "escalate" and action.role == "frontier_executor"


def test_regression_escalates() -> None:
    prev = attempt(failing=["t::a"], passed=4, failed=1)
    cur = attempt(diff="diff-2", failing=["t::a", "t::b"], passed=3, failed=2)
    action = assess(facts(cur, [prev], run_attempts=1))
    assert action.kind == "escalate" and "passed now fail" in action.reason


def test_the_same_error_as_any_earlier_attempt_escalates() -> None:
    a = attempt()
    b = attempt(diff="diff-2", output=PY_FAIL_B, failing=["tests/test_slug.py::test_unicode"])
    back = attempt(diff="diff-3")  # A -> B -> A
    assert assess(facts(back, [a, b], run_attempts=1)).kind == "escalate"


def test_the_same_kind_of_error_three_times_escalates() -> None:
    a = attempt(failing=["t::a"])
    b = attempt(diff="d2", output=PY_FAIL_B, failing=["t::b"])
    c = attempt(diff="d3", output=PY_FAIL_A.replace("test_basic", "test_other"), failing=["t::c"])
    action = assess(facts(c, [a, b], run_attempts=1))
    assert action.kind == "escalate" and "same kind of error" in action.reason


def test_stalled_escalates() -> None:
    prev = attempt()
    cur = attempt(output=PY_FAIL_B, failing=["tests/test_slug.py::test_unicode"])
    action = assess(facts(cur, [prev], run_attempts=1))
    assert action.kind == "escalate" and "no code change" in action.reason


def _changed_pair() -> tuple[Attempt, Attempt]:
    prev = attempt()
    other = "E   KeyError: 'title'\nsrc/app/models.py:40: in load\nFAILED tests/test_db.py::test_load - KeyError\n"
    return prev, attempt(diff="diff-2", output=other, failing=["tests/test_db.py::test_load"])


def test_unclear_evidence_asks_the_judge() -> None:
    prev, cur = _changed_pair()
    assert assess(facts(cur, [prev], run_attempts=2, max_attempts=2)).kind == "judge"


def test_no_judge_calls_left_uses_the_plain_limit() -> None:
    prev, cur = _changed_pair()
    assert assess(facts(cur, [prev], run_attempts=1, judge_calls=2)).kind == "reflect"
    assert assess(facts(cur, [prev], run_attempts=2, judge_calls=2)).kind == "escalate"


def test_environment_the_user_must_fix_stops_without_escalating() -> None:
    cur = attempt(stage="setup", output="Could not resolve host: pypi.org", failing=[], passed=None)
    action = assess(facts(cur))
    assert action.kind == "stop" and action.trigger == "ENV"


def test_fixable_environment_gets_one_guided_retry_then_escalates() -> None:
    out = "E   ModuleNotFoundError: No module named 'requests'"
    cur = attempt(output=out, failing=[])
    first = assess(facts(cur, run_attempts=2, max_attempts=2))
    assert first.kind == "reflect" and first.trigger == "ENV" and "dependency file" in first.feedback
    again = assess(facts(cur, run_attempts=2, max_attempts=2, env_fixes=1))
    assert again.kind == "escalate"


def test_limits_hold_whatever_the_evidence() -> None:
    prev = attempt(failing=["t::a", "t::b"], passed=3, failed=2)
    cur = attempt(diff="diff-2", failing=["t::b"], passed=4, failed=1)  # progress
    many = [prev] * (MAX_TASK_FAILURES - 1)
    assert assess(facts(cur, many, run_attempts=1)).kind == "escalate"
    assert assess(facts(cur, many, run_attempts=1, role="frontier_executor")).kind == "stop"
    slow = facts(cur, [prev], run_attempts=1, elapsed_s=TASK_TIME_LIMIT_S + 1)
    assert assess(slow).kind == "escalate"


def test_on_the_top_role_a_regression_uses_a_remaining_attempt_then_stops() -> None:
    prev = attempt(failing=["t::a"], passed=4, failed=1)
    cur = attempt(diff="diff-2", failing=["t::a", "t::b"], passed=3, failed=2)
    top = "frontier_executor"
    assert assess(facts(cur, [prev], run_attempts=1, role=top)).kind == "reflect"
    assert assess(facts(cur, [prev], run_attempts=2, role=top)).kind == "stop"


# ------------------------------------------------------------------ the judge's advice is checked


def _judge_facts(run_attempts: int = 2, **kw: Any) -> FailureFacts:
    prev, cur = _changed_pair()
    return facts(cur, [prev], run_attempts=run_attempts, max_attempts=2, **kw)


def test_no_or_unsure_advice_falls_back_to_the_rules() -> None:
    assert apply_judge(_judge_facts(), None).kind == "escalate"
    unsure = JudgeVerdict(action="continue", reason="maybe", confidence=0.2)
    assert apply_judge(_judge_facts(), unsure).kind == "escalate"


def test_continue_is_allowed_only_within_the_extra_attempt() -> None:
    go_on = JudgeVerdict(action="continue", reason="new error, real fixes", confidence=0.8)
    action = apply_judge(_judge_facts(), go_on)
    assert action.kind == "reflect" and action.reason.startswith("judge:")
    assert apply_judge(_judge_facts(run_attempts=2 + JUDGE_EXTRA), go_on).kind == "escalate"


def test_judge_stop_escalate_and_fix_environment() -> None:
    assert apply_judge(_judge_facts(), JudgeVerdict(action="stop", confidence=0.9)).kind == "stop"
    esc = JudgeVerdict(action="escalate", confidence=0.9)
    assert apply_judge(_judge_facts(), esc).kind == "escalate"
    assert apply_judge(_judge_facts(role="frontier_executor"), esc).kind == "stop"
    env = JudgeVerdict(action="fix_environment", confidence=0.9)
    assert apply_judge(_judge_facts(), env).trigger == "ENV"
    assert apply_judge(_judge_facts(env_fixes=1), env).kind == "escalate"


# ------------------------------------------------------------------ evidence and handoff


def test_evidence_table_and_handoff_history() -> None:
    prev, cur = _changed_pair()
    deltas: list[Delta] = [compare([], prev), compare([prev], cur)]
    text = evidence(
        task_title="Add slugify",
        model="DeepSeek V4.1 Flash",
        attempts=[prev, cur],
        deltas=deltas,
        run_attempts=2,
        max_attempts=2,
        elapsed_min=4,
        limit_min=30,
        cost_usd=0.03,
        budget_usd=0.15,
    )
    assert "| 2 | test |" in text and "KeyError" in text and "Attempt 2 of 2" in text

    log = FailureLog(attempts=[prev, cur], deltas=deltas)
    lines = log.lines()
    assert lines[0].startswith("1. test: 1 failing; first") and "AssertionError" in lines[0]
    rendered = render_handoff(Handoff(task={"id": "T1"}, attempt_history=lines, signatures_seen=["abc"]))
    assert "Earlier failed checks" in rendered and "abc" not in rendered
