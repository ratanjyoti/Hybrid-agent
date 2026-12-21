"""Evals API fixes from the QA pass of 2026-12-14: why a run failed, the tasks a finished run had, an estimate whose
parts add up. Database only: no sandbox, no worker."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import EvalResult, EvalRun, Job
from tests.integration.test_eval_runner import _dataset

pytestmark = pytest.mark.integration


@pytest.fixture
def dataset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _dataset(tmp_path)  # evals/tasks with T1 and T2
    monkeypatch.setenv("EVALS_ROOT", str(tmp_path))
    return tmp_path


async def test_a_run_lost_with_the_worker_says_why(
    auth_client: httpx.AsyncClient, dataset: Path, db: AsyncSession
) -> None:
    r = await auth_client.post(
        "/api/v1/evals", json={"profiles": ["hybrid", "frontier_only"], "max_usd": "1"}
    )
    assert r.status_code == 201, r.text
    run_id = r.json()["id"]
    job = (await db.execute(select(Job).where(Job.kind == "run_eval"))).scalar_one()
    job.status, job.last_error = "interrupted", "worker restarted"
    row = await db.get(EvalRun, run_id)
    assert row is not None
    row.status = "running"  # a run left behind from before the worker closed such runs itself
    await db.commit()

    want = "The run stopped before it finished: the worker restarted while it was going. Start a new run to try again."
    d = (await auth_client.get(f"/api/v1/evals/{run_id}")).json()
    assert d["status"] == "failed" and d["summary"]["error"] == want
    assert d["done"] == 0 and d["total"] == 4  # nothing ran: the page shows every cell as "Not run"

    row.status = "failed"  # what jobs.queue does when the worker restarts
    await db.commit()
    listed = (await auth_client.get("/api/v1/evals")).json()["items"]
    assert [(x["status"], x["summary"]["error"]) for x in listed] == [("failed", want)]
    assert "job_id" not in listed[0]["summary"]

    # The runner's own error is kept as it is.
    row.summary = {**row.summary, "error": "RuntimeError: boom"}
    await db.commit()
    d = (await auth_client.get(f"/api/v1/evals/{run_id}")).json()
    assert d["summary"]["error"] == "RuntimeError: boom"


async def test_a_finished_run_counts_the_tasks_it_had(
    auth_client: httpx.AsyncClient, dataset: Path, db: AsyncSession
) -> None:
    # Started from the CLI before the fix: --limit 10 stored, but the dataset has 2 tasks (QA: "Done 3 / 10").
    run = EvalRun(
        name="cli",
        dataset="evals/tasks",
        profiles=["hybrid", "frontier_only"],
        limit=10,
        max_usd=Decimal(1),
        status="done",
        summary={"llm_mode": "fake", "source": "cli"},
    )
    db.add(run)
    await db.flush()
    for task in ("T1", "T2"):
        for profile in ("hybrid", "frontier_only"):
            db.add(EvalResult(eval_run_id=run.id, task_ref=task, profile=profile, resolved=True))
    await db.commit()

    d = (await auth_client.get(f"/api/v1/evals/{run.id}")).json()
    assert (d["limit"], d["done"], d["total"]) == (2, 4, 4)
    assert [t["id"] for t in d["tasks"]] == ["T1", "T2"]
    listed = (await auth_client.get("/api/v1/evals")).json()["items"]
    assert [(x["done"], x["total"]) for x in listed] == [(4, 4)]
    assert "error" not in d["summary"]


async def test_the_estimate_is_the_sum_of_its_parts(auth_client: httpx.AsyncClient, dataset: Path) -> None:
    r = await auth_client.post(
        "/api/v1/evals/estimate",
        json={"profiles": ["hybrid", "frontier_only", "open_only"], "repeats": 3},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    parts = [Decimal(v) for v in body["per_profile_usd"].values()]
    assert all(p == p.quantize(Decimal("0.01")) for p in parts)  # shown to the cent, so no hidden rounding
    assert Decimal(body["estimate_usd"]) == sum(parts)
