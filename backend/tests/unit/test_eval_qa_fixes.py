"""Evals fixes from the QA pass of 2026-12-14 (pages-config-08, -09, -12, -14; ADR 0042)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from app.api.evals import failure_text, ran_tasks
from app.evals import estimate, stats
from app.evals.report import render
from app.evals.stats import ResultRow


# ------------------------------------------------------------------ 95 % CI of a profile's resolve rate
def test_wilson_interval_known_values() -> None:
    # Wilson score intervals as published (e.g. R binom::binom.wilson).
    lo, hi = stats.wilson_ci(5, 10)  # type: ignore[misc]
    assert (lo, hi) == (pytest.approx(0.236593, abs=1e-6), pytest.approx(0.763407, abs=1e-6))
    assert stats.wilson_ci(9, 10) == (pytest.approx(0.595850, abs=1e-6), pytest.approx(0.982124, abs=1e-6))
    # All resolved or none: the open end is exact, the other is still informative ("3 of 3" is not "100 % sure").
    assert stats.wilson_ci(3, 3) == (pytest.approx(0.438503, abs=1e-6), 1.0)
    assert stats.wilson_ci(0, 4) == (0.0, pytest.approx(0.489891, abs=1e-6))
    assert stats.wilson_ci(0, 0) is None
    with pytest.raises(ValueError):
        stats.wilson_ci(4, 3)


def test_profile_metrics_carry_the_interval() -> None:
    rows = [ResultRow("hybrid", "done", i < 2, 0.1, 1.0, 0, 0.0, False) for i in range(3)]
    rows.append(ResultRow("hybrid", "skipped", False, 0.0, 0.0, 0, 0.0, False))
    m = stats.profile_metrics("hybrid", rows)
    assert m.resolve_rate_ci == (pytest.approx(0.207660, abs=1e-6), pytest.approx(0.938508, abs=1e-6))
    assert m.to_dict()["resolve_rate_ci"] == m.resolve_rate_ci  # stored in the run summary
    assert stats.profile_metrics("open_only", rows).resolve_rate_ci is None  # no finished task


def _run(metrics: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": "R1",
        "name": "Smoke",
        "dataset": "evals/tasks",
        "profiles": list(metrics),
        "repeats": 1,
        "max_usd": "1",
        "estimate_usd": "0.5",
        "cost_usd": "0.1",
        "llm_mode": "fake",
        "created_at": "2026-12-14T00:00:00+00:00",
        "summary": {"metrics": metrics, "comparisons": []},
    }


def test_report_shows_the_interval_and_copes_with_older_summaries() -> None:
    m = stats.profile_metrics("hybrid", [ResultRow("hybrid", "done", True, 0.1, 1.0, 0, 0.0, False)] * 3)
    text = render(_run({"hybrid": m.to_dict()}), [])
    assert "| Resolve rate 95 % CI |" in text
    assert "| hybrid | 3 | 3 (100.0 %) | 43.9 % to 100.0 % |" in text
    old = m.to_dict()
    del old["resolve_rate_ci"]  # summarised before 2026-12-14
    assert "| hybrid | 3 | 3 (100.0 %) | - |" in render(_run({"hybrid": old}), [])


# ------------------------------------------------------------------ estimate: the parts add up to the total
def test_per_profile_estimates_add_up_to_the_total(monkeypatch: pytest.MonkeyPatch) -> None:
    # The QA case: Hybrid 0.9630 and Frontier only 7.3830 showed as "$8.35 (Hybrid $0.96, Frontier only $7.38)".
    per_task = {"hybrid": Decimal("0.3210"), "frontier_only": Decimal("2.4610"), "open_only": Decimal(0)}
    monkeypatch.setattr(estimate, "task_estimate", lambda _reg, _task, profile: per_task[profile])
    registry: Any = SimpleNamespace(with_profile=lambda _p: registry)
    tasks: Any = [object()] * 3
    parts = {p: estimate.profile_estimate(registry, tasks, p) for p in per_task}
    assert parts == {
        "hybrid": Decimal("0.97"),
        "frontier_only": Decimal("7.39"),
        "open_only": Decimal("0.00"),
    }
    total = estimate.run_estimate(registry, tasks, list(per_task))
    assert total == sum(parts.values()) == Decimal("8.36")  # rounded up, never below what is shown
    assert estimate.run_estimate(registry, tasks, ["hybrid"], repeats=2) == Decimal("1.93")  # 1.926 up


# ------------------------------------------------------------------ run list and detail
def test_a_failed_run_says_why() -> None:
    assert failure_text("worker restarted") == (
        "The run stopped before it finished: the worker restarted while it was going. Start a new run to try again."
    )
    assert "the worker stopped answering" in failure_text("no heartbeat")
    assert "RuntimeError: boom" in failure_text("RuntimeError: boom")
    assert failure_text(None).startswith("The run stopped before it finished, and no reason was recorded.")


def test_a_finished_run_counts_the_tasks_it_really_had() -> None:
    # CLI run: --limit 10 on a dataset of 3 tasks, two profiles, all done (QA: "3 / 10").
    results: Any = [SimpleNamespace(task_ref=t) for t in ("T03", "T07", "T08") for _ in range(2)]
    assert ran_tasks("done", 10, results) == 3
    assert ran_tasks("cancelled", 10, results) == 3  # cancelled items are recorded as skipped
    assert ran_tasks("running", 10, results) == 10  # still going: the rest has not run yet
    assert ran_tasks("failed", 10, results) == 10  # died early: the rest is "not run"
    assert ran_tasks("done", 10, []) == 10


async def test_the_cli_stores_the_tasks_that_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """`--limit 10` on a 3-task dataset stores limit 3, as the API does."""
    import app.db.session as db_session
    import app.evals.runner as runner_mod
    import app.registry.registry as registry_mod
    from app.evals import run as cli

    added: list[Any] = []

    class FakeDb:
        def add(self, row: Any) -> None:
            row.id = "R1"
            added.append(row)

        async def commit(self) -> None:
            return None

    @asynccontextmanager
    async def session() -> Any:
        yield FakeDb()

    class FakeRunner:
        def __init__(self, run_id: str) -> None:
            self.run_id = run_id

        async def run(self) -> dict[str, Any]:
            return {}

    monkeypatch.setattr(cli, "load_tasks", lambda _dataset, _limit: [object()] * 3)
    monkeypatch.setattr(cli, "run_estimate", lambda *_a: Decimal("0.00"))
    monkeypatch.setattr(registry_mod, "get_registry", lambda: None)
    monkeypatch.setattr(db_session, "get_sessionmaker", lambda: session)
    monkeypatch.setattr(runner_mod, "EvalRunner", FakeRunner)
    assert await cli.main(["--dataset", "evals/small", "--limit", "10", "--max-usd", "1"]) == 0
    assert [r.limit for r in added] == [3]
