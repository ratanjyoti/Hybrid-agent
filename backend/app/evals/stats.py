"""Evaluation statistics (plan section 15): paired by task, McNemar exact test, bootstrap confidence intervals for
the comparisons, and a Wilson interval for each profile's resolve rate (ADR 0042).

No SciPy: the exact McNemar test is a two-sided binomial test on the discordant pairs, computed with `math.comb`.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass

BOOTSTRAP_RESAMPLES = 2000
BOOTSTRAP_SEED = 20261209
NON_INFERIORITY_MARGIN = 0.05  # 5 points in Phase 1


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar p-value for b (A resolved, B not) and c (B resolved, A not) discordant pairs."""
    if b < 0 or c < 0:
        raise ValueError("counts must be >= 0")
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail: float = sum(math.comb(n, i) for i in range(k + 1)) / (1 << n)
    return min(1.0, 2 * tail)


Z95 = 1.959963984540054  # two-sided 95 % normal quantile


def wilson_ci(successes: int, n: int, z: float = Z95) -> tuple[float, float] | None:
    """95 % Wilson score interval of a rate (plan 7.4: resolve rate with a CI). Unlike the plain normal interval it
    stays sensible for a few tasks and at 0 % or 100 %, where a bootstrap of one profile collapses to a point."""
    if n <= 0:
        return None
    if not 0 <= successes <= n:
        raise ValueError("successes must be between 0 and n")
    p = successes / n
    z2 = z * z
    centre = (p + z2 / (2 * n)) / (1 + z2 / n)
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / (1 + z2 / n)
    lo = 0.0 if successes == 0 else max(0.0, centre - half)
    hi = 1.0 if successes == n else min(1.0, centre + half)
    return lo, hi


def percentile(values: Sequence[float], q: float) -> float:
    """Linear-interpolated percentile (q in 0..100), the same rule as numpy's default."""
    if not values:
        raise ValueError("no values")
    s = sorted(values)
    pos = (len(s) - 1) * q / 100
    lo, hi = math.floor(pos), math.ceil(pos)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def bootstrap_ci(
    n: int,
    statistic: Callable[[list[int]], float | None],
    *,
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
    level: float = 0.95,
) -> tuple[float, float] | None:
    """Percentile bootstrap CI of `statistic` over resampled index lists of length n (pairs stay together)."""
    if n == 0:
        return None
    rng = random.Random(seed)
    values: list[float] = []
    for _ in range(resamples):
        idx = [rng.randrange(n) for _ in range(n)]
        v = statistic(idx)
        if v is not None and math.isfinite(v):
            values.append(v)
    if not values:
        return None
    alpha = (1 - level) / 2 * 100
    return percentile(values, alpha), percentile(values, 100 - alpha)


@dataclass(frozen=True)
class Pair:
    """One task (and repeat) run under both profiles."""

    task: str
    a_resolved: bool
    b_resolved: bool
    a_cost: float
    b_cost: float


@dataclass(frozen=True)
class Comparison:
    profile_a: str
    profile_b: str
    pairs: int
    both: int
    only_a: int  # McNemar b
    only_b: int  # McNemar c
    neither: int
    resolve_rate_a: float
    resolve_rate_b: float
    diff: float  # A - B, in rate units (0.05 = 5 points)
    diff_ci: tuple[float, float] | None
    p_value: float
    cost_a: float
    cost_b: float
    cost_ratio: float | None  # total cost A / total cost B
    cost_ratio_ci: tuple[float, float] | None
    margin: float
    non_inferior: bool | None  # A is not worse than B by more than the margin (lower CI bound > -margin)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def compare(
    profile_a: str, profile_b: str, pairs: Sequence[Pair], margin: float = NON_INFERIORITY_MARGIN
) -> Comparison:
    """Paired comparison of profile A (e.g. hybrid) against B (e.g. frontier_only)."""
    n = len(pairs)
    both = sum(p.a_resolved and p.b_resolved for p in pairs)
    only_a = sum(p.a_resolved and not p.b_resolved for p in pairs)
    only_b = sum(p.b_resolved and not p.a_resolved for p in pairs)
    neither = n - both - only_a - only_b
    rate_a = (both + only_a) / n if n else 0.0
    rate_b = (both + only_b) / n if n else 0.0
    cost_a = sum(p.a_cost for p in pairs)
    cost_b = sum(p.b_cost for p in pairs)

    def diff_of(idx: list[int]) -> float:
        return sum(int(pairs[i].a_resolved) - int(pairs[i].b_resolved) for i in idx) / len(idx)

    def ratio_of(idx: list[int]) -> float | None:
        cb = sum(pairs[i].b_cost for i in idx)
        return sum(pairs[i].a_cost for i in idx) / cb if cb > 0 else None

    diff_ci = bootstrap_ci(n, diff_of)
    return Comparison(
        profile_a=profile_a,
        profile_b=profile_b,
        pairs=n,
        both=both,
        only_a=only_a,
        only_b=only_b,
        neither=neither,
        resolve_rate_a=rate_a,
        resolve_rate_b=rate_b,
        diff=rate_a - rate_b,
        diff_ci=diff_ci,
        p_value=mcnemar_exact(only_a, only_b),
        cost_a=cost_a,
        cost_b=cost_b,
        cost_ratio=cost_a / cost_b if cost_b > 0 else None,
        cost_ratio_ci=bootstrap_ci(n, ratio_of) if cost_b > 0 else None,
        margin=margin,
        non_inferior=(diff_ci[0] > -margin) if diff_ci else None,
    )


@dataclass(frozen=True)
class ProfileMetrics:
    """Plan section 15 metrics for one profile."""

    profile: str
    tasks: int
    resolved: int
    resolve_rate: float
    resolve_rate_ci: tuple[float, float] | None  # 95 % Wilson interval; None with no finished task
    cost_usd: float
    cost_per_task: float
    cost_per_resolved: float | None
    latency_p50_s: float | None
    latency_p90_s: float | None
    escalation_rate: float
    frontier_token_share: float
    false_pass_rate: float
    skipped: int
    errors: int

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class ResultRow:
    profile: str
    status: str  # done, skipped, error
    resolved: bool
    cost_usd: float
    latency_s: float
    escalations: int
    frontier_token_share: float
    false_pass: bool


def profile_metrics(profile: str, rows: Sequence[ResultRow]) -> ProfileMetrics:
    done = [r for r in rows if r.profile == profile and r.status == "done"]
    n = len(done)
    resolved = sum(r.resolved for r in done)
    cost = sum(r.cost_usd for r in done)
    lat = [r.latency_s for r in done]
    return ProfileMetrics(
        profile=profile,
        tasks=n,
        resolved=resolved,
        resolve_rate=resolved / n if n else 0.0,
        resolve_rate_ci=wilson_ci(resolved, n),
        cost_usd=cost,
        cost_per_task=cost / n if n else 0.0,
        cost_per_resolved=cost / resolved if resolved else None,
        latency_p50_s=percentile(lat, 50) if lat else None,
        latency_p90_s=percentile(lat, 90) if lat else None,
        escalation_rate=sum(r.escalations > 0 for r in done) / n if n else 0.0,
        frontier_token_share=sum(r.frontier_token_share for r in done) / n if n else 0.0,
        false_pass_rate=sum(r.false_pass for r in done) / n if n else 0.0,
        skipped=sum(r.profile == profile and r.status == "skipped" for r in rows),
        errors=sum(r.profile == profile and r.status == "error" for r in rows),
    )
