"""ADR 0052: the logic check on a follow-up turn sees the user's earlier requests, and hears an executor's objection to
a confirmed case once per run. Live 2026-12-22: on a follow-up the checker saw only the bug report, assumed day of
week is 1-7, confirmed a test that expected `MON,*/2` to mean {1, 3, 5, 7}, and re-ran it on every attempt. Claude
Sonnet said the test contradicts the spec (0 and 7 both mean Sunday); nothing listened, and the task failed on
correct code."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from app.agent.context import render_handoff
from app.agent.handoff import MAX_FEEDBACK_CHARS, build_handoff
from app.agent.logic_check import (
    CONFIRM_MARK,
    CONTRACT_MARK,
    DISPUTE_HINT,
    HEARD_NOTE,
    OBJECTION_MARK,
    WITHDRAWN_REVIEW,
    CaseResult,
    LogicChecker,
    LogicResult,
    LogicState,
    case_signature,
    for_next_run,
    mark_set_aside,
    violation_feedback,
)
from app.agent.schemas import Contract, LogicHunt, LogicJudgement, LogicReview, LogicTest, Requirement
from app.agent.session_turn import SessionTurn
from app.registry.schema import LogicCheckSettings
from app.sandbox.detect import VerifyConfig

ROOT = "/workspace/.worktrees/01SESSION"
PYTEST = "pytest -q -rA"
DIFF = "diff --git a/cron.py b/cron.py\n--- a/cron.py\n+++ b/cron.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
SPEC = "Build cronsched. Day of week is 0-7 or SUN-SAT, where 0 and 7 both mean Sunday."
WHY = "The spec says 0 and 7 both mean Sunday, so */2 in day of week is 0, 2, 4, 6; the test expects {1, 3, 5, 7}."


class _Recorder:
    def __init__(self) -> None:
        self.stages: list[Any] = []
        self.started_n = 0

    async def started(self, *_: Any) -> None:
        self.started_n += 1

    async def record(self, task_id: str, run_id: str | None, stage: Any) -> None:
        self.stages.append(stage)


class _Checker(LogicChecker):
    """Runs no sandbox: each case gets the status scripted for its test's idea."""

    def __init__(self, outcome: dict[str, str], answers: list[Any]) -> None:
        self.recorder = _Recorder()
        self.calls: list[tuple[str, list[dict[str, Any]]]] = []
        self.answers = list(answers)
        self.runs: list[list[int]] = []
        self.ran: list[list[str]] = []  # the ideas of the tests each run had
        super().__init__(
            settings=LogicCheckSettings(mode="always", max_hunts=1),
            manager=None,  # type: ignore[arg-type]
            container=None,
            root=ROOT,
            cfg=VerifyConfig(test=[PYTEST], test_narrow=PYTEST + " {target}", languages=["python"]),
            verifier=self.recorder,  # type: ignore[arg-type]
            utility_call=self._call,
        )
        self.outcome = outcome

    async def _call(
        self, role: str, kind: str, messages: list[dict[str, Any]], **kw: Any
    ) -> tuple[None, Any]:
        self.calls.append((kind, messages))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return None, answer

    async def property_lib(self) -> str | None:
        return None

    async def _sample_test(self, diff: str) -> str:
        return ""

    async def _run_cases(
        self, tests: list[LogicTest], runner: Any, numbers: list[int] | None = None
    ) -> list[CaseResult]:
        self.runs.append(list(numbers or []))
        self.ran.append([t.idea for t in tests])
        ns = numbers or list(range(1, len(tests) + 1))
        return [
            CaseResult(
                n, t, f"tests/test_logic_check_{n}.py", "pytest -q x", self.outcome[t.idea], "E   assert"
            )
            for n, t in zip(ns, tests, strict=True)
        ]


def _case(n: int, idea: str) -> CaseResult:
    test = LogicTest(requirement="R1", idea=idea, code=f"# {idea}")
    return CaseResult(n, test, "t.py", "pytest", "failed")


def _state(*ideas: str, start: int = 1) -> LogicState:
    contract = Contract(
        requirements=[Requirement(id="R1", text="day-of-week steps")], assumptions=["DOW is 1-7"]
    )
    return LogicState(
        contract=contract, hunts=1, confirmed=[_case(start + k, i) for k, i in enumerate(ideas)]
    )


async def _check(
    checker: _Checker, state: LogicState, *, run_id: str = "run1", dispute: str = "", objector: str = ""
) -> Any:
    return await checker.check(
        task_id="t1",
        run_id=run_id,
        task_type="bugfix",
        risk_tags=[],
        request="Fix the day-of-week step bug.",
        title="Fix steps",
        description="",
        acceptance=[],
        checks="",
        diff=DIFF,
        state=state,
        deep=False,
        exclude=(),
        earlier="First request in this session:\n" + SPEC,
        dispute=dispute,
        objector=objector,
    )


def _review(*verdicts: tuple[int, str, str]) -> LogicReview:
    return LogicReview(judgements=[LogicJudgement(test=n, verdict=v, reason=r) for n, v, r in verdicts])  # type: ignore[arg-type]


async def test_an_upheld_objection_sets_the_case_aside_and_asks_for_a_review() -> None:
    checker = _Checker({"MON,*/2": "failed"}, [_review((1, "test_wrong", "The spec counts 0 as Sunday."))])
    state = _state("MON,*/2")
    sig = case_signature(state.confirmed[0].test)
    result = await _check(checker, state, dispute=WHY, objector="claude-sonnet-5-5")
    assert result.status == "passed" and result.review_reason.startswith("the logic check set aside")
    assert state.confirmed == [] and state.heard == {f"run1|{sig}"} and state.set_aside_sigs == {sig}
    # The review that replaces the case does not run on the objector's model family.
    assert result.review_avoid == ("claude-sonnet-5-5",) and state.objectors == ["claude-sonnet-5-5"]
    assert state.withdrawn == ["R1: MON,*/2 (The spec counts 0 as Sunday.)"]
    assert "set aside after the coding model's objection: R1: MON,*/2" in result.note
    assert result.review_reason == WITHDRAWN_REVIEW
    assert "# MON,*/2" in result.review_context and WHY in result.review_context
    (stage,) = checker.recorder.stages
    assert (
        stage.status == "passed"
        and "set aside 1 case(s)" in stage.excerpt
        and "now pass" not in stage.excerpt
    )
    ((kind, messages),) = checker.calls
    assert kind == "logic_confirm" and messages[1]["content"].startswith(CONFIRM_MARK)
    assert WHY in messages[1]["content"] and "0 and 7 both mean Sunday" in messages[1]["content"]


async def test_a_rejected_objection_keeps_the_case_and_says_why() -> None:
    checker = _Checker(
        {"MON,*/2": "failed"}, [_review((1, "violation", "The request asks for {1, 3, 5, 7}."))]
    )
    state = _state("MON,*/2")
    before = [case_signature(c.test) for c in state.confirmed]
    result = await _check(checker, state, dispute=WHY)
    assert result.status == "violation" and not result.review_reason
    assert "kept it: The request asks for {1, 3, 5, 7}." in result.feedback
    assert [case_signature(c.test) for c in state.confirmed] == before and state.withdrawn == []
    assert result.feedback.endswith(HEARD_NOTE) and DISPUTE_HINT not in result.feedback
    # The same run objects again: heard once per case and run, so the case simply fails again, with no model call,
    # and the feedback does not promise another look.
    again = await _check(checker, state, dispute=WHY)
    assert again.status == "violation" and len(checker.calls) == 1
    assert "kept it: The request asks for {1, 3, 5, 7}." in again.feedback and again.feedback.endswith(
        HEARD_NOTE
    )
    assert again.signature == result.signature  # the progress rules see the same failure
    # The next run (an escalation) is heard, and the checker is told why it kept the case before.
    checker.answers.append(_review((1, "test_wrong", "0 is Sunday too.")))
    third = await _check(checker, state, run_id="run2", dispute=WHY)
    assert third.status == "passed" and len(checker.calls) == 2
    text = checker.calls[-1][1][1]["content"]
    assert (
        OBJECTION_MARK in text
        and "You kept test 1 before, against an earlier objection: The request asks" in text
    )


async def test_a_case_kept_against_an_objection_goes_only_when_the_test_is_called_wrong() -> None:
    """Review finding: a rejected objection could be given again in each new run, and one "unclear" from a fresh look
    set a real violation aside."""
    checker = _Checker({"MON,*/2": "failed"}, [_review((1, "violation", "The request asks for it."))])
    state = _state("MON,*/2")
    assert (await _check(checker, state, dispute=WHY)).status == "violation"
    checker.answers.append(_review((1, "unclear", "Hard to say.")))
    second = await _check(checker, state, run_id="run2", dispute=WHY)
    assert second.status == "violation" and len(state.confirmed) == 1 and state.withdrawn == []
    sig = case_signature(state.confirmed[0].test)
    assert state.kept[sig] == ["The request asks for it.", "Hard to say."]
    assert "kept it: Hard to say." in second.feedback


async def test_a_case_the_answer_does_not_judge_was_not_heard() -> None:
    """Review finding: on a partial answer, a case the checker never judged was recorded as kept against the
    objection, so a later objection to it needed test_wrong and was told "you kept it before"."""
    checker = _Checker(
        {"A": "failed", "B": "failed"}, [_review((1, "violation", "A is right"))]
    )  # no verdict for B (case 2)
    state = _state("A", "B")
    result = await _check(checker, state, dispute=WHY)
    assert result.status == "violation" and len(state.confirmed) == 2
    sig_a = case_signature(state.confirmed[0].test)
    assert set(state.kept) == {sig_a} and state.heard == {f"run1|{sig_a}"}
    assert "could not look at your objection" in result.feedback and result.feedback.endswith(DISPUTE_HINT)
    # The same run objects again: only B, which was not looked at, goes to the checker.
    checker.answers.append(_review((2, "test_wrong", "B is wrong")))
    again = await _check(checker, state, dispute=WHY)
    text = checker.calls[-1][1][1]["content"]
    assert "## FAILED TEST 2" in text and "## FAILED TEST 1" not in text and "You kept test" not in text
    assert again.status == "violation" and [c.test.idea for c in state.confirmed] == ["A"]
    assert state.withdrawn == ["R1: B (B is wrong)"] and again.feedback.endswith(HEARD_NOTE)


def test_the_next_run_is_told_it_can_object() -> None:
    """Review finding: a kept case escalates at once, so HEARD_NOTE ("already heard in this run") reached the next
    model through the handoff, which then did not learn that its own objection would be heard."""
    case = _case(1, "MON,*/2")
    heard = violation_feedback(_state().contract, [case], {1: "The request asks for it."}, heard=True)
    nxt = for_next_run(heard)
    assert nxt.endswith(DISPUTE_HINT) and HEARD_NOTE not in nxt and "kept it: The request asks for it." in nxt
    plain = violation_feedback(_state().contract, [case])
    assert for_next_run(plain) == plain


async def test_a_new_case_in_the_same_run_can_still_be_objected_to() -> None:
    """Review finding: `heard` was kept per run, so a case a later hunt found in the same run got no look."""
    checker = _Checker(
        {"A": "failed", "B": "failed"},
        [_review((1, "violation", "A is right")), _review((2, "test_wrong", "B is wrong"))],
    )
    state = _state("A")
    assert (await _check(checker, state, dispute=WHY)).status == "violation"
    state.confirmed = [_case(2, "B")]  # a later hunt in the same run confirmed another case
    result = await _check(checker, state, dispute=WHY)
    assert result.status == "passed" and len(checker.calls) == 2 and state.withdrawn == ["R1: B (B is wrong)"]


async def test_a_hunt_cannot_bring_back_a_test_set_aside_earlier() -> None:
    checker = _Checker({"MON,*/2": "failed", "X": "passed"}, [_review((1, "test_wrong", "0 is Sunday too."))])
    state = _state("MON,*/2")
    assert (await _check(checker, state, dispute=WHY)).status == "passed"
    again = LogicTest(requirement="R1", idea="MON,*/2", code="#   MON,*/2")  # the same test, other spacing
    checker.answers.append(LogicHunt(tests=[again, LogicTest(requirement="R1", idea="X", code="# X")]))
    result = await _check(checker, state)
    assert result.status == "passed" and checker.ran[-1] == ["X"]
    assert result.review_reason == WITHDRAWN_REVIEW  # the case set aside still needs its review
    checker.answers.append(LogicHunt(tests=[again]))
    only = await _check(checker, state)
    assert only.status == "insufficient" and "only tests it had set aside" in only.review_reason
    assert "# MON,*/2" in only.review_context


def test_a_check_that_did_not_run_still_asks_for_the_review_after_a_set_aside() -> None:
    """Review finding: an error or an empty diff in a later round gave a bare "skipped", with no review."""
    state = _state()
    assert mark_set_aside(LogicResult("skipped"), state).review_reason == ""
    state.set_aside, state.withdrawn, state.objectors = (
        ["- R1: A. The checker's reason: x"],
        ["R1: A (x)"],
        ["m1"],
    )
    skipped = mark_set_aside(LogicResult("skipped"), state)
    assert skipped.review_reason == WITHDRAWN_REVIEW and skipped.review_avoid == ("m1",)
    assert "R1: A" in skipped.review_context and "R1: A (x)" in skipped.note
    assert mark_set_aside(skipped, state).note.count("R1: A (x)") == 1  # idempotent
    violation = mark_set_aside(LogicResult("violation"), state)
    assert violation.review_reason == "" and violation.review_context == ""


async def test_no_objection_or_no_answer_keeps_the_case_without_a_second_look() -> None:
    checker = _Checker({"MON,*/2": "failed"}, [])
    state = _state("MON,*/2")
    assert (await _check(checker, state)).status == "violation" and checker.calls == []
    assert (await _check(checker, state, dispute="   ")).status == "violation" and checker.calls == []
    failing = _Checker({"MON,*/2": "failed"}, [RuntimeError("checker down")])
    state = _state("MON,*/2")
    result = await _check(failing, state, dispute=WHY)
    # No answer is not a look at the objection: the run can give it again, and the feedback says so.
    assert result.status == "violation" and len(state.confirmed) == 1 and state.heard == set()
    assert "could not look at your objection" in result.feedback and "kept it" not in result.feedback
    failing.answers.append(_review((1, "test_wrong", "0 is Sunday too.")))
    assert (await _check(failing, state, dispute=WHY)).status == "passed"


async def test_only_the_cases_the_checker_no_longer_stands_by_are_set_aside() -> None:
    checker = _Checker(
        {"MON,*/2": "failed", "1/2 reaches Sunday": "failed"},
        [_review((1, "unclear", "The spec allows both."), (2, "violation", "1/2 must include 7."))],
    )
    state = _state("MON,*/2", "1/2 reaches Sunday")
    result = await _check(checker, state, dispute=WHY)
    assert result.status == "violation" and "kept it: 1/2 must include 7." in result.feedback
    assert [c.test.idea for c in state.confirmed] == ["1/2 reaches Sunday"]
    assert state.withdrawn == ["R1: MON,*/2 (The spec allows both.)"]
    assert "Case: 1/2 reaches Sunday" in result.feedback and "Case: MON,*/2" not in result.feedback


async def test_cases_that_pass_now_need_no_objection() -> None:
    checker = _Checker({"MON,*/2": "passed"}, [])
    result = await _check(checker, _state("MON,*/2"), dispute=WHY)
    assert result.status == "passed" and not result.review_reason and checker.calls == []
    assert "now pass" in checker.recorder.stages[0].excerpt


async def test_the_contract_is_written_with_the_earlier_requests() -> None:
    checker = _Checker({}, [Contract(testable=False)])
    state = LogicState()
    assert (await _check(checker, state)).status == "skipped"
    ((kind, messages),) = checker.calls
    text = messages[1]["content"]
    assert kind == "logic_contract" and text.startswith(CONTRACT_MARK)
    assert "## EARLIER REQUESTS IN THIS SESSION" in text and SPEC in text


async def test_a_set_aside_case_keeps_the_review_in_every_later_round() -> None:
    """Review finding (high): A set aside, B kept; the executor then fixes B. The round where B passes must still ask
    for the review, or a case talked away is never looked at again."""
    checker = _Checker(
        {"A": "failed", "B": "failed"},
        [_review((1, "test_wrong", "A is wrong"), (2, "violation", "B is right"))],
    )
    state = _state("A", "B")
    first = await _check(checker, state, dispute=WHY)
    assert first.status == "violation" and [c.test.idea for c in state.confirmed] == ["B"]
    checker.outcome["B"] = "passed"
    second = await _check(checker, state)  # B fixed, no objection
    assert second.status == "passed" and second.review_reason == WITHDRAWN_REVIEW
    assert "# A" in second.review_context and "A is wrong" in second.review_context
    assert "set aside after the coding model's objection: R1: A (A is wrong)" in second.note
    # The kept case kept its number (2) in the re-run, so the progress rules compare the same names.
    assert checker.runs == [[1, 2], [2]]


async def test_a_new_hunt_after_a_set_aside_case_is_told_not_to_write_it_again() -> None:
    checker = _Checker({"MON,*/2": "failed"}, [_review((1, "test_wrong", "0 is Sunday too."))])
    state = _state("MON,*/2")
    assert (await _check(checker, state, dispute=WHY)).status == "passed"
    # A later round (after a blocking review, say) with no confirmed case left hunts again.
    checker.answers.append(LogicHunt(tests=[]))
    result = await _check(checker, state)
    # Its own reason for a review stays; the reviewer still gets the case set aside.
    assert result.status == "insufficient" and "wrote no tests" in result.review_reason
    assert "# MON,*/2" in result.review_context
    kind, messages = checker.calls[-1]
    assert kind == "logic_hunt" and "## TESTS SET ASIDE EARLIER" in messages[1]["content"]
    assert "# MON,*/2" in messages[1]["content"] and "0 is Sunday too." in messages[1]["content"]


# ---------------------------------------------------------------------- loading the earlier requests
class _Db:
    """Answers the two queries of SessionTurn._earlier_requests from a list of messages, oldest first."""

    def __init__(self, msgs: list[Any]) -> None:
        self.msgs = msgs

    async def execute(self, stmt: Any) -> Any:
        rows = list(reversed(self.msgs)) if "DESC" in str(stmt) else list(self.msgs)
        return SimpleNamespace(scalars=lambda: rows[: stmt._limit])


def _msgs(*contents: dict[str, Any]) -> list[Any]:
    base = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
    return [
        SimpleNamespace(id=f"m{i:03d}", created_at=base + timedelta(minutes=i), content=c)
        for i, c in enumerate(contents)
    ]


async def _earlier(msgs: list[Any]) -> str:
    turn = SimpleNamespace(session_id="s1")
    return await SessionTurn._earlier_requests(turn, _Db(msgs), datetime(2027, 1, 1, tzinfo=UTC))  # type: ignore[arg-type]


async def test_earlier_requests_are_the_users_own_requests() -> None:
    assert await _earlier([]) == ""
    text = await _earlier(
        _msgs(
            {"text": "", "command": "test"},  # a slash command first: not the spec
            {"text": SPEC, "mode": "build"},
            {"text": "could add() round results?", "mode": "ask"},  # a question, answered then
            {"text": "Fix the day-of-week step bug.", "mode": "build"},
        )
    )
    assert text.startswith("First request in this session:\n" + SPEC)
    assert text.endswith("Later request:\nFix the day-of-week step bug.")
    assert "round results" not in text and "not shown" not in text
    assert (
        await _earlier(_msgs({"text": "/review", "command": "review"}, {"text": "why?", "mode": "ask"})) == ""
    )


async def test_a_long_session_keeps_the_first_request_and_marks_the_gap() -> None:
    msgs = _msgs({"text": SPEC}, *({"text": f"follow-up {i}"} for i in range(1, 31)))
    text = await _earlier(msgs)
    assert text.startswith("First request in this session:\n" + SPEC)
    assert "[Some earlier requests are not shown here.]" in text
    assert text.endswith("follow-up 30") and "follow-up 11" in text and "follow-up 10\n" not in text


def test_the_handoff_carries_the_logic_checks_feedback() -> None:
    feedback = "The logic check found a case ... " + DISPUTE_HINT
    h = build_handoff(
        task={"id": "t1", "title": "Fix"},
        plan_excerpt="",
        diff="",
        stage="logic",
        failing_tests=["logic R1 #1: MON,*/2"],
        excerpt="E   assert",
        signatures=["abc"],
        approaches=[],
        trigger="E2",
        from_model="gemini-3.5-flash-lite",
        feedback=feedback,
    )
    text = render_handoff(h)
    assert "What the check said:\n" + feedback in text and "`dispute`" in text
    plain = build_handoff(
        task={"id": "t1"},
        plan_excerpt="",
        diff="",
        stage="test",
        failing_tests=[],
        excerpt="x",
        signatures=[],
        approaches=[],
        trigger="E2",
        from_model="m",
    )
    assert "What the check said" not in render_handoff(plain)


def test_a_long_feedback_keeps_its_end_in_the_handoff() -> None:
    """Review finding: a head-only cut lost the end of the feedback: why the tests were kept and how to object."""
    feedback = "Case 1\n" + "x" * 12000 + "\nkept it: the request asks for it.\n" + DISPUTE_HINT
    h = build_handoff(
        task={"id": "t1"},
        plan_excerpt="",
        diff="",
        stage="logic",
        failing_tests=[],
        excerpt="x",
        signatures=[],
        approaches=[],
        trigger="E2",
        from_model="m",
        feedback=feedback,
    )
    assert h.last_verification is not None
    kept = h.last_verification.feedback
    assert len(kept) == MAX_FEEDBACK_CHARS and kept.startswith("Case 1") and "[...]" in kept
    assert kept.endswith(DISPUTE_HINT) and "kept it: the request asks for it." in kept
