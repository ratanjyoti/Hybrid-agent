"""Escalation decisions (plan 5.4). Pure logic: the orchestrator gathers the facts, this module says what to do.

| ID | Trigger | Action |
| E1 | verifier failed, new signature, attempts left | reflect: same run, append the verifier output |
| E2 | same signature twice, or attempts used up | escalate: new run on frontier_executor with a handoff |
| E3 | finish(blocked, plan_conflict) or review verdict plan_conflict | replan this task (once), then route again |
| E4 | loop detector | escalate |
| E5 | run step or cost budget | escalate once; a frontier run over budget stops |
| E6 | context too large after one compaction | escalate (frontier models have the largest windows) |
| E7 | tool-call parse errors | switch endpoint or model in the same tier (once), then escalate |
| E8 | risky, large or sampled diff | mandatory review; blocking issues count as a verifier failure |
| E9 | no open model is reachable when the task starts | the cheap executor (small task) or the frontier executor |
| Stop | a frontier run failed, or a budget is reached | task failed; offer Retry with the rescue model / Skip / Stop |

"Frontier" here means the role, not the tier: under the `open_only` profile `frontier_executor` is bound to an open
model, and escalating again from there would never end.

After a failed verifier ladder, `assess` (ADR 0012) replaces the plain "same signature twice" test of E1/E2 with three
stages: (1) rules on the environment, progress and error similarity decide the clear cases; (2) a small judge model is
asked only when the evidence is unclear; (3) `apply_judge` checks the judge's advice against the same limits.

ADR 0028 puts a cheap paid executor (Claude Haiku in the hybrid profile) between the open and the frontier executor
for small tasks: free open models first, then the cheap model, and the frontier model only when the cheap one fails
too (`cheaper_first`, `when_no_model`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from app.agent.envcheck import fix_message
from app.agent.loop import OutcomeKind

if TYPE_CHECKING:
    from app.agent.progress import Attempt, Delta
    from app.agent.schemas import JudgeVerdict

ESCALATED_ROLES = frozenset({"frontier_executor", "devops_executor", "rescue"})
ESCALATE_TO = "frontier_executor"
CHEAP_ROLE = "cheap_executor"  # ADR 0028: between the open and the frontier executor, for small tasks
MAX_REPLANS = 1
MAX_SWITCHES = 1

# ADR 0012 limits (starting values; the evaluation harness tunes them).
PROGRESS_BONUS = 2  # extra checks a run gets while it keeps making progress (beyond budget.max_attempts)
JUDGE_EXTRA = 1  # extra checks the judge may grant when the rules are unsure
MAX_TASK_FAILURES = 8  # failed check rounds per task, all runs together; then the task stops
TASK_TIME_LIMIT_S = 30 * 60  # wall-clock limit per task
MAX_ENV_FIXES = 1  # guided retries for a fixable environment problem
MAX_JUDGE_CALLS = 2  # judge calls per task
MIN_JUDGE_CONFIDENCE = 0.5  # less sure advice is ignored (the rules' fallback applies)
LOOSE_REPEATS = 3  # the same kind of error (stage, family, file) this many times means the model is stuck

ActionKind = Literal[
    "reflect", "escalate", "switch", "replan", "stop", "rescue", "judge", "restart", "advise"
]

# ADR 0013: cheaper steps before a whole frontier run (each at most once per task).
MAX_RESTARTS = 1
RESTART_TRIGGERS = frozenset(
    {"E4", "E5", "E6"}
)  # a loop, a budget or a full context is no proof of a weak model

OUTCOME_TRIGGER: dict[OutcomeKind, str] = {
    OutcomeKind.LOOP: "E4",
    OutcomeKind.BUDGET: "E5",
    OutcomeKind.CONTEXT: "E6",
    OutcomeKind.TOOL_ERRORS: "E7",
}

TRIGGER_TEXT = {
    "E1": "the checks failed with a new error",
    "E2": "the checks failed again with the same error",
    "E3": "the task conflicts with the plan",
    "E4": "the run was going in circles",
    "E5": "the run used up its step or cost budget",
    "E6": "the context grew too large",
    "E7": "the model could not be used (tool calls it sent could not be parsed, or it was not reachable)",
    "E8": "the review found blocking issues",
    "E9": "no open model is reachable (rate limits or outages)",
    "ENV": "the sandbox environment has a problem",
}


@dataclass(frozen=True)
class Action:
    kind: ActionKind
    trigger: str
    role: str | None = None
    reason: str = ""
    feedback: str = ""  # for reflect: a message to send instead of the plain check output


@dataclass
class TaskHistory:
    """What already happened to this task (from its runs and escalations)."""

    replans: int = 0
    switches: int = 0
    roles: list[str] = field(default_factory=list)
    restarts: int = 0  # ADR 0013: fresh restarts on the same model (E4, E5, E6)
    advised: bool = False  # ADR 0013: the advisor already wrote a fix plan for this task
    cheap_tried: bool = (
        False  # ADR 0028: the task already went to the cheap executor (or found it unavailable)
    )


def trigger_for(kind: OutcomeKind) -> str | None:
    return OUTCOME_TRIGGER.get(kind)


def after_check_failure(
    signature: str,
    seen: set[str],
    attempts: int,
    max_attempts: int,
    role: str,
    *,
    review: bool = False,
) -> Action:
    """E1 or E2 after a failed verifier ladder (or a blocking review, E8). `attempts` counts this run's checks."""
    trigger = "E8" if review else "E1"
    if signature not in seen and attempts < max_attempts:
        return Action("reflect", trigger, role, TRIGGER_TEXT[trigger])
    why = "same error twice" if signature in seen else f"{attempts} attempts used"
    return escalate("E2", role, TaskHistory(), detail=why)


@dataclass(frozen=True)
class FailureFacts:
    """Everything `assess` needs about a failed check. Gathered by the orchestrator; no I/O here."""

    attempt: Attempt
    delta: Delta
    earlier: list[Attempt]  # earlier failed attempts of the task, all runs, oldest first
    run_attempts: int  # checks in this run, this one included
    max_attempts: int
    role: str
    elapsed_s: float
    env_fixes: int = 0
    judge_calls: int = 0

    @property
    def task_failures(self) -> int:
        return len(self.earlier) + 1

    @property
    def top(self) -> bool:
        """No stronger role is left: escalating from here stops the task."""
        return self.role in ESCALATED_ROLES


def _reflect(reason: str, role: str, *, trigger: str = "E1", feedback: str = "") -> Action:
    return Action("reflect", trigger, role, reason, feedback)


def _up(f: FailureFacts, detail: str, *, retry_on_top: bool = True) -> Action:
    """Escalate; on the top role use a remaining attempt first (when allowed), then stop."""
    if f.top and retry_on_top and f.run_attempts < f.max_attempts:
        return _reflect(TRIGGER_TEXT["E1"] + f" ({detail})", f.role)
    return escalate("E2", f.role, TaskHistory(), detail=detail)


def assess(f: FailureFacts) -> Action:
    """Stage 1 of ADR 0012: the rules. Returns reflect, escalate, stop, or `judge` when the evidence is unclear."""
    a, d = f.attempt, f.delta
    # Hard limits first: they hold whatever the evidence says.
    limit = None
    if f.task_failures >= MAX_TASK_FAILURES:
        limit = f"{f.task_failures} failed checks for this task"
    elif f.elapsed_s >= TASK_TIME_LIMIT_S:
        limit = f"the task ran for {int(f.elapsed_s // 60)} minutes"
    if limit is not None:
        if f.top:
            return Action("stop", "E2", None, limit)
        return escalate("E2", f.role, TaskHistory(), detail=limit)

    # The environment: a stronger model cannot fix a sandbox without network or disk.
    if a.env is not None:
        if not a.env.fixable:
            return Action(
                "stop",
                "ENV",
                None,
                f"{a.env.describe()}; fix the sandbox (project settings or Docker), then retry the task",
            )
        if f.env_fixes < MAX_ENV_FIXES:
            return _reflect(a.env.describe(), f.role, trigger="ENV", feedback=fix_message(a.env))
        return _up(f, f"{a.env.describe()}, still after one fix", retry_on_top=False)

    if d.verdict == "regression":
        return _up(f, "; ".join(d.notes) or "tests that passed now fail")
    if a.signature and any(e.signature == a.signature for e in f.earlier):
        return _up(f, "same error as an earlier attempt", retry_on_top=False)
    same_kind = sum(1 for e in f.earlier if e.loose == a.loose) + 1
    if d.verdict != "progress" and same_kind >= LOOSE_REPEATS:
        return _up(f, f"the same kind of error {same_kind} times", retry_on_top=False)

    if d.verdict == "progress":
        if f.run_attempts < f.max_attempts + PROGRESS_BONUS:
            return _reflect("; ".join(d.notes) or "the checks are getting closer", f.role)
        return _up(f, f"{f.run_attempts} attempts used", retry_on_top=False)
    if d.verdict == "first":
        if f.run_attempts < f.max_attempts:
            return _reflect(TRIGGER_TEXT["E1"], f.role)
        return _up(f, f"{f.run_attempts} attempts used", retry_on_top=False)
    if d.verdict == "stalled":
        why = "no code change since the last check" if not d.code_changed else "a similar error again"
        return _up(f, why, retry_on_top=False)

    # "changed": a different error, real code changes, no measurable progress. Unclear: ask the judge if allowed.
    if f.judge_calls < MAX_JUDGE_CALLS and f.run_attempts < f.max_attempts + JUDGE_EXTRA:
        return Action("judge", "E1", f.role, "a different error without measurable progress")
    return _fallback(f)


def _fallback(f: FailureFacts) -> Action:
    """What the rules do when the judge is not asked or cannot answer: the plain attempt limit."""
    if f.run_attempts < f.max_attempts:
        return _reflect(TRIGGER_TEXT["E1"], f.role)
    return _up(f, f"{f.run_attempts} attempts used", retry_on_top=False)


def apply_judge(f: FailureFacts, verdict: JudgeVerdict | None) -> Action:
    """Stage 3 of ADR 0012: the judge's advice, checked against the limits. No advice -> the rules' fallback."""
    if verdict is None or verdict.confidence < MIN_JUDGE_CONFIDENCE:
        return _fallback(f)
    why = f"judge: {verdict.reason.strip()[:300]}" if verdict.reason.strip() else "judge"
    if verdict.action == "continue":
        if f.run_attempts < f.max_attempts + JUDGE_EXTRA:
            return _reflect(why, f.role)
        return _up(f, f"{f.run_attempts} attempts used", retry_on_top=False)
    if verdict.action == "fix_environment":
        if f.env_fixes < MAX_ENV_FIXES:
            return _reflect(
                why,
                f.role,
                trigger="ENV",
                feedback=(
                    "The checks seem to fail because of the sandbox setup, not the code logic. Look for a missing "
                    "package, tool or configuration file, fix that only, and run the checks again. Do not remove or "
                    "skip tests. Then call finish()."
                ),
            )
        return _up(f, why, retry_on_top=False)
    if verdict.action == "stop":
        return Action("stop", "E2", None, why)
    return _up(f, why, retry_on_top=False)


def escalate(trigger: str, role: str, history: TaskHistory, *, detail: str = "") -> Action:
    """What to do after a run ended badly (E2-E7)."""
    reason = TRIGGER_TEXT.get(trigger, trigger) + (f" ({detail})" if detail else "")
    if trigger == "E3":
        if history.replans < MAX_REPLANS:
            return Action("replan", "E3", "planner", reason)
        return Action("stop", "E3", None, reason + "; the task was already replanned once")
    if trigger == "E7" and history.switches < MAX_SWITCHES:
        return Action("switch", "E7", role, reason)
    if role in ESCALATED_ROLES:
        return Action("stop", trigger, None, reason + f"; the {role.replace('_', ' ')} run failed too")
    return Action("escalate", trigger, ESCALATE_TO, reason)


def cheaper_first(
    action: Action, role: str, history: TaskHistory, *, advisor: bool, cheap: bool = False
) -> Action:
    """ADR 0013 (F5, M4) and ADR 0028: before a whole frontier run, try the cheaper steps, each once per task.

    1. E4, E5 and E6 (a loop, a used-up budget, a full context) say little about the model's ability: one fresh run on
       the same model, with the handoff and a short conversation, comes first.
    2. A small task (`cheap`: hybrid policy, see `router.cheap_step`) then goes to the cheap executor (Claude Haiku),
       which does the work at a twentieth of the frontier price. Only when it fails too does the frontier executor run.
    3. An unusable model (E7: unreachable, rate-limited, or sending broken tool calls) skips the advisor: a fix plan does
       not help a model that cannot be reached, and the next open model was already tried (the E7 switch).
    4. Any other escalation from the open executor first gets one advisor call (a frontier model, no tools) that writes
       a fix plan, and a fresh open-model run that follows it (on another model family when one is available).
    5. Only when that fails too does the task get a frontier executor run, as before.
    Everything else (switch, replan, stop, escalations from a frontier role) is returned unchanged.
    """
    if action.kind != "escalate" or action.role != ESCALATE_TO or role in ESCALATED_ROLES:
        return action
    if action.trigger in RESTART_TRIGGERS and history.restarts < MAX_RESTARTS:
        return Action(
            "restart", action.trigger, role, action.reason + "; first one fresh restart on the same model"
        )
    if role == CHEAP_ROLE:
        return action  # the cheap executor failed too: the frontier executor takes over
    if cheap and not history.cheap_tried:
        return Action(
            "escalate", action.trigger, CHEAP_ROLE, action.reason + "; first the cheap model (small task)"
        )
    if action.trigger == "E7":
        return action
    if advisor and not history.advised:
        return Action(
            "advise",
            action.trigger,
            role,
            action.reason + "; first a fix plan from the advisor and a fresh open-model run",
        )
    return action


def when_no_model(pending: Action | None, role: str, history: TaskHistory, *, cheap: bool) -> Action | None:
    """ADR 0028: a run could not start because its role has no usable model. Returns where to go next, or None when the
    task fails as before.
    - At the start of a task (no pending action) on the open executor: every open model is rate-limited, down or
      without a key. E9: a small task goes to the cheap executor, any other to the frontier executor.
    - After an E7 switch that found no other open model, or a cheap step whose model is not available: the cheap
      executor when it was not tried yet (small tasks), else the frontier executor.
    """
    if role in ESCALATED_ROLES:
        return None
    if pending is None:
        if role != "open_executor":
            return None
        trigger, reason = "E9", TRIGGER_TEXT["E9"]
    elif pending.kind == "switch" or pending.role == CHEAP_ROLE:
        trigger, reason = pending.trigger, pending.reason
    else:
        return None
    if role == CHEAP_ROLE:
        return Action("escalate", trigger, ESCALATE_TO, reason + "; the cheap model is not available either")
    if cheap and not history.cheap_tried:
        return Action(
            "escalate", trigger, CHEAP_ROLE, reason + "; no other open model, so the cheap model works"
        )
    return Action("escalate", trigger, ESCALATE_TO, reason + "; no other model")
