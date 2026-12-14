"""Evaluation runner end to end in demo mode (M9): a tiny dataset, two profiles, real sandboxes, hidden tests.

T1 has a reference solution, so its demo script fixes the bug and the hidden test passes under both profiles.
T2 has none: the agent changes nothing, the repo's own tests still pass (the session's verifier is happy), the hidden
test fails -> a false pass. The frontier_only profile runs on the demo frontier model, so it costs more.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db.models import EvalResult, EvalRun, Project, User
from app.db.models import Session as SessionRow
from app.db.session import get_sessionmaker
from app.evals import runner as runner_mod
from app.evals.estimate import run_estimate
from app.evals.report import render
from app.evals.runner import EvalRunner, fake_script
from app.evals.tasks import load_tasks
from app.registry.registry import get_registry
from app.sandbox.manager import SandboxManager
from tests.integration.test_session_flow import fake_deps

pytestmark = [pytest.mark.integration, pytest.mark.docker]

REPO = {
    "README.md": "# Calc\n",
    "calc.py": "def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n",
    "tests/__init__.py": "",
    "tests/test_calc.py": (
        "import unittest\n\nfrom calc import mul\n\n\nclass CalcTest(unittest.TestCase):\n"
        "    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n"
    ),
    ".agent/agent.yaml": 'test: ["python -m unittest discover -s tests -t . -v"]\n',
}
HIDDEN = {
    "tests/hidden/__init__.py": "",
    "tests/hidden/test_add.py": (
        "import unittest\n\nfrom calc import add\n\n\nclass AddTest(unittest.TestCase):\n"
        "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n"
    ),
}
SOLUTION = {"calc.py": "def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n"}


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


def _dataset(root: Path) -> None:
    _write(root / "evals/fixtures/repos/calc", REPO)
    _write(root / "evals/fixtures/hidden/T1", HIDDEN)
    _write(root / "evals/fixtures/hidden/T2", HIDDEN)
    _write(root / "evals/fixtures/solutions/T1", SOLUTION)
    common = (
        "repo: evals/fixtures/repos/calc\nsetup: []\n"
        'test_command: "python -m unittest discover -s tests/hidden -t . -v"\n'
        "timeout_s: 300\ndifficulty: easy\ntags: [python]\n"
    )
    _write(
        root / "evals/tasks",
        {
            "T1.yaml": 'id: T1\nprompt: "Fix add() in calc.py: it subtracts."\n'
            "hidden_tests: evals/fixtures/hidden/T1\nsolution: evals/fixtures/solutions/T1\n" + common,
            "T2.yaml": 'id: T2\nprompt: "Make add() in calc.py correct."\n'
            "hidden_tests: evals/fixtures/hidden/T2\n" + common,
        },
    )


def test_fake_script_reads_then_writes(tmp_path: Path) -> None:
    _dataset(tmp_path)
    t1, t2 = load_tasks("evals/tasks", root=tmp_path)
    s = fake_script(t1, tmp_path)
    steps = s["roles"]["open_executor"]
    names = [c["name"] for st in steps for c in st.get("tools", [])]
    assert names == ["list_dir", "read_file", "write_file", "finish"]  # read before write (tool rule)
    assert steps[2]["tools"][0]["args"] == {"path": "calc.py", "content": SOLUTION["calc.py"]}
    assert [
        c["name"] for st in fake_script(t2, tmp_path)["roles"]["open_executor"] for c in st.get("tools", [])
    ] == [
        "list_dir",
        "finish",
    ]


async def test_eval_run_demo_mode(tmp_path: Path, admin: User) -> None:
    _dataset(tmp_path)
    tasks = load_tasks("evals/tasks", root=tmp_path)
    assert run_estimate(get_registry(), tasks, ["hybrid", "frontier_only"]) >= 0
    sm = get_sessionmaker()
    async with sm() as db:
        run = EvalRun(
            name="demo",
            dataset="evals/tasks",
            profiles=["hybrid", "frontier_only"],
            limit=10,
            repeats=1,
            max_usd=Decimal("5"),
            summary={"llm_mode": "fake"},
        )
        db.add(run)
        await db.commit()
        run_id = run.id

    manager = SandboxManager()
    try:
        summary = await EvalRunner(run_id, manager=manager, deps_factory=fake_deps, root=tmp_path).run()
    finally:
        async with sm() as db:
            volumes = [p.volume_name for p in (await db.execute(select(Project))).scalars()]
        for v in volumes:
            await manager.remove_volume(v)

    async with sm() as db:
        row = await db.get(EvalRun, run_id)
        results = {
            (r.task_ref, r.profile): r
            for r in (await db.execute(select(EvalResult).where(EvalResult.eval_run_id == run_id))).scalars()
        }
        projects = list((await db.execute(select(Project))).scalars())
    assert row is not None and row.status == "done", row and row.summary
    assert row.summary["llm_mode"] == "fake" and "metrics" in row.summary  # results merged, metadata kept
    assert len(results) == 4 and all(r.status == "done" for r in results.values()), [
        (k, r.status, r.error) for k, r in results.items()
    ]
    for profile in ("hybrid", "frontier_only"):
        t1, t2 = results[("T1", profile)], results[("T2", profile)]
        assert t1.resolved and t1.own_verifier_passed and not t1.false_pass, t1.error
        assert not t2.resolved and t2.own_verifier_passed and t2.false_pass
        assert t1.session_id and t1.cost_usd > 0 and t1.latency_s > 0
    # frontier_only runs the executor on the (pricier) demo frontier model
    assert results[("T1", "frontier_only")].cost_usd > results[("T1", "hybrid")].cost_usd
    assert (
        results[("T1", "frontier_only")].frontier_token_share > results[("T1", "hybrid")].frontier_token_share
    )
    assert all(p.settings["kind"] == "eval" for p in projects) and len(projects) == 4

    m = summary["metrics"]
    assert m["hybrid"]["resolved"] == 1 and m["hybrid"]["tasks"] == 2
    assert m["hybrid"]["false_pass_rate"] == pytest.approx(0.5)
    c = summary["comparisons"][0]
    assert (c["profile_a"], c["profile_b"], c["pairs"], c["both"], c["neither"]) == (
        "hybrid",
        "frontier_only",
        2,
        1,
        1,
    )
    assert c["p_value"] == 1.0 and c["cost_ratio"] < 1
    assert Decimal(row.cost_usd) == sum((r.cost_usd for r in results.values()), Decimal(0))

    text = render(
        {
            "id": run_id,
            "name": "demo",
            "dataset": "evals/tasks",
            "profiles": ["hybrid", "frontier_only"],
            "repeats": 1,
            "max_usd": row.max_usd,
            "estimate_usd": row.estimate_usd,
            "cost_usd": row.cost_usd,
            "llm_mode": "fake",
            "created_at": row.created_at.isoformat(),
            "summary": row.summary,
        },
        [
            {
                "task_ref": r.task_ref,
                "profile": r.profile,
                "status": r.status,
                "resolved": r.resolved,
                "cost_usd": r.cost_usd,
                "false_pass": r.false_pass,
            }
            for r in results.values()
        ],
    )
    assert (
        "## Paired comparison: hybrid vs frontier_only" in text
        and "| T2 | fail" in text
        and "(false pass)" in text
    )


async def test_eval_cost_cap_skips_the_rest(tmp_path: Path, admin: User) -> None:
    _dataset(tmp_path)
    sm = get_sessionmaker()
    async with sm() as db:
        run = EvalRun(
            name="capped",
            dataset="evals/tasks",
            profiles=["hybrid"],
            limit=10,
            repeats=1,
            max_usd=Decimal("0.000001"),  # the first task spends more than this
            summary={},
        )
        db.add(run)
        await db.commit()
        run_id = run.id
    manager = SandboxManager()
    try:
        await EvalRunner(run_id, manager=manager, deps_factory=fake_deps, root=tmp_path).run()
    finally:
        async with sm() as db:
            volumes = [p.volume_name for p in (await db.execute(select(Project))).scalars()]
        for v in volumes:
            await manager.remove_volume(v)
    async with sm() as db:
        rows = list((await db.execute(select(EvalResult).where(EvalResult.eval_run_id == run_id))).scalars())
    by = {r.task_ref: r for r in rows}
    assert by["T1"].status == "done" and by["T2"].status == "skipped" and "cost cap" in (by["T2"].error or "")


async def test_a_timed_out_item_leaves_its_session_stopped(
    tmp_path: Path, admin: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QA 2026-12-14: a task cut off by its time limit left its session "running" for good."""
    _dataset(tmp_path)

    def one_second(*args: object, **kwargs: object) -> list:  # type: ignore[type-arg]
        return [t.model_copy(update={"timeout_s": 1}) for t in load_tasks(*args, **kwargs)][:1]  # type: ignore[arg-type]

    async def hang(payload: dict, deps: object) -> None:  # type: ignore[type-arg]
        await asyncio.sleep(3600)

    monkeypatch.setattr(runner_mod, "load_tasks", one_second)
    monkeypatch.setattr(runner_mod, "run_session_turn", hang)
    sm = get_sessionmaker()
    async with sm() as db:
        run = EvalRun(
            name="timeout",
            dataset="evals/tasks",
            profiles=["hybrid"],
            limit=1,
            repeats=1,
            max_usd=Decimal("5"),
            summary={},
        )
        db.add(run)
        await db.commit()
        run_id = run.id
    manager = SandboxManager()
    try:
        await EvalRunner(run_id, manager=manager, deps_factory=fake_deps, root=tmp_path).run()
    finally:
        async with sm() as db:
            volumes = [p.volume_name for p in (await db.execute(select(Project))).scalars()]
        for v in volumes:
            await manager.remove_volume(v)
    async with sm() as db:
        result = (await db.execute(select(EvalResult).where(EvalResult.eval_run_id == run_id))).scalar_one()
        session = await db.get(SessionRow, result.session_id)
    assert "timed out after 1 s" in (result.error or "")
    assert (
        session is not None and session.status == "stopped" and session.status_reason == "timed out after 1 s"
    )
