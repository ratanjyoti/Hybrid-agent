"""Evaluation runner parts that need no database or sandbox: the response cache and the cost cap (plan 15)."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.agent.session_turn import TurnDeps
from app.core.settings import Settings
from app.evals import runner as runner_module
from app.evals.runner import EvalRunner, Item
from app.llm.client import ModelClient
from app.registry.registry import Registry, get_registry


class _Cache:
    async def get(self, key: str) -> dict[str, Any] | None:
        raise AssertionError("an evaluation run must not read the response cache")

    async def set(self, key: str, value: dict[str, Any], ttl_s: int) -> None:
        raise AssertionError("an evaluation run must not write the response cache")


class _Redis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.data[key] = value

    async def publish(self, channel: str, message: str) -> int:
        return 0


class _Db:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows

    async def __aenter__(self) -> _Db:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def add(self, row: Any) -> None:
        self.rows.append(row)

    async def commit(self) -> None:
        return None


def _runner(redis: _Redis | None = None, rows: list[Any] | None = None) -> EvalRunner:
    registry = Registry(file=get_registry().file, settings=Settings(LLM_MODE="live"), env={})  # type: ignore[call-arg]
    client = ModelClient(registry, response_cache=_Cache())  # what default_deps() builds for user sessions

    def deps() -> TurnDeps:
        return TurnDeps(client=client, router=None, manager=None, sessionmaker=None, redis=redis)  # type: ignore[arg-type]

    async def remove_container(name: str) -> None:
        return None

    store = rows if rows is not None else []
    return EvalRunner(
        "run-1",
        sessionmaker=lambda: _Db(store),  # type: ignore[arg-type,return-value]
        manager=SimpleNamespace(remove_container=remove_container),  # type: ignore[arg-type]
        deps_factory=deps,
        root=Path("."),
    )


def test_evaluation_runs_never_use_the_response_cache(tmp_path: Path) -> None:
    """Plan 5.12 and ADR 0010: repeats stay independent. Live runs kept the session client's Redis cache."""
    runner = _runner()
    assert runner._deps().client.response_cache is None
    runner._scripts_dir = SimpleNamespace(name=str(tmp_path))  # type: ignore[assignment]  # demo mode's scripts
    assert runner._deps().client.response_cache is None


async def test_the_cost_watch_stops_the_session_at_what_is_left() -> None:
    redis = _Redis()
    runner = _runner(redis)
    runner.cost_poll_s = 0
    costs = iter([Decimal("0.10"), Decimal("0.40"), Decimal("0.75")])

    async def cost(session_id: str) -> Decimal:
        return next(costs)

    runner._session_cost = cost  # type: ignore[method-assign]
    assert await runner._stop_at_cap("s1", Decimal("0.70"), redis)
    assert redis.data == {"cancel:s1": "1"}


async def test_a_broken_cost_watch_does_not_stop_the_item() -> None:
    redis = _Redis()
    runner = _runner(redis)

    async def cost(session_id: str) -> Decimal:
        raise ConnectionError("database gone")

    runner._session_cost = cost  # type: ignore[method-assign]
    assert not await runner._stop_at_cap("s1", Decimal("1"), redis)
    assert redis.data == {}


async def test_a_running_item_stops_at_the_runs_cost_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """The cap was checked only between items (ADR 0009), so one item could spend far past it."""
    redis, rows = _Redis(), []
    runner = _runner(redis, rows)
    runner.cost_poll_s = 0
    spent = {"usd": Decimal(0)}

    async def turn(payload: dict[str, Any], deps: TurnDeps) -> None:
        for _ in range(100):  # an agent that keeps spending $0.25 a step until it is stopped
            if redis.data.get("cancel:s1"):
                return
            spent["usd"] += Decimal("0.25")
            await asyncio.sleep(0)

    async def session_cost(session_id: str) -> Decimal:
        return spent["usd"]

    async def imported(item: Item, owner_id: str) -> str:
        return "p1"

    async def started(item: Item, project_id: str) -> tuple[str, dict[str, Any]]:
        return "s1", {}

    async def hidden_tests(item: Item, session_id: str) -> tuple[bool, str]:
        return False, "1 failed"

    async def metrics(session_id: str) -> dict[str, Any]:
        return {"cost_usd": spent["usd"]}

    monkeypatch.setattr(runner_module, "run_session_turn", turn)
    monkeypatch.setattr(runner, "_session_cost", session_cost)
    monkeypatch.setattr(runner, "_import", imported)
    monkeypatch.setattr(runner, "_start_session", started)
    monkeypatch.setattr(runner, "_hidden_tests", hidden_tests)
    monkeypatch.setattr(runner, "_metrics", metrics)
    item = Item(task=SimpleNamespace(id="T1", timeout_s=60), profile="hybrid", repeat=0)  # type: ignore[arg-type]
    cost = await runner._run_item(item, "u1", Decimal("1.00"))
    assert Decimal("1.00") <= cost <= Decimal("1.25")  # without the watch: $25
    [row] = rows
    assert row.status == "done" and "cost cap" in (row.error or "")
