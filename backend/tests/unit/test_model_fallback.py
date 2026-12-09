"""Model fallback details from the live check (ADR 0011): avoided models and stalled streams."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.agent.runner import avoided_endpoints
from app.core.settings import Settings
from app.llm.client import ModelClient, iter_with_idle_limit
from app.llm.fake import FakeModel
from app.registry.registry import NoModelAvailable, Registry
from app.registry.schema import load_registry_file

BACKEND = Path(__file__).resolve().parents[2]
FILE = load_registry_file(BACKEND / "config" / "models.yaml")


def _client() -> ModelClient:
    reg = Registry(file=FILE, settings=Settings(LLM_MODE="fake"), env={})
    return ModelClient(reg, fake=FakeModel(BACKEND / "app" / "llm" / "fake_scripts"))


def test_avoided_models_are_not_selected_again() -> None:
    client = _client()
    exclude = avoided_endpoints(client, ("fake-frontier", "no-such-model"))
    assert exclude == ["fake-frontier"]
    # The planner's only model failed: the frontier role falls back to the open model, with a warning.
    sel = client.registry.select("planner", health={}, exclude=exclude)
    assert sel.model_key == "fake-open" and sel.warning
    # An executor role whose only model failed has nothing left (the orchestrator then escalates).
    with pytest.raises(NoModelAvailable):
        client.registry.select("open_executor", health={}, exclude=avoided_endpoints(client, ("fake-open",)))


async def _stream(gaps: list[float]) -> AsyncIterator[int]:
    for i, gap in enumerate(gaps):
        await asyncio.sleep(gap)
        yield i


async def test_stalled_stream_is_cut_after_the_first_chunk() -> None:
    got: list[int] = []
    with pytest.raises(TimeoutError, match="sent nothing"):
        async for chunk in iter_with_idle_limit(_stream([0.0, 0.0, 0.5]), 0.05):
            got.append(chunk)
    assert got == [0, 1]


async def test_slow_first_chunk_is_allowed() -> None:
    got = [c async for c in iter_with_idle_limit(_stream([0.1, 0.0, 0.0]), 0.05)]
    assert got == [0, 1, 2]
