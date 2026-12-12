"""A one-shot call whose reply was all hidden reasoning (the token limit ran out while the model was thinking) is
asked again with more room, and the FakeModel's `reasoning: N` step reproduces that reply."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from app.agent.session_turn import reasoned_out, retry_budget
from app.llm.client import LlmResult, ToolCall
from app.llm.fake import FakeModel
from app.llm.pricing import Costs
from app.llm.usage import TokenUsage


def _result(text: str, reasoning: int, calls: list[ToolCall] | None = None) -> LlmResult:
    zero = Decimal(0)
    return LlmResult(
        role="reviewer",
        model_key="m",
        endpoint_id="e",
        tier="open",
        display_name="M",
        text=text,
        tool_calls=calls or [],
        assistant_message={"role": "assistant", "content": text or None},
        finish_reason="length",
        usage=TokenUsage(reasoning=reasoning),
        costs=Costs(zero, zero, zero),
        latency_ms=1,
        ttft_ms=None,
    )


def test_reasoned_out() -> None:
    assert reasoned_out(_result("", 2000))
    assert reasoned_out(_result("  \n", 1))
    assert not reasoned_out(_result("{}", 2000))  # an answer, even a wrong one, goes to the schema check
    assert not reasoned_out(_result("", 0))  # nothing at all is not a reasoning problem
    assert not reasoned_out(_result("", 50, [ToolCall("c1", "finish", "{}", {})]))


def test_retry_budget() -> None:
    assert retry_budget(2000, 16000) == 8000
    assert retry_budget(600, 16000) == 8000  # at least 8000
    assert retry_budget(8000, 16000) == 16000  # four times, capped at the model's limit
    assert retry_budget(8000, 64000) == 32000


def test_fake_reasoning_step(tmp_path: Path) -> None:
    (tmp_path / "s.yaml").write_text(
        "name: default\nroles:\n  reviewer:\n    - reasoning: 3000\n      json: {verdict: approve, issues: []}\n",
        encoding="utf-8",
    )
    fake = FakeModel(tmp_path)
    messages = [{"role": "system", "content": "x"}, {"role": "user", "content": "review"}]
    short = fake.respond(role="reviewer", messages=messages, tools=None, max_tokens=2000)
    assert short.text == "" and short.usage.reasoning == 2000 and short.usage.output == 0
    room = fake.respond(role="reviewer", messages=messages, tools=None, max_tokens=8000)
    assert '"approve"' in room.text and room.usage.reasoning == 3000
    unlimited = fake.respond(role="reviewer", messages=messages, tools=None)
    assert '"approve"' in unlimited.text
