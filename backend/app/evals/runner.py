"""Evaluation runner (plan section 15).

For each (repeat, task, profile): import the task repo into a fresh project, run one Build session with plans
auto-approved, copy in the hidden tests, run the test command and store an `eval_results` row. A false pass is a
session whose own verifier passed while the hidden tests fail. The run stops at `max_usd`: the rest is skipped.

The runner calls the session turn in-process (no job queue), so the CLI and the `run_eval` job behave the same.
In demo mode (LLM_MODE=fake) each task gets a generated script that applies the task's reference solution.
"""

from __future__ import annotations

import asyncio
import io
import tempfile
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent import control
from app.agent.session_turn import TurnDeps, default_deps, run_session_turn
from app.core.ids import new_id
from app.core.logging import get_logger
from app.core.settings import get_settings
from app.db.models import Escalation, EvalResult, EvalRun, LlmCall, Message, Project, Task, User, Verification
from app.db.models import Session as SessionRow
from app.evals import stats
from app.evals.tasks import EvalTask, evals_root, load_tasks, read_tree, resolve
from app.events.writer import EventWriter
from app.llm.client import ModelClient
from app.llm.fake import FakeModel
from app.sandbox.manager import SandboxManager, session_container_name
from app.sandbox.session_ops import open_sandbox
from app.sandbox.workspace import Workspace

log = get_logger(__name__)

TEST_TIMEOUT_S = 600
SETUP_TIMEOUT_S = 900
OUTPUT_TAIL = 4000
COST_POLL_S = 5.0  # how often a running item's spending is compared with what is left of the run's cap


@dataclass(frozen=True)
class Item:
    task: EvalTask
    profile: str
    repeat: int


def fake_script(task: EvalTask, root: Path | None = None) -> dict[str, Any]:
    """Demo-mode script for a task: read the files the reference solution changes, write them, finish."""
    files = read_tree(resolve(task.solution, root)) if task.solution else {}
    repo = read_tree(resolve(task.repo, root))
    reads = [{"name": "read_file", "args": {"path": p}} for p in files if p in repo]
    writes = [
        {"name": "write_file", "args": {"path": p, "content": data.decode("utf-8")}}
        for p, data in files.items()
    ]
    steps: list[dict[str, Any]] = [
        {"say": "Reading the code first.", "tools": [{"name": "list_dir", "args": {"path": "."}}]}
    ]
    if reads:
        steps.append({"tools": reads})
    if writes:
        steps.append({"say": "Making the change.", "tools": writes})
    steps.append(
        {
            "tools": [
                {
                    "name": "finish",
                    "args": {"status": "done", "summary": f"Applied the change for {task.id}."},
                }
            ]
        }
    )
    task_type = "bugfix" if "fix" in task.prompt.lower() else "feature"
    return {
        "name": f"eval-{task.id}",
        "roles": {
            "small": [{"say": f"Eval {task.id}"}],
            "intake": [
                {
                    "json": {
                        "type": task_type,
                        "needs_plan": False,
                        "risk_tags": [],
                        "est_files": max(1, len(files)),
                        "hard": task.difficulty == "hard",
                        "summary": task.prompt[:200],
                    }
                }
            ],
            "open_executor": steps,
            "frontier_executor": steps,
            "cheap_executor": steps,
            "rescue": steps,
            "reviewer": [{"json": {"verdict": "approve", "issues": []}}],
            "default": [{"say": "OK."}],
        },
    }


class EvalRunner:
    def __init__(
        self,
        run_id: str,
        *,
        sessionmaker: async_sessionmaker[AsyncSession] | None = None,
        manager: SandboxManager | None = None,
        deps_factory: Callable[[], TurnDeps] | None = None,
        root: Path | None = None,
    ) -> None:
        from app.db.session import get_sessionmaker
        from app.sandbox.manager import get_manager

        self.run_id = run_id
        self.sessionmaker = sessionmaker or get_sessionmaker()
        self.manager = manager or get_manager()
        self.deps_factory = deps_factory or default_deps
        self.root = root or evals_root()
        self.fake = get_settings().LLM_MODE == "fake"
        self._scripts_dir: tempfile.TemporaryDirectory[str] | None = None
        self.cache_volume: str | None = None
        self.cost_poll_s = COST_POLL_S

    # ------------------------------------------------------------------ run
    async def run(self) -> dict[str, Any]:
        async with self.sessionmaker() as db:
            run = await db.get(EvalRun, self.run_id)
            if run is None:
                raise LookupError(f"No eval run {self.run_id}")
            run.status = "running"
            await db.commit()
            profiles, repeats, max_usd = list(run.profiles), run.repeats, Decimal(run.max_usd)
            tasks = load_tasks(run.dataset, run.limit, self.root)
            owner_id = await self._owner(db)
        items = [Item(t, p, r) for r in range(repeats) for t in tasks for p in profiles]
        spent = Decimal(0)
        try:
            if self.fake:
                self._write_fake_scripts(tasks)
            if cache := get_settings().EVAL_CACHE_VOLUME:
                # Every item installs the same fixture dependencies: share one download cache across the run.
                self.cache_volume = await self.manager.ensure_cache_volume(cache)
            for item in items:
                if await self._cancelled():
                    await self._record_skip(item, "cancelled")
                    continue
                if spent >= max_usd:
                    await self._record_skip(item, f"cost cap of ${max_usd} reached")
                    continue
                cost = await self._run_item(item, owner_id, max_usd - spent)
                spent += cost
                async with self.sessionmaker() as db:
                    run = await db.get(EvalRun, self.run_id)
                    if run is not None:
                        run.cost_usd = spent
                        await db.commit()
            summary = await self.summarise()
            async with self.sessionmaker() as db:
                run = await db.get(EvalRun, self.run_id)
                if run is not None:
                    run.status = "cancelled" if run.status == "cancelling" else "done"
                    run.summary = {**(run.summary or {}), **summary}  # keep llm_mode, source and owner
                    run.cost_usd = spent
                    await db.commit()
            return summary
        except Exception as exc:
            async with self.sessionmaker() as db:
                run = await db.get(EvalRun, self.run_id)
                if run is not None:
                    run.status = "failed"
                    run.summary = {**(run.summary or {}), "error": f"{type(exc).__name__}: {exc}"[:2000]}
                    await db.commit()
            raise
        finally:
            if self._scripts_dir is not None:
                self._scripts_dir.cleanup()

    async def _owner(self, db: AsyncSession) -> str:
        """The run's owner, else the first user (single-user app: the admin)."""
        run = await db.get(EvalRun, self.run_id)
        owner = (run.summary or {}).get("owner_id") if run else None
        if owner and await db.get(User, owner) is not None:
            return str(owner)
        user = (await db.execute(select(User).order_by(User.created_at).limit(1))).scalar_one_or_none()
        if user is None:
            raise LookupError("No user to own the eval projects; sign in once first")
        return user.id

    async def _cancelled(self) -> bool:
        async with self.sessionmaker() as db:
            run = await db.get(EvalRun, self.run_id)
            return run is None or run.status in {"cancelling", "cancelled"}

    def _write_fake_scripts(self, tasks: list[EvalTask]) -> None:
        self._scripts_dir = tempfile.TemporaryDirectory(prefix="ca-eval-scripts-")
        for t in tasks:
            path = Path(self._scripts_dir.name) / f"eval-{t.id}.yaml"
            path.write_text(yaml.safe_dump(fake_script(t, self.root), sort_keys=False), encoding="utf-8")

    def _deps(self) -> TurnDeps:
        deps = self.deps_factory()
        # Evaluation runs never answer from the response cache (plan 5.12, ADR 0010): repeats stay independent.
        deps.client.response_cache = None
        if self._scripts_dir is not None:
            scripts = [Path(get_settings().FAKE_SCRIPTS_DIR), Path(self._scripts_dir.name)]
            deps.client = ModelClient(
                registry=deps.client.registry,
                health=deps.client.health,
                bucket=deps.client.bucket,
                fake=FakeModel(scripts),
            )
        return deps

    async def _record_skip(self, item: Item, reason: str) -> None:
        async with self.sessionmaker() as db:
            db.add(
                EvalResult(
                    eval_run_id=self.run_id,
                    task_ref=item.task.id,
                    profile=item.profile,
                    repeat=item.repeat,
                    status="skipped",
                    error=reason,
                )
            )
            await db.commit()

    # ------------------------------------------------------------------ one task
    async def _import(self, item: Item, owner_id: str) -> str:
        files = read_tree(resolve(item.task.repo, self.root))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in files.items():
                zf.writestr(name, data)
        pid = new_id()
        ws = Workspace(self.manager, pid)
        with tempfile.TemporaryDirectory(prefix="ca-eval-") as tmp:
            zip_path = Path(tmp) / "repo.zip"
            zip_path.write_bytes(buf.getvalue())
            result = await ws.import_zip(str(zip_path))
        async with self.sessionmaker() as db:
            run = await db.get(EvalRun, self.run_id)
            db.add(
                Project(
                    id=pid,
                    owner_id=owner_id,
                    name=f"Eval {run.name if run else ''}: {item.task.id} {item.profile} #{item.repeat + 1}"[
                        :200
                    ],
                    source_type="zip",
                    volume_name=ws.volume,
                    status="ready",
                    default_branch=result.default_branch,
                    settings={
                        "kind": "eval",
                        "eval_run_id": self.run_id,
                        "routing_profile": item.profile,
                        "cache_volume": self.cache_volume,
                        "verify_detected": result.verify.to_dict(),
                        "languages": result.verify.languages,
                        "file_count": result.file_count,
                        "imported_head": result.head,
                    },
                )
            )
            await db.commit()
        return pid

    async def _start_session(self, item: Item, project_id: str) -> tuple[str, dict[str, Any]]:
        text = f"[fake:eval-{item.task.id}] {item.task.prompt}" if self.fake else item.task.prompt
        content = {"text": text, "mode": "build", "policy": "auto", "mentions": []}
        async with self.sessionmaker() as db:
            session = SessionRow(
                project_id=project_id,
                title=f"{item.task.id} ({item.profile})",
                mode="build",
                policy="auto",
                auto_approve_plans=True,
                status="running",
            )
            db.add(session)
            await db.flush()
            message = Message(session_id=session.id, role="user", content=content)
            db.add(message)
            await db.flush()
            writer = EventWriter(session.id)
            staged = await writer.stage(
                db, "message.created", {"message_id": message.id, "role": "user", "content": content}
            )
            await db.commit()
            await writer.publish(staged)
            payload = {
                "session_id": session.id,
                "message_id": message.id,
                "mode": "build",
                "policy": "auto",
                "first": True,
            }
            return session.id, payload

    async def _hidden_tests(self, item: Item, session_id: str) -> tuple[bool, str]:
        sb = await open_sandbox(session_id, self.manager)
        hidden = read_tree(resolve(item.task.hidden_tests, self.root))
        await self.manager.put_files(sb.container, sb.root, hidden)
        script = " && ".join([*item.task.setup, item.task.test_command])
        res = await self.manager.exec(
            sb.container, ["bash", "-lc", script], workdir=sb.root, timeout_s=SETUP_TIMEOUT_S + TEST_TIMEOUT_S
        )
        out = (res.stdout + ("\n" + res.stderr if res.stderr else "")).strip()
        return res.exit_code == 0, out[-OUTPUT_TAIL:]

    async def _session_cost(self, session_id: str) -> Decimal:
        query = select(func.coalesce(func.sum(LlmCall.cost_usd), 0)).where(LlmCall.session_id == session_id)
        async with self.sessionmaker() as db:
            return Decimal((await db.execute(query)).scalar_one())

    async def _stop_at_cap(self, session_id: str, left: Decimal, redis: Any) -> bool:
        """Stop a running item once its session has spent what is left of the run's cap; True when it did. The cap is
        also checked between items, but one item alone could otherwise spend far past it. Spending is read every
        `cost_poll_s` seconds, so an item may still go over by the calls of one interval."""
        try:
            while True:  # polled: spending is written to llm_calls by the session, not signalled
                if await self._session_cost(session_id) >= left:
                    await control.request_stop(redis, session_id)
                    break
                await asyncio.sleep(self.cost_poll_s)
        except Exception as exc:  # the check between items still applies
            log.warning("eval.cost_watch_failed", error_type=type(exc).__name__)
            return False
        log.info("eval.item_cost_cap", session_id=session_id, left=str(left))
        return True

    async def _run_item(self, item: Item, owner_id: str, left: Decimal | None = None) -> Decimal:
        """One task under one profile. `left`: what is left of the run's cost cap; the item is stopped there."""
        started = time.monotonic()
        session_id: str | None = None
        error: str | None = None
        resolved = False
        output = ""
        try:
            project_id = await self._import(item, owner_id)
            session_id, payload = await self._start_session(item, project_id)
            deps = self._deps()
            watch: asyncio.Task[bool] | None = None
            if left is not None:
                watch = asyncio.create_task(self._stop_at_cap(session_id, left, deps.redis))
            try:
                await asyncio.wait_for(run_session_turn(payload, deps), timeout=item.task.timeout_s)
            except TimeoutError:
                await control.request_stop(deps.redis, session_id)
                error = f"timed out after {item.task.timeout_s} s"
                # wait_for cancelled the turn before it could set its end status, so the session said "running"
                # for good (QA 2026-12-14). A worker job has the janitor for this; an evaluation item does not.
                events = EventWriter(session_id, sessionmaker=deps.sessionmaker, redis=deps.redis)
                await control.set_session_status(deps.sessionmaker, events, session_id, "stopped", error)
            finally:
                capped = watch is not None and watch.done() and not watch.cancelled() and watch.result()
                if watch is not None:
                    watch.cancel()
            if capped and error is None:
                error = f"stopped at the run's cost cap (${left} was left)"
            resolved, output = await self._hidden_tests(item, session_id)
        except Exception as exc:  # one broken task must not end the run
            log.warning(
                "eval.item_failed", task=item.task.id, profile=item.profile, error_type=type(exc).__name__
            )
            error = f"{type(exc).__name__}: {exc}"[:2000]
        latency = time.monotonic() - started
        if session_id:
            await self.manager.remove_container(session_container_name(session_id))
        metrics = await self._metrics(session_id) if session_id else {}
        own = bool(metrics.get("own_verifier_passed"))
        cost = Decimal(metrics.get("cost_usd", 0))
        async with self.sessionmaker() as db:
            db.add(
                EvalResult(
                    eval_run_id=self.run_id,
                    task_ref=item.task.id,
                    profile=item.profile,
                    repeat=item.repeat,
                    status="error" if error and not session_id else "done",
                    resolved=resolved,
                    own_verifier_passed=own,
                    cost_usd=cost,
                    latency_s=round(latency, 2),
                    escalations=int(metrics.get("escalations", 0)),
                    frontier_token_share=float(metrics.get("frontier_token_share", 0.0)),
                    false_pass=own and not resolved,
                    session_id=session_id,
                    error=error if error else (None if resolved else output[-2000:] or None),
                )
            )
            await db.commit()
        log.info("eval.item", task=item.task.id, profile=item.profile, resolved=resolved, cost=str(cost))
        return cost

    async def _metrics(self, session_id: str) -> dict[str, Any]:
        async with self.sessionmaker() as db:
            cost = (
                await db.execute(
                    select(func.coalesce(func.sum(LlmCall.cost_usd), 0)).where(
                        LlmCall.session_id == session_id
                    )
                )
            ).scalar_one()
            tokens = LlmCall.input_uncached + LlmCall.cache_read + LlmCall.cache_write + LlmCall.output_tokens
            rows = (
                await db.execute(
                    select(LlmCall.tier, func.coalesce(func.sum(tokens), 0))
                    .where(LlmCall.session_id == session_id)
                    .group_by(LlmCall.tier)
                )
            ).all()
            total = sum(int(n) for _, n in rows)
            frontier = sum(int(n) for tier, n in rows if tier == "frontier")
            escalations = (
                await db.execute(
                    select(func.count())
                    .select_from(Escalation)
                    .join(Task, Task.id == Escalation.task_id)
                    .where(Task.session_id == session_id)
                )
            ).scalar_one()
            # The session's own verdict: its last test or acceptance check passed and no task failed.
            last = (
                await db.execute(
                    select(Verification.status)
                    .join(Task, Task.id == Verification.task_id)
                    .where(Task.session_id == session_id, Verification.stage.in_(("test", "acceptance")))
                    .order_by(Verification.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            failed_tasks = (
                await db.execute(
                    select(func.count())
                    .select_from(Task)
                    .where(Task.session_id == session_id, Task.status != "passed")
                )
            ).scalar_one()
        return {
            "cost_usd": cost,
            "frontier_token_share": frontier / total if total else 0.0,
            "escalations": int(escalations),
            "own_verifier_passed": last == "passed" and failed_tasks == 0,
        }

    # ------------------------------------------------------------------ summary
    async def summarise(self) -> dict[str, Any]:
        return await summarise_run(self.sessionmaker, self.run_id)


async def summarise_run(sessionmaker: async_sessionmaker[AsyncSession], run_id: str) -> dict[str, Any]:
    """Metrics per profile and paired comparisons of the first profile against each other one."""
    async with sessionmaker() as db:
        run = await db.get(EvalRun, run_id)
        results = list(
            (await db.execute(select(EvalResult).where(EvalResult.eval_run_id == run_id))).scalars()
        )
    if run is None:
        return {}
    rows = [
        stats.ResultRow(
            profile=r.profile,
            status=r.status,
            resolved=r.resolved,
            cost_usd=float(r.cost_usd),
            latency_s=float(r.latency_s),
            escalations=r.escalations,
            frontier_token_share=float(r.frontier_token_share),
            false_pass=r.false_pass,
        )
        for r in results
    ]
    profiles = list(run.profiles)
    metrics = {p: stats.profile_metrics(p, rows).to_dict() for p in profiles}
    by_key = {(r.task_ref, r.repeat, r.profile): r for r in results if r.status == "done"}
    comparisons = []
    for other in profiles[1:]:
        a, b = profiles[0], other
        pairs = [
            stats.Pair(
                task=f"{task}#{rep}",
                a_resolved=ra.resolved,
                b_resolved=rb.resolved,
                a_cost=float(ra.cost_usd),
                b_cost=float(rb.cost_usd),
            )
            for (task, rep, prof), ra in sorted(by_key.items())
            if prof == a and (rb := by_key.get((task, rep, b))) is not None
        ]
        comparisons.append(stats.compare(a, b, pairs).to_dict())
    return {
        "metrics": metrics,
        "comparisons": comparisons,
        "computed_at": datetime.now(UTC).isoformat(),
    }
