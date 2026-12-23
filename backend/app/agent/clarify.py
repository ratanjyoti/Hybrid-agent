"""Questions to the user (ADR 0053): before the work when the request is unclear, and the executor's `ask_user`.

Before the work, rules decide (`questions_to_ask`). The agent asks only when all of these hold: someone is there to
answer, the request is not already an answer, the mode is build or plan, the intake says unclear and gives questions,
and the task is not small (ADR 0028's test). The turn then stores an approval of kind `clarify` and stops. The user's
next build or plan message is the answer, and `answered_request` turns it into the request the work runs on.

During the work, the executor's `ask_user` waits for an approval of kind `question` (`ApprovalGate.ask`). The model may
ask once per task.
"""

from __future__ import annotations

from app.agent.schemas import IntakeResult
from app.registry.schema import RoutingDefaults
from app.router.engine import TaskFeatures, small_task

CLARIFY_KIND = "clarify"  # before the work: answered by the user's next build or plan message
QUESTION_KIND = "question"  # during the work: answered through POST /approvals/{id} with `answer`
QUESTIONS_PER_TASK = 1
QUESTION_CHARS = 1000
ANSWER_CHARS = 4000
CLARIFY_REASON = "The agent has a question about your request"
QUESTION_REASON = "The agent has a question"

# The texts the executor's ask_user returns as its tool result.
ANSWERED = "The user answered: {answer}"
LEFT_TO_YOU = (
    "The user chose not to answer. Decide yourself, and say what you assumed in finish(summary=...)."
)
NOT_ANSWERED = "The user did not answer: the session was stopped."
ASKED_ALREADY = (
    "You already asked the user a question in this task. Decide yourself, and say what you assumed in "
    "finish(summary=...)."
)


def questions_to_ask(
    intake: IntakeResult, defaults: RoutingDefaults, *, hands_off: bool, clarified: bool, mode: str
) -> list[str]:
    """The questions to ask before any work, or [] to go ahead.

    `hands_off`: nobody is there to answer (the session auto-approves plans: evaluation runs, and users who chose not
    to be asked). `clarified`: the request already holds the user's answers (ask once per request)."""
    if hands_off or clarified or mode not in {"build", "plan"}:
        return []
    if intake.type == "question" or intake.clarity != "unclear" or not intake.questions:
        return []
    features = TaskFeatures(
        type=intake.type,
        risk_tags=list(intake.risk_tags),
        hard=intake.hard,
        est_files=intake.est_files,
        cross_module=intake.cross_module,
    )
    if small_task(features, defaults):
        return []  # cheap to redo: the agent decides and says what it assumed
    return list(intake.questions)


def answered_request(request: str, questions: list[str], answer: str) -> str:
    """The request the work runs on once the user answered: the request, the questions and the answer.

    From then on it is the user's request: the logic check and the review take the answer as the user's own words."""
    asked = "\n".join(f"{i}. {q}" for i, q in enumerate(questions, start=1))
    return (
        f"{request.strip()}\n\n## The agent's questions\n{asked or '(none kept)'}\n\n"
        "## The user's answer (it may answer the questions, change the request or replace it)\n"
        f"{answer.strip()}"
    )


def with_answer(request: str, question: str, answer: str) -> str:
    """The turn's request after the user answered the executor's question during the work."""
    return (
        f"{request.rstrip()}\n\n## The agent asked during the work\n{question.strip()}\n\n"
        f"## The user's answer\n{answer.strip()}"
    )
