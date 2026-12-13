"""M7 unit tests: every escalation trigger (plan 5.4), error signatures (5.10), review triggers (E8), the handoff
builder (5.8), plan cleaning and ordering, acceptance commands and the verifier report."""

from __future__ import annotations

import pytest

from app.agent.escalation import (
    ESCALATE_TO,
    TaskHistory,
    after_check_failure,
    escalate,
    trigger_for,
)
from app.agent.handoff import MAX_DIFF_LINES, build_handoff, diff_stats, parse_bullets, run_log, trim_diff
from app.agent.loop import OutcomeKind
from app.agent.plans import clean_tasks, order_tasks
from app.agent.review import blocking, review_feedback, review_reason
from app.agent.schemas import PlanTask, ReviewIssue, ReviewResult
from app.agent.signature import error_signature, first_app_frame, normalise, top_exception
from app.agent.verifier import StageResult, VerificationReport, acceptance_commands
from app.router.engine import RouteDecision, TaskFeatures, get_router
from app.sandbox.detect import VerifyConfig


# ---------------------------------------------------------------------- escalation triggers
def test_e1_reflect_on_a_new_signature_with_attempts_left() -> None:
    a = after_check_failure("sig-a", set(), attempts=1, max_attempts=2, role="open_executor")
    assert (a.kind, a.trigger, a.role) == ("reflect", "E1", "open_executor")


def test_e2_same_signature_twice_escalates() -> None:
    a = after_check_failure("sig-a", {"sig-a"}, attempts=1, max_attempts=2, role="open_executor")
    assert (a.kind, a.trigger, a.role) == ("escalate", "E2", ESCALATE_TO)
    assert "same error twice" in a.reason


def test_e2_attempts_used_up_escalates() -> None:
    a = after_check_failure("sig-b", {"sig-a"}, attempts=2, max_attempts=2, role="small")
    assert (a.kind, a.trigger, a.role) == ("escalate", "E2", ESCALATE_TO)


def test_e2_on_the_frontier_executor_stops() -> None:
    a = after_check_failure("sig-a", {"sig-a"}, attempts=1, max_attempts=2, role="frontier_executor")
    assert (a.kind, a.trigger) == ("stop", "E2")


@pytest.mark.parametrize("role", ["frontier_executor", "devops_executor", "rescue"])
def test_escalated_roles_stop_instead_of_escalating_again(role: str) -> None:
    for trig in ("E2", "E4", "E5", "E6"):
        assert escalate(trig, role, TaskHistory()).kind == "stop"


def test_e3_replans_once_then_stops() -> None:
    first = escalate("E3", "open_executor", TaskHistory())
    assert (first.kind, first.role) == ("replan", "planner")
    again = escalate("E3", "frontier_executor", TaskHistory(replans=1))
    assert again.kind == "stop" and "replanned" in again.reason


@pytest.mark.parametrize(
    ("kind", "trigger"),
    [
        (OutcomeKind.LOOP, "E4"),
        (OutcomeKind.BUDGET, "E5"),
        (OutcomeKind.CONTEXT, "E6"),
        (OutcomeKind.TOOL_ERRORS, "E7"),
    ],
)
def test_outcome_triggers(kind: OutcomeKind, trigger: str) -> None:
    assert trigger_for(kind) == trigger


@pytest.mark.parametrize(
    "kind", [OutcomeKind.FINISHED, OutcomeKind.BLOCKED, OutcomeKind.CANCELLED, OutcomeKind.ERROR]
)
def test_other_outcomes_have_no_trigger(kind: OutcomeKind) -> None:
    assert trigger_for(kind) is None


@pytest.mark.parametrize("trigger", ["E4", "E5", "E6"])
def test_e4_e5_e6_escalate_open_runs(trigger: str) -> None:
    a = escalate(trigger, "open_executor", TaskHistory())
    assert (a.kind, a.trigger, a.role) == ("escalate", trigger, ESCALATE_TO)


def test_e5_frontier_over_budget_stops() -> None:
    assert escalate("E5", "frontier_executor", TaskHistory()).kind == "stop"


def test_e7_switches_once_in_the_same_role_then_escalates() -> None:
    first = escalate("E7", "open_executor", TaskHistory())
    assert (first.kind, first.role) == ("switch", "open_executor")
    second = escalate("E7", "open_executor", TaskHistory(switches=1))
    assert (second.kind, second.role) == ("escalate", ESCALATE_TO)
    on_frontier = escalate("E7", "frontier_executor", TaskHistory(switches=1))
    assert on_frontier.kind == "stop"


def test_e8_blocking_review_counts_as_a_check_failure() -> None:
    a = after_check_failure("rev", set(), attempts=1, max_attempts=2, role="open_executor", review=True)
    assert (a.kind, a.trigger) == ("reflect", "E8")
    b = after_check_failure("rev", {"rev"}, attempts=2, max_attempts=2, role="open_executor", review=True)
    assert (b.kind, b.trigger) == ("escalate", "E2")


# ---------------------------------------------------------------------- review (E8)
def _reason(**kw: object) -> str | None:
    args: dict[str, object] = {
        "required": False,
        "risk_tags": [],
        "diff_lines": 10,
        "task_id": "01TASK",
        "sample_rate": 0.0,
        "lines_over": 400,
    }
    args.update(kw)
    return review_reason(**args)  # type: ignore[arg-type]


def test_review_triggers() -> None:
    assert _reason() is None
    assert _reason(required=True) == "the routing rule requires a review"
    assert _reason(risk_tags=["auth"]) == "risk: auth"
    assert _reason(risk_tags=["data_deletion"]) == "risk: data_deletion"
    assert _reason(diff_lines=401) == "large diff (401 lines)"
    assert _reason(sample_rate=1.0) == "sampled for quality control"
    assert _reason(required=True, diff_lines=0) is None  # nothing to review


def test_review_sampling_is_deterministic_per_task() -> None:
    picks = [_reason(task_id=f"T{i}", sample_rate=0.1) is not None for i in range(400)]
    assert picks == [_reason(task_id=f"T{i}", sample_rate=0.1) is not None for i in range(400)]
    assert 15 <= sum(picks) <= 70  # about 10 %


def test_blocking_review_and_feedback() -> None:
    ok = ReviewResult(verdict="approve", issues=[ReviewIssue(severity="minor", message="nit")])
    assert not blocking(ok)
    bad = ReviewResult(
        verdict="approve",
        issues=[ReviewIssue(severity="blocker", file="a.py", line=3, message="SQL injection")],
    )
    assert blocking(bad)
    assert blocking(ReviewResult(verdict="request_changes"))
    assert "[blocker] a.py:3: SQL injection" in review_feedback(bad)


# ---------------------------------------------------------------------- error signatures
PY_FAIL = """Traceback (most recent call last):
  File "/usr/local/lib/python3.15/unittest/case.py", line 58, in testPartExecutor
  File "/workspace/wt/01ABC/tests/test_calc.py", line 8, in test_add
    self.assertEqual(add(2, 3), 5)
AssertionError: -1 != 5
Ran 2 tests in 0.004s at 12:31:14
"""


def test_signature_ignores_line_numbers_times_and_paths() -> None:
    other = PY_FAIL.replace("line 8", "line 19").replace("0.004s", "0.010s").replace("12:31:14", "09:00:01")
    other = other.replace("/workspace/wt/01ABC/", "/workspace/wt/01XYZ/")
    assert error_signature("test", ["tests.test_calc.test_add"], PY_FAIL) == error_signature(
        "test", ["tests.test_calc.test_add"], other
    )


def test_signature_changes_with_tests_exception_or_stage() -> None:
    base = error_signature("test", ["a"], PY_FAIL)
    assert base != error_signature("test", ["b"], PY_FAIL)
    assert base != error_signature("lint", ["a"], PY_FAIL)
    assert base != error_signature("test", ["a"], PY_FAIL.replace("AssertionError", "TypeError"))
    assert error_signature("test", ["b", "a"], PY_FAIL) == error_signature("test", ["a", "b"], PY_FAIL)


def test_signature_parts() -> None:
    assert top_exception(PY_FAIL) == "AssertionError"
    assert first_app_frame(PY_FAIL) == "tests/test_calc.py::test_add"
    js = "TypeError: x is undefined\n    at render (src/app.tsx:12:5)\n    at node_modules/react/index.js:1:1"
    assert top_exception(js) == "TypeError" and first_app_frame(js) == "src/app.tsx::render"
    assert "<hex>" in normalise("at 0x7f3a2b") and "<tmp>" in normalise("/tmp/pytest-12/x")


def test_signature_without_structure_uses_the_output_tail() -> None:
    a = error_signature("lint", [], "app.py:3:1: E501 line too long (130 > 100)")
    b = error_signature("lint", [], "app.py:9:1: E501 line too long (130 > 100)")
    c = error_signature("lint", [], "app.py:3:1: F401 unused import")
    assert a == b and a != c


# ---------------------------------------------------------------------- handoff
DIFF = """diff --git a/calc.py b/calc.py
--- a/calc.py
+++ b/calc.py
@@ -1,2 +1,2 @@
 def add(a, b):
-    return a - b
+    return a + b
diff --git a/docs/usage.md b/docs/usage.md
--- /dev/null
+++ b/docs/usage.md
@@ -0,0 +1,2 @@
+# Usage
+add(2, 3)
"""


def test_diff_stats_and_trim() -> None:
    stats = diff_stats(DIFF)
    assert [(s.path, s.additions, s.deletions) for s in stats] == [("calc.py", 1, 1), ("docs/usage.md", 2, 0)]
    assert trim_diff(DIFF) == DIFF
    assert trim_diff("+x\n" * (MAX_DIFF_LINES + 1)) == ""


def test_build_handoff() -> None:
    h = build_handoff(
        task={"id": "t1", "title": "Fix add"},
        plan_excerpt="# Plan",
        diff=DIFF,
        stage="test",
        failing_tests=["test_add"],
        excerpt="x" * 5000,
        signatures=["s1"],
        approaches=["Tried nothing"],
        trigger="E2",
        from_model="fake-open",
    )
    assert h.trigger == "E2" and h.from_model == "fake-open" and h.signatures_seen == ["s1"]
    assert h.last_verification is not None and len(h.last_verification.excerpt) == 3000
    assert [f.path for f in h.files_touched] == ["calc.py", "docs/usage.md"]
    assert build_handoff(
        task={}, plan_excerpt="", diff="", stage=None, failing_tests=[], excerpt="", signatures=[],
        approaches=[], trigger="E4", from_model="m",
    ).last_verification is None  # fmt: skip


def test_run_log_and_bullets() -> None:
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "ctx"},
        {"role": "user", "content": "task"},
        {
            "role": "assistant",
            "content": "Reading",
            "tool_calls": [{"function": {"name": "read_file", "arguments": '{"path": "a.py"}'}}],
        },
        {"role": "tool", "content": "1: x = 1"},
    ]
    log = run_log(messages)
    assert "TOOL CALL read_file" in log and "TOOL RESULT: 1: x = 1" in log and "task" not in log
    assert parse_bullets("Intro\n- one\n* two\n1. three\n- 4\n- 5\n- 6") == ["one", "two", "three", "4", "5"]


# ---------------------------------------------------------------------- plans
def test_clean_tasks_fixes_ids_and_dependencies() -> None:
    tasks = [
        PlanTask(id="t1", title="a"),
        PlanTask(id="t1", title="b", depends_on=["t1", "zz"]),
        PlanTask(id="t3", title="c", depends_on=["t3", "t1"]),
    ]
    out = clean_tasks(tasks)
    assert [t.id for t in out] == ["t1", "t2", "t3"]
    assert out[1].depends_on == ["t1"] and out[2].depends_on == ["t1"]


def test_order_tasks_respects_dependencies_and_survives_cycles() -> None:
    items = [("t1", ["t2"]), ("t2", []), ("t3", ["t1"])]
    order = order_tasks(items, key=lambda t: t[0], deps=lambda t: t[1])
    assert [k for k, _ in order] == ["t2", "t1", "t3"]
    cyc = [("a", ["b"]), ("b", ["a"])]
    assert [k for k, _ in order_tasks(cyc, key=lambda t: t[0], deps=lambda t: t[1])] == ["a", "b"]


# ---------------------------------------------------------------------- verifier helpers
def test_acceptance_commands() -> None:
    cfg = VerifyConfig(test_narrow="pytest -q {target}")
    acc = [
        {"kind": "command", "value": "test -f x"},
        {"kind": "test", "value": "tests/test_a.py::test_b"},
        "echo ok",
        {"kind": "command", "value": " "},
    ]
    assert acceptance_commands(acc, cfg) == ["test -f x", "pytest -q tests/test_a.py::test_b", "echo ok"]
    assert acceptance_commands([{"kind": "test", "value": "t"}], VerifyConfig()) == []


def test_acceptance_test_items_written_as_whole_commands_are_not_wrapped_twice() -> None:
    cfg = VerifyConfig(test_narrow="python -m unittest -q {target}")
    acc = [
        {"kind": "test", "value": "python -m unittest -q tests.test_core.WordCountTest.test_empty_text"},
        {"kind": "test", "value": "python3 -m pytest -q tests/test_a.py"},
        {"kind": "test", "value": "tests.test_core.SlugifyTest"},
    ]
    assert acceptance_commands(acc, cfg) == [
        "python -m unittest -q tests.test_core.WordCountTest.test_empty_text",
        "python3 -m pytest -q tests/test_a.py",
        "python -m unittest -q tests.test_core.SlugifyTest",
    ]


def test_verification_report() -> None:
    passed = VerificationReport(
        [StageResult("lint", "passed"), StageResult("test", "passed", tests={"passed": 2})]
    )
    assert passed.passed and passed.feedback() == "" and passed.tests == {"passed": 2}
    failed = VerificationReport(
        [StageResult("lint", "passed"), StageResult("test", "failed", "pytest", "E   boom", ["t::a"], "sig")]
    )
    assert not failed.passed and failed.signature == "sig"
    text = failed.feedback()
    assert "test stage" in text and "Failing tests: t::a" in text and "boom" in text


def test_hard_tasks_get_the_advisor_and_the_open_executor() -> None:
    # ADR 0013 (F2): R5 hard work: a frontier advisor plans, the open executor works, a frontier review checks.
    d = get_router().route(TaskFeatures(type="feature", hard=True))
    assert (d.rule_id, d.role, d.mode, d.review) == (
        "R5-hard",
        "open_executor",
        "advise_then_open",
        "required",
    )
    assert d.budget == get_router().budget_for("open_executor")
    # frontier_only keeps the frontier executor.
    d = get_router().route(TaskFeatures(type="feature", hard=True, policy="frontier_only"))
    assert (d.role, d.mode) == ("frontier_executor", "execute")


async def test_an_auto_session_under_a_frontier_only_profile_routes_frontier_only() -> None:
    """An evaluation item (or the Models page default) pins frontier_only while the session policy stays `auto`. The
    router used to see only `auto`: R9 sent the task to the open executor on $0.15, R5 to advise_then_open."""
    from types import SimpleNamespace

    from app.agent.orchestrator import TaskRunner
    from app.core.settings import Settings
    from app.registry.registry import Registry, get_registry

    registry = Registry(file=get_registry().file, settings=Settings(LLM_MODE="live"), env={})  # type: ignore[call-arg]
    turn = SimpleNamespace(mode="build", policy="auto", profile=None, settings={})
    runner = SimpleNamespace(turn=turn, deps=SimpleNamespace(client=SimpleNamespace(registry=registry)))

    async def route(profile: str, hard: bool) -> RouteDecision:
        runner.deps.client.registry = registry.with_profile(profile)
        task = SimpleNamespace(type="feature", risk_tags=[], hard=hard, est_files=1, cross_module=False)
        return get_router().route(await TaskRunner.route_features(runner, task))  # type: ignore[arg-type]

    frontier = get_router().defaults.frontier_budget
    d = await route("frontier_only", hard=False)
    assert (d.rule_id, d.role, d.budget) == ("R9-default", "frontier_executor", frontier)
    d = await route("frontier_only", hard=True)
    assert (d.rule_id, d.role, d.mode, d.budget) == ("R5-hard", "frontier_executor", "execute", frontier)
    d = await route("hybrid", hard=False)  # the hybrid profile is unchanged
    assert (d.role, d.budget.max_usd) == ("open_executor", get_router().defaults.open_budget.max_usd)
