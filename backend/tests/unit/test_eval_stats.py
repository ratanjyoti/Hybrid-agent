"""Evaluation statistics against known values (plan section 15, M9 acceptance)."""

from __future__ import annotations

import math

import pytest

from app.evals import stats
from app.evals.stats import Pair, ResultRow


def test_mcnemar_exact_known_values() -> None:
    assert stats.mcnemar_exact(0, 0) == 1.0
    assert stats.mcnemar_exact(1, 0) == 1.0
    assert stats.mcnemar_exact(5, 0) == pytest.approx(0.0625)  # 2 * (1/2)^5
    # binom.test(2, 12) in R: p = 0.03857422
    assert stats.mcnemar_exact(10, 2) == pytest.approx(0.0385742, abs=1e-7)
    assert stats.mcnemar_exact(2, 10) == stats.mcnemar_exact(10, 2)  # symmetric
    # binom.test(3, 10): p = 0.34375
    assert stats.mcnemar_exact(3, 7) == pytest.approx(0.34375)
    assert stats.mcnemar_exact(4, 4) == 1.0
    with pytest.raises(ValueError):
        stats.mcnemar_exact(-1, 2)


def test_percentile_matches_numpy_linear() -> None:
    assert stats.percentile([1, 2, 3, 4], 50) == 2.5
    assert stats.percentile([1, 2, 3, 4], 90) == pytest.approx(3.7)
    assert stats.percentile([5], 90) == 5
    assert stats.percentile([10, 0], 0) == 0


def test_bootstrap_ci_is_deterministic_and_brackets_the_mean() -> None:
    data = [0, 1, 1, 0, 1, 1, 1, 0, 1, 1]

    def mean(idx: list[int]) -> float:
        return sum(data[i] for i in idx) / len(idx)

    a = stats.bootstrap_ci(len(data), mean)
    b = stats.bootstrap_ci(len(data), mean)
    assert a == b  # fixed seed
    assert a is not None and a[0] <= 0.7 <= a[1]
    assert 0.3 <= a[0] < 0.7 < a[1] <= 1.0
    assert stats.bootstrap_ci(0, mean) is None


def test_compare_counts_rates_and_costs() -> None:
    # 10 tasks: 6 both, 2 only A, 1 only B, 1 neither. A costs 0.1 per task, B 0.5.
    outcome = [(True, True)] * 6 + [(True, False)] * 2 + [(False, True)] + [(False, False)]
    pairs = [Pair(f"T{i}", a, b, 0.1, 0.5) for i, (a, b) in enumerate(outcome)]
    c = stats.compare("hybrid", "frontier_only", pairs)
    assert (c.pairs, c.both, c.only_a, c.only_b, c.neither) == (10, 6, 2, 1, 1)
    assert c.resolve_rate_a == pytest.approx(0.8) and c.resolve_rate_b == pytest.approx(0.7)
    assert c.diff == pytest.approx(0.1)
    assert c.p_value == pytest.approx(1.0)  # binom.test(1, 3): p = 1
    assert c.cost_a == pytest.approx(1.0) and c.cost_b == pytest.approx(5.0)
    assert c.cost_ratio == pytest.approx(0.2)
    assert c.cost_ratio_ci == (pytest.approx(0.2), pytest.approx(0.2))  # every resample has the same ratio
    assert c.diff_ci is not None and c.diff_ci[0] <= 0.1 <= c.diff_ci[1]
    assert c.non_inferior == (c.diff_ci[0] > -0.05)


def test_compare_identical_profiles_and_empty() -> None:
    pairs = [Pair(f"T{i}", i % 2 == 0, i % 2 == 0, 1.0, 1.0) for i in range(8)]
    c = stats.compare("a", "b", pairs)
    assert c.diff == 0 and c.diff_ci == (0.0, 0.0) and c.p_value == 1.0 and c.non_inferior is True
    empty = stats.compare("a", "b", [])
    assert (
        empty.pairs == 0 and empty.diff_ci is None and empty.non_inferior is None and empty.cost_ratio is None
    )


def test_profile_metrics() -> None:
    rows = [
        ResultRow("hybrid", "done", True, 0.10, 10.0, 0, 0.1, False),
        ResultRow("hybrid", "done", True, 0.20, 20.0, 1, 0.3, False),
        ResultRow("hybrid", "done", False, 0.30, 30.0, 0, 0.2, True),
        ResultRow("hybrid", "skipped", False, 0.0, 0.0, 0, 0.0, False),
        ResultRow("frontier_only", "done", True, 1.0, 5.0, 0, 1.0, False),
    ]
    m = stats.profile_metrics("hybrid", rows)
    assert (m.tasks, m.resolved, m.skipped, m.errors) == (3, 2, 1, 0)
    assert m.resolve_rate == pytest.approx(2 / 3)
    assert m.cost_usd == pytest.approx(0.6) and m.cost_per_task == pytest.approx(0.2)
    assert m.cost_per_resolved == pytest.approx(0.3)
    assert m.latency_p50_s == 20.0 and m.latency_p90_s == pytest.approx(28.0)
    assert m.escalation_rate == pytest.approx(1 / 3) and m.false_pass_rate == pytest.approx(1 / 3)
    assert m.frontier_token_share == pytest.approx(0.2)
    none = stats.profile_metrics("open_only", rows)
    assert none.tasks == 0 and none.cost_per_resolved is None and none.latency_p50_s is None
    assert not math.isnan(none.resolve_rate)
