"""ADR 0053: the agent asks the user when a request is unclear. The rules that decide whether to ask before the work,
the request built from the answer, the intake's clarity fields, the executor's ask_user tool and its one question per
task, and the transcript's answered card."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from app.agent.clarify import (
    ANSWERED,
    ASKED_ALREADY,
    LEFT_TO_YOU,
    NOT_ANSWERED,
    answered_request,
    questions_to_ask,
    with_answer,
)
from app.agent.intake import RepoScan, analysis_message, finalize
from app.agent.schemas import MAX_QUESTIONS, QUESTION_CHARS, IntakeAnalysis, IntakeResult, IntakeTriage
from app.agent.session_turn import SessionTurn
from app.agent.tools.runtime import ToolContext, ToolRuntime
from app.agent.tools.specs import EXECUTOR_ROLES, tool_names
from app.events.transcript import reduce_events
from app.events.writer import MemoryEventSink
from app.llm.client import ToolCall
from app.llm.fake import agree_with_first_look
from app.router.engine import get_router
from app.sandbox.detect import VerifyConfig

DEFAULTS = get_router().defaults
ASKS = ["Which part is slow: the orders list or the search?", "How fast should it be?"]


def unclear(**fields: Any) -> IntakeResult:
    """'make the app faster' after the code analysis: several slow paths in different modules."""
    base = {
        "type": "refactor",
        "est_files": 5,
        "cross_module": True,
        "clarity": "unclear",
        "questions": ASKS,
    }
    return IntakeResult.model_validate({**base, **fields})


def ask(
    intake: IntakeResult, *, hands_off: bool = False, clarified: bool = False, mode: str = "build"
) -> list[str]:
    return questions_to_ask(intake, DEFAULTS, hands_off=hands_off, clarified=clarified, mode=mode)


# ---------------------------------------------------------------------- before the work
def test_a_vague_request_that_is_not_small_asks() -> None:
    assert ask(unclear()) == ASKS
    assert ask(unclear(), mode="plan") == ASKS


def test_no_question_when_nobody_answers_or_it_was_answered() -> None:
    assert (
        ask(unclear(), hands_off=True) == []
    )  # auto-approve: evaluation runs, users who chose not to be asked
    assert ask(unclear(), clarified=True) == []  # once per request
    assert ask(unclear(), mode="ask") == []


def test_no_question_unless_the_intake_says_unclear_and_asks_something() -> None:
    assert ask(unclear(clarity="clear")) == []
    assert ask(unclear(clarity="assumed")) == []
    assert ask(unclear(questions=[])) == []
    assert ask(unclear(type="question")) == []


def test_a_small_task_states_its_assumption_instead() -> None:
    small = unclear(type="feature", est_files=1, cross_module=False)
    assert ask(small) == []
    assert ask(unclear(type="feature", est_files=DEFAULTS.cheap_max_files + 1, cross_module=False)) == ASKS
    assert ask(unclear(type="feature", est_files=1, cross_module=False, hard=True)) == ASKS
    assert ask(unclear(type="feature", est_files=1, cross_module=False, risk_tags=["auth"])) == ASKS


def test_the_answer_joins_the_request() -> None:
    text = answered_request("Make the app faster ", ASKS, " The orders list, under 200 ms. ")
    assert text.startswith("Make the app faster\n\n## The agent's questions\n1. Which part")
    assert "\n2. How fast should it be?\n" in text
    assert text.endswith(
        "(it may answer the questions, change the request or replace it)\nThe orders list, under 200 ms."
    )
    assert "(none kept)" in answered_request("x", [], "y")
    during = with_answer("Fix the export", "CSV or JSON?", "CSV")
    assert (
        during
        == "Fix the export\n\n## The agent asked during the work\nCSV or JSON?\n\n## The user's answer\nCSV"
    )


def test_which_messages_answer_the_open_question() -> None:
    def turn(**fields: Any) -> SimpleNamespace:
        return SimpleNamespace(**{"command": "", "payload": {}, "resume": False, "mode": "build", **fields})

    answers = SessionTurn._answers_questions
    assert answers(turn()) and answers(turn(mode="plan"))  # type: ignore[arg-type]
    assert not answers(turn(mode="ask"))  # type: ignore[arg-type]
    assert not answers(turn(command="review"))  # type: ignore[arg-type]
    assert not answers(turn(resume=True))  # type: ignore[arg-type]
    assert not answers(turn(payload={"plan_id": "p"}))  # type: ignore[arg-type]
    assert not answers(turn(payload={"retry_task_id": "t"}))  # type: ignore[arg-type]


# ---------------------------------------------------------------------- the intake's fields
def test_clarity_fields_are_lenient() -> None:
    t = IntakeTriage.model_validate({"type": "feature", "clarity": "vague", "questions": "Which page?"})
    assert t.clarity == "clear" and t.questions == ["Which page?"]
    many = IntakeTriage.model_validate(
        {"type": "feature", "clarity": "UNCLEAR", "questions": ["", "a", None, "b", "c", "d", "x" * 900]}
    )
    assert (
        many.clarity == "unclear"
        and many.questions == ["a", "b", "c"]
        and len(many.questions) == MAX_QUESTIONS
    )
    long = IntakeAnalysis.model_validate({"type": "feature", "clarity": "unclear", "questions": ["x" * 900]})
    assert len(long.questions[0]) == QUESTION_CHARS
    assert IntakeTriage(type="feature").clarity == "clear"


def test_the_analysis_decides_and_the_first_look_fills_in_questions() -> None:
    vague = IntakeTriage(type="refactor", est_files=4, clarity="unclear", questions=["Which part?"])
    alone = finalize(vague, None, text="make it faster")
    assert alone.clarity == "unclear" and alone.questions == ["Which part?"]
    clear = IntakeTriage(type="feature", clarity="clear", questions=["ignored"])
    assert finalize(clear, None, text="x").questions == []
    named = IntakeAnalysis(type="refactor", clarity="unclear", questions=["Orders list or search?"])
    assert finalize(vague, named, text="make it faster", existing=set()).questions == [
        "Orders list or search?"
    ]
    bare = IntakeAnalysis(type="refactor", clarity="unclear")
    assert finalize(vague, bare, text="make it faster", existing=set()).questions == ["Which part?"]
    settled = IntakeAnalysis(type="refactor", clarity="assumed")
    out = finalize(vague, settled, text="make it faster", existing=set())
    assert out.clarity == "assumed" and out.questions == []  # the code settled it


def _analyst_message(triage: IntakeTriage) -> str:
    return analysis_message(
        text="make it faster",
        history="",
        triage=triage,
        scan=RepoScan(terms=["faster"]),
        symbols="",
        risks={},
        languages="py",
    )


def test_the_demo_analyst_copies_the_first_look() -> None:
    vague = IntakeTriage(type="refactor", clarity="unclear", questions=["Which part?"])
    answer = agree_with_first_look(_analyst_message(vague))
    assert answer["clarity"] == "unclear" and answer["questions"] == ["Which part?"]
    plain = agree_with_first_look(_analyst_message(IntakeTriage(type="bugfix")))
    assert plain["clarity"] == "clear" and plain["questions"] == []


# ---------------------------------------------------------------------- during the work
def test_executor_roles_can_get_ask_user() -> None:
    for role in EXECUTOR_ROLES:
        assert "ask_user" not in tool_names(role)
        assert "ask_user" in tool_names(role, ask_user=True)


def _runtime(hook: Any) -> ToolRuntime:
    ctx = ToolContext(
        manager=None,  # type: ignore[arg-type]
        container=None,
        root="/workspace",
        run_id="r1",
        events=MemoryEventSink(),
        verify=VerifyConfig(),
        cancel=asyncio.Event(),
        ask_user=hook,
    )
    return ToolRuntime(ctx, tool_names("open_executor", ask_user=hook is not None))


async def test_the_tool_result_is_the_hooks_text() -> None:
    asked: list[str] = []

    async def hook(question: str) -> str:
        asked.append(question)
        return ANSWERED.format(answer="CSV")

    rt = _runtime(hook)
    [result] = await rt.execute([ToolCall("c1", "ask_user", "", {"question": "  CSV or JSON?  "})], step=1)
    assert result.status == "ok" and result.content == "The user answered: CSV" and asked == ["CSV or JSON?"]
    [missing] = await _runtime(None).execute([ToolCall("c1", "ask_user", "", {"question": "x"})], step=1)
    assert missing.status == "error" and "not available" in missing.content


class FakeGate:
    def __init__(self, replies: list[tuple[str, str]]) -> None:
        self.replies = replies
        self.asked: list[tuple[str, str | None]] = []

    async def ask(self, question: str, task_id: str | None) -> tuple[str, str]:
        self.asked.append((question, task_id))
        return self.replies.pop(0)


async def test_one_question_per_task_and_the_answer_joins_the_request() -> None:
    gate = FakeGate([("allowed", "CSV"), ("denied", ""), ("pending", "")])
    turn = SimpleNamespace(asked={}, text="Fix the export", session_id="s1", _gate=lambda: gate)
    first = SessionTurn._question_hook(turn, "t1")  # type: ignore[arg-type]
    assert await first("CSV or JSON?") == ANSWERED.format(answer="CSV")
    assert turn.text.endswith("## The agent asked during the work\nCSV or JSON?\n\n## The user's answer\nCSV")
    assert await first("And the delimiter?") == ASKED_ALREADY  # no second approval
    assert gate.asked == [("CSV or JSON?", "t1")]
    other = SessionTurn._question_hook(turn, "t2")  # type: ignore[arg-type]
    assert await other("Keep the header row?") == LEFT_TO_YOU
    third = SessionTurn._question_hook(turn, "t3")  # type: ignore[arg-type]
    assert await third("x" * 5000) == NOT_ANSWERED  # stopped while waiting
    assert len(gate.asked[-1][0]) == 1000


# ---------------------------------------------------------------------- the transcript
def test_the_card_keeps_the_answer() -> None:
    events: list[tuple[int, str, dict[str, Any]]] = [
        (
            1,
            "approval.requested",
            {
                "approval_id": "a1",
                "kind": "question",
                "payload": {"question": "CSV or JSON?", "task_id": "t1"},
                "status": "pending",
            },
        ),
        (
            2,
            "approval.decided",
            {"approval_id": "a1", "kind": "question", "payload": {"answer": "CSV"}, "status": "allowed"},
        ),
        (
            3,
            "approval.requested",
            {
                "approval_id": "a2",
                "kind": "clarify",
                "payload": {"questions": ["Which?"]},
                "status": "pending",
            },
        ),
        (4, "approval.decided", {"approval_id": "a2", "status": "expired"}),
    ]
    items = reduce_events(events).items
    assert items[0]["status"] == "allowed"
    assert items[0]["payload"] == {"question": "CSV or JSON?", "task_id": "t1", "answer": "CSV"}
    assert items[1]["status"] == "expired" and items[1]["payload"] == {"questions": ["Which?"]}
