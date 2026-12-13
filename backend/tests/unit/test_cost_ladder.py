"""ADR 0028: the cost ladder. Free open models first, then a cheap paid model (Claude Haiku) for small tasks, and the
frontier executor (Sonnet) only when the cheap model fails too."""

from __future__ import annotations

from pathlib import Path

from app.agent.escalation import CHEAP_ROLE, MAX_RESTARTS, Action, TaskHistory, cheaper_first, when_no_model
from app.agent.prompts import system_prompt
from app.agent.tools.specs import EXECUTOR_ROLES
from app.core.settings import Settings
from app.registry.registry import Registry
from app.registry.schema import load_registry_file
from app.router.engine import TaskFeatures, cheap_step, get_router, small_task

FILE = load_registry_file(Path(__file__).resolve().parents[2] / "config" / "models.yaml")
DEFAULTS = get_router().defaults


def registry(env: dict[str, str]) -> Registry:
    settings = Settings(LLM_MODE="live", DEFAULT_PROFILE="hybrid", ALLOW_TRIAL_ENDPOINTS=True)
    return Registry(file=FILE, settings=settings, env=env)


def test_a_small_task_is_a_few_plain_files() -> None:
    assert small_task(TaskFeatures(type="bugfix", est_files=1), DEFAULTS)
    assert small_task(TaskFeatures(type="feature", est_files=DEFAULTS.cheap_max_files), DEFAULTS)
    assert not small_task(TaskFeatures(est_files=DEFAULTS.cheap_max_files + 1), DEFAULTS)
    assert not small_task(TaskFeatures(hard=True), DEFAULTS)
    assert not small_task(TaskFeatures(cross_module=True), DEFAULTS)
    assert not small_task(TaskFeatures(risk_tags=["auth"]), DEFAULTS)
    assert not small_task(TaskFeatures(type="new_project"), DEFAULTS)


def test_the_cheap_step_is_for_the_hybrid_policy_only() -> None:
    assert cheap_step(TaskFeatures(policy="auto"), DEFAULTS)
    assert not cheap_step(TaskFeatures(policy="open_only"), DEFAULTS)  # never pays
    assert not cheap_step(TaskFeatures(policy="frontier_only"), DEFAULTS)
    off = DEFAULTS.model_copy(update={"cheap_executor": False})
    assert not cheap_step(TaskFeatures(policy="auto"), off)


def test_failing_checks_on_a_small_task_go_to_the_cheap_model_then_the_frontier() -> None:
    h = TaskHistory()
    failing = Action("escalate", "E2", "frontier_executor", "checks keep failing")
    a = cheaper_first(failing, "open_executor", h, advisor=True, cheap=True)
    assert (a.kind, a.trigger, a.role) == ("escalate", "E2", CHEAP_ROLE) and "cheap model" in a.reason
    # The cheap run failed too: the frontier executor takes over (no advisor call in between).
    assert cheaper_first(failing, CHEAP_ROLE, h, advisor=True, cheap=True) is failing
    # Larger tasks keep the advisor step of ADR 0013.
    assert cheaper_first(failing, "open_executor", TaskHistory(), advisor=True, cheap=False).kind == "advise"


def test_a_budget_or_loop_restarts_first_then_goes_cheap() -> None:
    h = TaskHistory()
    stuck = Action("escalate", "E5", "frontier_executor", "budget used up")
    assert cheaper_first(stuck, "open_executor", h, advisor=True, cheap=True).kind == "restart"
    h.restarts = MAX_RESTARTS
    assert cheaper_first(stuck, "open_executor", h, advisor=True, cheap=True).role == CHEAP_ROLE
    # The cheap run gets its own restart only when the task has one left.
    assert cheaper_first(stuck, CHEAP_ROLE, TaskHistory(), advisor=True, cheap=True).kind == "restart"
    assert cheaper_first(stuck, CHEAP_ROLE, h, advisor=True, cheap=True) is stuck
    # Once tried, the cheap model is not used again for the task.
    h.cheap_tried = True
    assert cheaper_first(stuck, "open_executor", h, advisor=True, cheap=True).kind == "advise"


def test_an_unusable_open_model_skips_the_advisor() -> None:
    """E7 (unreachable, rate-limited or broken tool calls): a fix plan does not help. Small -> cheap, else frontier."""
    down = Action("escalate", "E7", "frontier_executor", "kimi is not reachable")
    assert cheaper_first(down, "open_executor", TaskHistory(), advisor=True, cheap=True).role == CHEAP_ROLE
    assert cheaper_first(down, "open_executor", TaskHistory(), advisor=True, cheap=False) is down


def test_no_open_model_at_the_start_goes_cheap_or_frontier() -> None:
    """E9: every open model is rate-limited, down or without a key when the task starts. Before ADR 0028 the task
    failed with no_model_available."""
    small = when_no_model(None, "open_executor", TaskHistory(), cheap=True)
    assert small is not None and (small.trigger, small.role) == ("E9", CHEAP_ROLE)
    large = when_no_model(None, "open_executor", TaskHistory(), cheap=False)
    assert large is not None and (large.trigger, large.role) == ("E9", "frontier_executor")
    # A frontier role without a model still fails the task, and so does a rescue run.
    assert when_no_model(None, "frontier_executor", TaskHistory(), cheap=True) is None
    rescue = Action("rescue", "E2", "rescue", "retry with the rescue model")
    assert when_no_model(rescue, "rescue", TaskHistory(), cheap=True) is None


def test_a_switch_or_cheap_step_without_a_model_goes_up_the_ladder() -> None:
    switch = Action("switch", "E7", "open_executor", "minimax is not reachable")
    a = when_no_model(switch, "open_executor", TaskHistory(), cheap=True)
    assert a is not None and (a.trigger, a.role) == ("E7", CHEAP_ROLE) and "no other open model" in a.reason
    tried = TaskHistory(cheap_tried=True)
    b = when_no_model(switch, "open_executor", tried, cheap=True)
    assert b is not None and b.role == "frontier_executor" and b.reason.endswith("no other model")
    # No Anthropic key (or Haiku down): straight to the frontier executor.
    go_cheap = Action("escalate", "E2", CHEAP_ROLE, "checks keep failing")
    c = when_no_model(go_cheap, CHEAP_ROLE, tried, cheap=True)
    assert c is not None and c.role == "frontier_executor" and "not available" in c.reason
    # Other pending actions keep the old behaviour (the task fails).
    assert (
        when_no_model(Action("escalate", "E2", "frontier_executor", ""), "open_executor", tried, cheap=True)
        is None
    )


def test_the_cheap_executor_is_haiku_in_hybrid_and_free_under_open_only() -> None:
    both = registry({"NVIDIA_API_KEY": "x", "ANTHROPIC_API_KEY": "x"})
    sel = both.select(CHEAP_ROLE)
    assert sel.model_key == "claude-haiku-5-5" and sel.warning is None
    free = both.select(CHEAP_ROLE, "open_only")
    assert free.endpoint.price.input == 0 and free.endpoint.price.output == 0
    # Haiku costs a twentieth of Sonnet per token.
    haiku, sonnet = both.select(CHEAP_ROLE).endpoint.price, both.select("frontier_executor").endpoint.price
    assert haiku.input * 20 == sonnet.input and haiku.output * 20 == sonnet.output


def test_the_cheap_executor_works_like_an_executor_and_writes_little() -> None:
    assert CHEAP_ROLE in EXECUTOR_ROLES
    prompt = system_prompt(CHEAP_ROLE)
    assert prompt == system_prompt("frontier_executor")  # same tools, same frugal block
    assert "You run on a paid model" in prompt


def test_a_small_task_is_not_planned() -> None:
    """ADR 0030: whatever the intake said, a small task runs as one task (the planner stays Sonnet for bigger work)."""
    from app.agent.schemas import IntakeResult
    from app.agent.session_turn import plan_skip_note

    small = IntakeResult(type="feature", needs_plan=True, est_files=2, summary="Add a helper")
    note = plan_skip_note(small, DEFAULTS)
    assert note is not None and note.startswith("no plan: a small task (2 file(s)")
    bigger = [
        small.model_copy(update={"est_files": DEFAULTS.cheap_max_files + 1}),
        small.model_copy(update={"hard": True}),
        small.model_copy(update={"cross_module": True}),
        small.model_copy(update={"risk_tags": ["auth"]}),
        small.model_copy(update={"type": "new_project"}),
    ]
    assert [plan_skip_note(b, DEFAULTS) for b in bigger] == [None] * len(bigger)
    off = DEFAULTS.model_copy(update={"skip_plan_small_tasks": False})
    assert plan_skip_note(small, off) is None
