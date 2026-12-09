"""The final message text is the text that streamed, even when LiteLLM's chunk builder returns it doubled."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.llm.client import LlmRequest, ModelClient
from app.registry.registry import Selection, get_registry


def _chunk(content: str | None) -> Any:
    return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=content))])


async def test_streamed_text_wins_over_doubled_builder_text(monkeypatch: pytest.MonkeyPatch) -> None:
    import litellm

    async def stream() -> Any:
        for piece in ["Sunlight ", "scatters ", "blue light."]:
            yield _chunk(piece)

    async def fake_acompletion(**_: Any) -> Any:
        return stream()

    doubled = "Sunlight scatters blueSunlight scatters blue light."
    built = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=doubled, tool_calls=None, thinking_blocks=None, reasoning_content=None
                ),
                finish_reason="stop",
            )
        ],
        usage=None,
    )
    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    monkeypatch.setattr(litellm, "stream_chunk_builder", lambda chunks, messages=None: built)

    reg = get_registry()
    key, model, ep = reg.endpoint("nim-minimax-m3.1-flash")
    client = ModelClient(reg)
    seen: list[str] = []

    async def on_delta(piece: str) -> None:
        seen.append(piece)

    sel = Selection("ask", "hybrid", key, model, ep)
    res = await client._call_live(
        sel, LlmRequest(role="ask", messages=[{"role": "user", "content": "hi"}]), on_delta
    )
    assert res.text == "Sunlight scatters blue light." == "".join(seen)
    assert res.assistant_message["content"] == res.text


def test_tests_text_is_readable() -> None:
    from app.agent.session_turn import tests_text

    assert tests_text({"exit_code": 0, "passed": 1, "failed": 0, "failing": []}) == "1 passed"
    assert tests_text({"passed": 2, "failed": 1, "failing": ["test_add"]}) == "2 passed, 1 failed (test_add)"
    assert tests_text({"exit_code": 2}) == "failed (exit code 2)"
    assert tests_text({}) == "not run"
