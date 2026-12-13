"""Evals API (M9): tasks, estimate, start (with the approval rule in live mode), list, detail, cancel, report."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import EvalResult, EvalRun, Job, Project, User
from app.db.models import Session as SessionRow
from tests.integration.test_eval_runner import _dataset

pytestmark = pytest.mark.integration


@pytest.fixture
def dataset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _dataset(tmp_path)
    monkeypatch.setenv("EVALS_ROOT", str(tmp_path))
    return tmp_path


async def test_tasks_and_estimate(auth_client: httpx.AsyncClient, dataset: Path) -> None:
    r = await auth_client.get("/api/v1/evals/tasks")
    assert r.status_code == 200, r.text
    assert [t["id"] for t in r.json()["tasks"]] == ["T1", "T2"]
    r = await auth_client.post(
        "/api/v1/evals/estimate", json={"profiles": ["hybrid", "frontier_only"], "repeats": 2}
    )
    body = r.json()
    assert body["tasks"] == 2 and body["runs"] == 8 and body["llm_mode"] == "fake"
    assert Decimal(body["estimate_usd"]) >= 0 and set(body["per_profile_usd"]) == {"hybrid", "frontier_only"}
    assert (await auth_client.get("/api/v1/evals/tasks", params={"dataset": "../etc"})).status_code == 400
    assert (await auth_client.get("/api/v1/evals/tasks", params={"dataset": "evals/nope"})).status_code == 400
    r = await auth_client.post("/api/v1/evals/estimate", json={"profiles": ["bogus"]})
    assert r.status_code == 422


async def test_start_list_detail_cancel_report(
    auth_client: httpx.AsyncClient, dataset: Path, db: AsyncSession
) -> None:
    r = await auth_client.post(
        "/api/v1/evals", json={"profiles": ["hybrid", "frontier_only"], "max_usd": "1", "name": "Smoke"}
    )
    assert r.status_code == 201, r.text
    run = r.json()
    assert run["status"] == "queued" and run["total"] == 4 and run["done"] == 0 and run["name"] == "Smoke"
    assert "owner_id" not in run["summary"] and run["llm_mode"] == "fake"
    job = (await db.execute(select(Job).where(Job.kind == "run_eval"))).scalar_one()
    assert job.payload == {"eval_run_id": run["id"]}

    # One run at a time.
    r = await auth_client.post("/api/v1/evals", json={"profiles": ["hybrid"], "max_usd": "1"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "eval_running"

    # Results arrive: detail shows partial statistics while the run is active.
    db.add_all(
        [
            EvalResult(
                eval_run_id=run["id"], task_ref="T1", profile="hybrid", resolved=True, cost_usd=Decimal("0.1")
            ),
            EvalResult(
                eval_run_id=run["id"],
                task_ref="T1",
                profile="frontier_only",
                resolved=True,
                cost_usd=Decimal("0.4"),
            ),
        ]
    )
    await db.commit()
    r = await auth_client.get(f"/api/v1/evals/{run['id']}")
    d = r.json()
    assert d["done"] == 2 and len(d["results"]) == 2 and [t["id"] for t in d["tasks"]] == ["T1", "T2"]
    assert d["summary"]["partial"] is True
    assert d["summary"]["comparisons"][0]["cost_ratio"] == pytest.approx(0.25)

    listed = (await auth_client.get("/api/v1/evals")).json()["items"]
    assert [x["id"] for x in listed] == [run["id"]]

    r = await auth_client.post(f"/api/v1/evals/{run['id']}/cancel")
    assert r.json()["status"] == "cancelling"
    report = await auth_client.get(f"/api/v1/evals/{run['id']}/report")
    assert report.status_code == 200 and report.text.startswith("# Evaluation report: Smoke")
    assert (await auth_client.get("/api/v1/evals/nope")).status_code == 404

    # A dead job shows the run as failed instead of running forever.
    await db.refresh(job)
    job.status = "interrupted"
    row = await db.get(EvalRun, run["id"])
    assert row is not None
    row.status = "running"
    await db.commit()
    assert (await auth_client.get(f"/api/v1/evals/{run['id']}")).json()["status"] == "failed"


async def test_live_run_needs_the_estimate_approved(
    auth_client: httpx.AsyncClient, dataset: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.settings import get_settings

    monkeypatch.setattr(get_settings(), "LLM_MODE", "live")
    body = {"profiles": ["hybrid"], "max_usd": "2"}
    r = await auth_client.post("/api/v1/evals", json=body)
    assert r.status_code == 400 and r.json()["error"]["code"] == "estimate_not_approved"
    est = (await auth_client.post("/api/v1/evals/estimate", json=body)).json()
    assert est["llm_mode"] == "live"
    r = await auth_client.post("/api/v1/evals", json={**body, "approved_estimate_usd": est["estimate_usd"]})
    assert r.status_code == 201, r.text
    assert r.json()["llm_mode"] == "live"


async def test_run_left_by_a_worker_restart_does_not_block_the_next(
    auth_client: httpx.AsyncClient, dataset: Path, db: AsyncSession
) -> None:
    from datetime import UTC, datetime

    from app.jobs.queue import interrupt_worker

    r = await auth_client.post("/api/v1/evals", json={"profiles": ["hybrid"], "max_usd": "1"})
    assert r.status_code == 201, r.text
    first = r.json()["id"]
    job = (await db.execute(select(Job).where(Job.kind == "run_eval"))).scalar_one()
    job.status, job.locked_by, job.heartbeat_at = "running", "worker-old:1", datetime.now(UTC)
    (await db.get(EvalRun, first)).status = "running"  # type: ignore[union-attr]
    await db.commit()

    # Its sessions run in-process, with no job of their own (one of this run, one of another run).
    owner = (await db.execute(select(User.id))).scalars().first()
    sessions = {}
    for run_id in (first, "another-run"):
        project = Project(
            owner_id=owner,
            name="Eval",
            source_type="zip",
            volume_name=f"ca-eval-{run_id}",
            status="ready",
            settings={"kind": "eval", "eval_run_id": run_id},
        )
        db.add(project)
        await db.flush()
        sessions[run_id] = SessionRow(project_id=project.id, mode="build", policy="auto", status="running")
        db.add(sessions[run_id])
    await db.commit()
    ids = {run_id: row.id for run_id, row in sessions.items()}

    # The worker restarts: the job is interrupted and its evaluation run is closed as failed, with its sessions.
    assert [jid for jid, _ in await interrupt_worker(db, "worker-old")] == [job.id]
    db.expire_all()
    assert (await db.get(EvalRun, first)).status == "failed"  # type: ignore[union-attr]
    assert (await db.get(SessionRow, ids[first])).status == "interrupted"  # type: ignore[union-attr]
    assert (await db.get(SessionRow, ids["another-run"])).status == "running"  # type: ignore[union-attr]

    # A run stuck from before this fix (active, dead job) is closed when the next run starts.
    (await db.get(EvalRun, first)).status = "running"  # type: ignore[union-attr]
    await db.commit()
    r = await auth_client.post("/api/v1/evals", json={"profiles": ["hybrid"], "max_usd": "1"})
    assert r.status_code == 201, r.text
    db.expire_all()
    assert (await db.get(EvalRun, first)).status == "failed"  # type: ignore[union-attr]
