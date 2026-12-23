"""CLI (plan section 15):

    docker compose run --rm worker python -m app.evals.run --dataset evals/tasks \
        --profiles hybrid,frontier_only --limit 10 --repeats 1 --max-usd 20

Prints the estimate first. Against real models (LLM_MODE=live) it starts only with `--yes`, which records that the
owner approved the estimate; without it, it stops after printing the estimate. Demo mode (LLM_MODE=fake) needs no
approval. `--report DIR` writes the Markdown report there (the compose file mounts docs/eval_reports at
/eval_reports in the worker).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.core.settings import get_settings
from app.evals.estimate import run_estimate
from app.evals.report import fmt_ratio
from app.evals.tasks import load_tasks

PROFILES = ("hybrid", "frontier_only", "open_only")


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python -m app.evals.run", description="Run an evaluation (plan section 15)."
    )
    p.add_argument("--dataset", default="evals/tasks")
    p.add_argument("--profiles", default="hybrid,frontier_only")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--repeats", type=int, default=1)
    p.add_argument(
        "--max-usd", type=Decimal, required=True, help="cost cap: the run stops when it is reached"
    )
    p.add_argument("--name", default=None)
    p.add_argument(
        "--yes", action="store_true", help="the owner approved the estimate (required for live runs)"
    )
    p.add_argument("--report", default=None, help="folder for the Markdown report")
    args = p.parse_args(argv)
    args.profile_list = [x.strip() for x in args.profiles.split(",") if x.strip()]
    bad = [x for x in args.profile_list if x not in PROFILES]
    if bad or not args.profile_list:
        p.error(f"unknown profile(s): {', '.join(bad) or '(none)'}; use {', '.join(PROFILES)}")
    if args.limit < 1 or args.repeats < 1 or args.max_usd <= 0:
        p.error("--limit, --repeats and --max-usd must be positive")
    return args


def write_report(folder: Path, name: str, text: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(text, encoding="utf-8")
    return path


async def main(argv: list[str] | None = None) -> int:
    from app.db.models import EvalResult, EvalRun
    from app.db.session import get_sessionmaker
    from app.evals.report import render
    from app.evals.runner import EvalRunner
    from app.llm.budget import DbSpendGuard
    from app.llm.client import set_spend_guard
    from app.registry.registry import get_registry

    args = parse(argv)
    set_spend_guard(DbSpendGuard())  # no paid call once a budget is used up, as in the worker (ADR 0054)
    settings = get_settings()
    tasks = load_tasks(args.dataset, args.limit)
    estimate = run_estimate(get_registry(), tasks, args.profile_list, args.repeats)
    print(
        f"{len(tasks)} tasks x {len(args.profile_list)} profiles x {args.repeats} repeats "
        f"in {settings.LLM_MODE} mode. Estimated cost: ${estimate} (cap ${args.max_usd})."
    )
    if settings.LLM_MODE != "fake" and not args.yes:
        print("Not started: a run against real models needs the owner's approval of the estimate (--yes).")
        return 2
    if estimate > args.max_usd:
        print(f"Note: the estimate is above the cap; the run stops at ${args.max_usd} and skips the rest.")

    sm = get_sessionmaker()
    async with sm() as db:
        run = EvalRun(
            name=args.name or f"{'+'.join(args.profile_list)} x{len(tasks)}",
            dataset=args.dataset,
            profiles=args.profile_list,
            # What runs, as the API stores it: a smaller dataset has fewer tasks than --limit.
            limit=len(tasks),
            repeats=args.repeats,
            max_usd=args.max_usd,
            estimate_usd=estimate,
            summary={"llm_mode": settings.LLM_MODE, "source": "cli"},
        )
        db.add(run)
        await db.commit()
        run_id = run.id
    print(f"Run {run_id} started.")
    summary = await EvalRunner(run_id).run()
    for profile, m in (summary.get("metrics") or {}).items():
        print(
            f"  {profile}: {m['resolved']}/{m['tasks']} resolved, ${m['cost_usd']:.4f}, "
            f"false passes {m['false_pass_rate'] * 100:.0f} %"
        )
    for c in summary.get("comparisons") or []:
        print(
            f"  {c['profile_a']} vs {c['profile_b']}: diff {c['diff'] * 100:+.1f} points, "
            f"McNemar p={c['p_value']:.4f}, cost ratio {fmt_ratio(c['cost_ratio'])}"
        )
    if args.report:
        from sqlalchemy import select

        async with sm() as db:
            row = await db.get(EvalRun, run_id)
            assert row is not None
            results = list(
                (await db.execute(select(EvalResult).where(EvalResult.eval_run_id == run_id))).scalars()
            )
        data: dict[str, Any] = {
            "id": row.id,
            "name": row.name,
            "dataset": row.dataset,
            "profiles": list(row.profiles),
            "repeats": row.repeats,
            "max_usd": row.max_usd,
            "estimate_usd": row.estimate_usd,
            "cost_usd": row.cost_usd,
            "llm_mode": settings.LLM_MODE,
            "created_at": row.created_at.isoformat(),
            "summary": row.summary,
        }
        res = [
            {
                "task_ref": r.task_ref,
                "profile": r.profile,
                "status": r.status,
                "resolved": r.resolved,
                "cost_usd": r.cost_usd,
                "false_pass": r.false_pass,
            }
            for r in results
        ]
        name = f"{row.created_at:%Y-%m-%d}-{settings.LLM_MODE}-{row.id[-6:].lower()}.md"
        path = await asyncio.to_thread(write_report, Path(args.report), name, render(data, res))
        print(f"Report: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
