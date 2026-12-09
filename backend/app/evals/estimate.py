"""Cost estimate for an evaluation run, shown before it starts (plan section 15: the human approves the estimate).

A rough, deliberately high figure: token budgets per difficulty, priced at the models the profile would pick now
(paid price; free trial endpoints count as 0), plus a margin for retries and escalations.
"""

from __future__ import annotations

from decimal import ROUND_UP, Decimal

from app.evals.tasks import EvalTask
from app.llm.pricing import cost_usd
from app.llm.usage import TokenUsage
from app.registry.registry import NoModelAvailable, Registry

# (uncached input, cached input, output) tokens for the whole task.
TOKENS: dict[str, tuple[int, int, int]] = {
    "easy": (60_000, 240_000, 8_000),
    "medium": (120_000, 480_000, 16_000),
    "hard": (250_000, 1_000_000, 32_000),
}
EXECUTOR_SHARE = Decimal("0.85")  # the rest goes to intake, planner and reviewer calls
MARGIN = Decimal("1.5")  # retries, escalations, replans


def _role_cost(registry: Registry, role: str, profile: str, tokens: tuple[int, int, int]) -> Decimal:
    try:
        sel = registry.select(role, profile)
    except NoModelAvailable:
        return Decimal(0)
    usage = TokenUsage(input_uncached=tokens[0], cache_read=tokens[1], output=tokens[2])
    return cost_usd(usage, sel.endpoint.price, sel.endpoint.long_context_price)


def task_estimate(registry: Registry, task: EvalTask, profile: str) -> Decimal:
    t = TOKENS[task.difficulty]
    executor = _role_cost(registry, "open_executor", profile, t)
    overhead = _role_cost(registry, "planner", profile, t)
    total = executor * EXECUTOR_SHARE + overhead * (1 - EXECUTOR_SHARE)
    return (total * MARGIN).quantize(Decimal("0.0001"), rounding=ROUND_UP)


def run_estimate(registry: Registry, tasks: list[EvalTask], profiles: list[str], repeats: int = 1) -> Decimal:
    per_profile = {
        p: sum((task_estimate(registry.with_profile(p), t, p) for t in tasks), Decimal(0)) for p in profiles
    }
    return (sum(per_profile.values(), Decimal(0)) * repeats).quantize(Decimal("0.01"), rounding=ROUND_UP)
