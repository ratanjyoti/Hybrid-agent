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
| Stop | a frontier run failed, or a budget is reached | task failed; offer Retry with the rescue model / Skip / Stop |

"Frontier" here means the role, not the tier: under the `open_only` profile `frontier_executor` is bound to an open
model, and escalating again from there would never end.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from app.agent.loop import OutcomeKind

ESCALATED_ROLES = frozenset({"frontier_executor", "devops_executor", "rescue"})
ESCALATE_TO = "frontier_executor"
MAX_REPLANS = 1
MAX_SWITCHES = 1

ActionKind = Literal["reflect", "escalate", "switch", "replan", "stop", "rescue"]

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
    "E7": "the model sent tool calls that could not be parsed",
    "E8": "the review found blocking issues",
}


@dataclass(frozen=True)
class Action:
    kind: ActionKind
    trigger: str
    role: str | None = None
    reason: str = ""


@dataclass
class TaskHistory:
    """What already happened to this task (from its runs and escalations)."""

    replans: int = 0
    switches: int = 0
    roles: list[str] = field(default_factory=list)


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
