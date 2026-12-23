"""Claude over Anthropic's own Messages API with the official SDK (ADR 0054): the history's conversion, the reply's, and
whole calls through a mock transport. The stream shapes follow Anthropic's Messages streaming events; the client was
checked live on 2026-12-23 (tool call, tool result, prompt cache read, a signed thinking block sent back)."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest

from app.core.settings import Settings
from app.llm import claude
from app.llm.client import (
    LlmError,
    LlmRequest,
    MemoryHealthStore,
    ModelClient,
    classify_error,
    is_out_of_credits,
    is_rate_limit,
    retry_after_s,
)
from app.llm.direct import DirectError
from app.llm.pricing import Costs
from app.llm.usage import TokenUsage
from app.registry.registry import Registry, Selection
from app.registry.schema import Endpoint, load_registry_file
from app.workers import startup

BACKEND = Path(__file__).resolve().parents[2]
FREE = load_registry_file(BACKEND / "config" / "models.free.yaml")
REAL_CHAT = claude.chat
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a file.",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
        },
    }
]
SIGNED = {"type": "thinking", "thinking": "", "signature": "sig-1"}


def _call(cid: str, path: str) -> dict[str, Any]:
    return {
        "id": cid,
        "type": "function",
        "function": {"name": "read_file", "arguments": json.dumps({"path": path})},
    }


# ---------------------------------------------------------------- the history


def test_system_messages_go_to_the_top_with_their_cache_marker() -> None:
    system, messages = claude.to_messages(
        [
            {
                "role": "system",
                "content": [{"type": "text", "text": "Rules", "cache_control": {"type": "ephemeral"}}],
            },
            {"role": "user", "content": "Hi"},
            {"role": "system", "content": "A note"},
        ]
    )
    assert system == [
        {"type": "text", "text": "Rules", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "A note"},
    ]
    assert messages == [{"role": "user", "content": [{"type": "text", "text": "Hi"}]}]


def test_a_tool_turn_keeps_its_thinking_and_its_results_come_first_in_one_user_message() -> None:
    _, messages = claude.to_messages(
        [
            {"role": "user", "content": "Read a.txt and b.txt"},
            {
                "role": "assistant",
                "content": "Reading both.",
                "thinking_blocks": [SIGNED],
                "tool_calls": [_call("toolu_1", "a.txt"), _call("toolu_2", "b.txt")],
            },
            {"role": "tool", "tool_call_id": "toolu_1", "content": "A"},
            {
                "role": "tool",
                "tool_call_id": "toolu_2",
                "content": [{"type": "text", "text": "B", "cache_control": {"type": "ephemeral"}}],
            },
            {"role": "user", "content": "Now compare them."},
        ]
    )
    assert messages[1] == {
        "role": "assistant",
        "content": [
            SIGNED,
            {"type": "text", "text": "Reading both."},
            {"type": "tool_use", "id": "toolu_1", "name": "read_file", "input": {"path": "a.txt"}},
            {"type": "tool_use", "id": "toolu_2", "name": "read_file", "input": {"path": "b.txt"}},
        ],
    }
    assert messages[2] == {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "toolu_1", "content": [{"type": "text", "text": "A"}]},
            {
                "type": "tool_result",
                "tool_use_id": "toolu_2",
                "content": [{"type": "text", "text": "B"}],
                "cache_control": {"type": "ephemeral"},
            },
            {"type": "text", "text": "Now compare them."},
        ],
    }
    assert len(messages) == 3


def test_another_models_history_is_made_valid_for_claude() -> None:
    """After a switch from Gemini (E7): ids Anthropic refuses, a call without a result, a result without its call, broken
    arguments, Google's signature field, an empty reply, and a history that starts with the assistant."""
    _, messages = claude.to_messages(
        [
            {"role": "assistant", "content": "Earlier summary"},
            {"role": "user", "content": "Go on"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {**_call("call/1", "a.txt"), "extra_content": {"google": {"thought_signature": "x"}}},
                    {"id": "", "type": "function", "function": {"name": "read_file", "arguments": "{broken"}},
                    _call("call/1", "c.txt"),
                ],
            },
            {"role": "tool", "tool_call_id": "call/1", "content": "A"},
            {"role": "tool", "tool_call_id": "", "content": "?"},
            {"role": "tool", "tool_call_id": "gone", "content": "lost result"},
            {"role": "assistant", "content": "", "reasoning_content": "hidden"},
            {"role": "user", "content": "  "},
        ]
    )
    assert messages[0] == {"role": "user", "content": [{"type": "text", "text": claude.EMPTY}]}
    calls = messages[3]["content"]
    assert [c["id"] for c in calls] == ["call_1", "toolu_2", "call_1_2"]
    assert calls[1]["input"] == {} and all(set(c) == {"type", "id", "name", "input"} for c in calls)
    results = messages[4]["content"]
    assert [(r.get("tool_use_id"), r.get("is_error", False)) for r in results[:3]] == [
        ("call_1", False),
        ("toolu_2", False),
        ("call_1_2", True),
    ]
    assert results[3] == {"type": "text", "text": "lost result"}
    assert [m["role"] for m in messages] == ["user", "assistant", "user", "assistant", "user"]


def test_tools_are_sent_in_anthropics_format() -> None:
    assert claude.to_tools(TOOLS) == [
        {
            "name": "read_file",
            "description": "Read a file.",
            "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}},
        }
    ]


# ---------------------------------------------------------------- the reply


def _message(*blocks: dict[str, Any], stop: str = "tool_use", **usage: Any) -> dict[str, Any]:
    return {
        "model": "claude-sonnet-5-5",
        "content": list(blocks),
        "stop_reason": stop,
        "usage": {"input_tokens": 10, "output_tokens": 5, **usage},
    }


TOOL_USE = {
    "type": "tool_use",
    "id": "toolu_9",
    "name": "write_file",
    "input": {"path": "a.py", "text": "print("},
}


def test_a_reply_with_thinking_text_and_a_call() -> None:
    reply = claude.from_message(_message(SIGNED, {"type": "text", "text": "Writing."}, TOOL_USE))
    assert (reply.text, reply.finish, reply.thinking_blocks) == ("Writing.", "tool_calls", [SIGNED])
    assert reply.tool_calls == [
        {
            "id": "toolu_9",
            "type": "function",
            "function": {"name": "write_file", "arguments": json.dumps(TOOL_USE["input"])},
        }
    ]


def test_a_call_cut_off_by_the_token_limit_is_not_run() -> None:
    """The SDK fills a cut-off input in as a valid object; the agent must see broken arguments instead."""
    reply = claude.from_message(_message(TOOL_USE, stop="max_tokens"))
    assert reply.finish == "length"
    with pytest.raises(json.JSONDecodeError):
        json.loads(reply.tool_calls[0]["function"]["arguments"])


def test_a_whole_call_before_a_cut_off_thinking_block_is_kept() -> None:
    """Only a call that is the reply's last block can have been cut off by the limit."""
    reply = claude.from_message(_message(TOOL_USE, SIGNED, stop="max_tokens"))
    assert json.loads(reply.tool_calls[0]["function"]["arguments"]) == TOOL_USE["input"]


def test_a_refusal_ends_the_turn_with_nothing_in_it() -> None:
    """Anthropic: leave out what came before a refusal. Half an answer must not pass for the whole one."""
    reply = claude.from_message(_message(SIGNED, {"type": "text", "text": "Part"}, TOOL_USE, stop="refusal"))
    assert (reply.finish, reply.text, reply.tool_calls, reply.thinking_blocks) == (
        "content_filter",
        "",
        [],
        [],
    )


def test_a_reply_that_only_thought_until_the_limit_counts_its_tokens_as_reasoning() -> None:
    """So the agent handles it as running out of room (ADR 0037), not as a wrong, empty answer."""
    reply = claude.from_message(_message(SIGNED, stop="max_tokens", output_tokens=2000))
    assert reply.usage["reasoning_tokens"] == 2000
    assert (
        "reasoning_tokens"
        not in claude.from_message(_message({"type": "text", "text": "x"}, stop="max_tokens")).usage
    )


def test_interleaved_blocks_go_back_in_the_order_they_came() -> None:
    """Claude 5.5 checks each thinking block against all before it: a thinking block between two calls stays there."""
    second = {"type": "thinking", "thinking": "", "signature": "sig-2"}
    call_b = {"type": "tool_use", "id": "toolu_b", "name": "read_file", "input": {"path": "b"}}
    reply = claude.from_message(
        _message(
            SIGNED,
            {"type": "text", "text": "Both."},
            {"type": "tool_use", "id": "toolu_a", "name": "read_file", "input": {"path": "a"}},
            second,
            call_b,
        )
    )
    assert reply.order == ["thinking", "text:5", "tool", "thinking", "tool"]
    turn = {
        "role": "assistant",
        "content": reply.text,
        "tool_calls": reply.tool_calls,
        "thinking_blocks": reply.thinking_blocks,
        claude.ORDER_KEY: reply.order,
    }
    results = [{"role": "tool", "tool_call_id": c["id"], "content": "x"} for c in reply.tool_calls]
    _, messages = claude.to_messages([{"role": "user", "content": "go"}, turn, *results])
    sent = messages[1]["content"]
    assert [(b["type"], b.get("signature") or b.get("id") or b.get("text")) for b in sent] == [
        ("thinking", "sig-1"),
        ("text", "Both."),
        ("tool_use", "toolu_a"),
        ("thinking", "sig-2"),
        ("tool_use", "toolu_b"),
    ]
    # The usual order is not stored; an edited turn (masked text) goes back in the usual order.
    assert claude.from_message(_message(SIGNED, {"type": "text", "text": "x"}, TOOL_USE)).order == []
    _, messages = claude.to_messages(
        [{"role": "user", "content": "go"}, {**turn, "content": "changed"}, *results]
    )
    assert [b["type"] for b in messages[1]["content"]] == [
        "thinking",
        "thinking",
        "text",
        "tool_use",
        "tool_use",
    ]


def test_after_a_server_side_fallback_only_the_new_models_part_counts() -> None:
    reply = claude.from_message(
        _message(
            SIGNED,
            {"type": "tool_use", "id": "toolu_old", "name": "read_file", "input": {"path": "x"}},
            {"type": "fallback", "from": {"model": "claude-sonnet-5-5"}, "to": {"model": "claude-sonnet-5"}},
            {"type": "text", "text": "Done"},
            TOOL_USE,
            iterations=[
                {"type": "message", "input_tokens": 10, "output_tokens": 30},
                {"type": "fallback_message", "input_tokens": 12, "output_tokens": 5},
            ],
        )
    )
    assert [c["id"] for c in reply.tool_calls] == ["toolu_9"] and reply.thinking_blocks == []
    assert reply.usage == {
        "input_tokens": 22,
        "output_tokens": 35,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }


# ---------------------------------------------------------------- whole calls


def _sse(*events: dict[str, Any]) -> bytes:
    return b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events)


def _start(**usage: int) -> dict[str, Any]:
    u = {
        "input_tokens": 20,
        "output_tokens": 1,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }
    message = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-5",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {**u, **usage},
    }
    return {"type": "message_start", "message": message}


def _block(index: int, block: dict[str, Any], *deltas: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"type": "content_block_start", "index": index, "content_block": block},
        *({"type": "content_block_delta", "index": index, "delta": d} for d in deltas),
        {"type": "content_block_stop", "index": index},
    ]


def _end(stop: str, output: int = 40) -> list[dict[str, Any]]:
    return [
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop, "stop_sequence": None},
            "usage": {"output_tokens": output},
        },
        {"type": "message_stop"},
    ]


TOOL_STREAM = _sse(
    _start(cache_read_input_tokens=3000, cache_creation_input_tokens=200),
    *_block(
        0,
        {"type": "thinking", "thinking": "", "signature": ""},
        {"type": "signature_delta", "signature": "sig-1"},
    ),
    *_block(
        1,
        {"type": "text", "text": ""},
        {"type": "text_delta", "text": "Reading "},
        {"type": "text_delta", "text": "a.txt"},
    ),
    *_block(
        2,
        {"type": "tool_use", "id": "toolu_1", "name": "read_file", "input": {}},
        {"type": "input_json_delta", "partial_json": '{"path": '},
        {"type": "input_json_delta", "partial_json": '"a.txt"}'},
    ),
    *_end("tool_use"),
)


class Host:
    """Anthropic's API as a mock transport: answers in order, and keeps the requests."""

    def __init__(self, *answers: tuple[int, bytes, dict[str, str]]) -> None:
        self.answers = list(answers)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        status, body, headers = self.answers.pop(0)
        kind = "text/event-stream" if status == 200 else "application/json"
        return httpx2.Response(status, content=body, headers={"content-type": kind, **headers})

    def body(self, i: int = -1) -> dict[str, Any]:
        return json.loads(self.requests[i].content)


def _http(host: Host) -> Any:
    return anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(host))


async def _chat(host: Host, **kw: Any) -> claude.Reply:
    args: dict[str, Any] = {
        "key": "k",
        "model": "claude-sonnet-5-5",
        "max_tokens": 100,
        "system": [],
        "messages": [{"role": "user", "content": [{"type": "text", "text": "Read a.txt"}]}],
        "tools": claude.to_tools(TOOLS),
        "params": {},
        "idle_s": 5,
        **kw,
    }
    return await REAL_CHAT(**args, http_client=_http(host))


async def test_a_streamed_reply_with_a_tool_call() -> None:
    host = Host((200, TOOL_STREAM, {}))
    pieces: list[str] = []

    async def on_text(t: str) -> None:
        pieces.append(t)

    reply = await _chat(host, on_text=on_text)
    assert pieces == ["Reading ", "a.txt"] and reply.text == "Reading a.txt"
    assert reply.tool_calls[0]["function"] == {"name": "read_file", "arguments": '{"path": "a.txt"}'}
    assert reply.thinking_blocks == [{"type": "thinking", "thinking": "", "signature": "sig-1"}]
    assert reply.usage == {
        "input_tokens": 20,
        "output_tokens": 40,
        "cache_read_input_tokens": 3000,
        "cache_creation_input_tokens": 200,
    }
    request = host.requests[0]
    assert request.headers["authorization"] == "Bearer k" and "anthropic-beta" not in request.headers
    assert host.body()["tool_choice"] == {"type": "auto"} and host.body()["stream"] is True


async def test_the_endpoints_params_and_betas_are_sent() -> None:
    host = Host((200, TOOL_STREAM, {}))
    params = {
        "output_config": {"effort": "medium"},
        "fallbacks": "default",
        "betas": ["server-side-fallback-2026-07-01"],
    }
    await _chat(host, params=params)
    assert "server-side-fallback-2026-07-01" in host.requests[0].headers["anthropic-beta"]
    body = host.body()
    assert (
        body["fallbacks"] == "default"
        and body["output_config"] == {"effort": "medium"}
        and "betas" not in body
    )


def _error(kind: str, message: str) -> bytes:
    return json.dumps({"type": "error", "error": {"type": kind, "message": message}}).encode()


async def test_errors_read_as_the_model_client_expects() -> None:
    limited = Host(
        (
            429,
            _error("rate_limit_error", "Number of requests has exceeded your rate limit"),
            {"retry-after": "7"},
        )
    )
    with pytest.raises(DirectError) as info:
        await _chat(limited)
    assert is_rate_limit(info.value, str(info.value)) and retry_after_s(info.value) == 7.0
    assert classify_error(info.value) == "retry"

    long = Host(
        (400, _error("invalid_request_error", "prompt is too long: 1200000 tokens > 1000000 maximum"), {})
    )
    with pytest.raises(DirectError) as info:
        await _chat(long)
    assert classify_error(info.value) == "context"

    broke = Host(
        (400, _error("invalid_request_error", "Your credit balance is too low to access the API."), {})
    )
    with pytest.raises(DirectError) as info:
        await _chat(broke)
    assert classify_error(info.value) == "endpoint"

    busy = Host(
        (
            200,
            _sse(_start(), {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}),
            {},
        )
    )
    with pytest.raises(DirectError) as info:
        await _chat(busy)
    assert info.value.status_code == 529 and classify_error(info.value) == "retry"


async def test_a_spend_limit_is_no_credits_not_a_rate_limit() -> None:
    """Anthropic sends the account's spend limit as a 429 with an error_code: waiting a minute does not help."""
    body = json.dumps(
        {
            "type": "error",
            "error": {
                "type": "rate_limit_error",
                "message": "You have reached your spend limit.",
                "details": {"error_code": "enforced_spend_limit_reached"},
            },
        }
    ).encode()
    with pytest.raises(DirectError) as info:
        await _chat(Host((429, body, {})))
    text = str(info.value)
    assert "enforced_spend_limit_reached" in text and is_out_of_credits(text)
    assert not is_rate_limit(info.value, text)


async def test_a_stream_without_its_end_is_an_error_and_its_tokens_are_reported() -> None:
    """A cut-off call would look whole (the SDK completes its JSON); the input was billed all the same."""
    cut = _sse(
        _start(cache_creation_input_tokens=900),
        {"type": "content_block_start", "index": 0, "content_block": TOOL_USE | {"input": {}}},
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": '{"pa'},
        },
    )
    seen: dict[str, int] = {}
    with pytest.raises(DirectError) as info:
        await _chat(Host((200, cut, {})), on_usage=lambda usage, _model: seen.update(usage))
    assert info.value.status_code == 502 and claude.billed(info.value)
    assert seen["cache_creation_input_tokens"] == 900 and seen["input_tokens"] == 20


class Guard:
    """A spend guard that writes down what the model client tells it."""

    def __init__(self, refuse: bool = False) -> None:
        self.refuse = refuse
        self.asked: list[str] = []
        self.lost: list[tuple[str, TokenUsage, Costs]] = []

    async def before_paid_call(self, req: LlmRequest, sel: Selection) -> None:
        self.asked.append(sel.endpoint.id)
        if self.refuse:
            raise LlmError("budget_reached", "Your monthly limit of $0.50 is used up.")

    async def lost_spend(self, req: LlmRequest, sel: Selection, usage: TokenUsage, costs: Costs) -> None:
        self.lost.append((sel.endpoint.id, usage, costs))


async def _no_sleep(_s: float) -> None:
    return None


def _claude_client(
    monkeypatch: pytest.MonkeyPatch, host: Host, guard: Guard, max_retries: int = 0
) -> ModelClient:
    async def chat(**kw: Any) -> claude.Reply:
        return await REAL_CHAT(**kw, http_client=_http(host))

    monkeypatch.setattr(claude, "chat", chat)
    registry = Registry(
        file=FREE,
        settings=Settings(LLM_MODE="live"),
        env={"GEMINI_API_KEY": "g", "ANTHROPIC_API_KEY": "secret-a"},
    )
    return ModelClient(
        registry, health=MemoryHealthStore(), spend_guard=guard, max_retries=max_retries, sleep=_no_sleep
    )


async def test_no_paid_call_once_a_budget_is_used_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR 0054: the guard is asked before every paid call, whatever route led to it, and its refusal stands."""
    host = Host((200, TOOL_STREAM, {}))
    guard = Guard(refuse=True)
    client = _claude_client(monkeypatch, host, guard)
    req = LlmRequest(role="frontier_executor", messages=[{"role": "user", "content": "go"}], run_key="r1")
    with pytest.raises(LlmError) as info:
        await client.complete(req)
    assert (
        info.value.code == "budget_reached"
        and guard.asked == ["anthropic-sonnet-5-5"]
        and host.requests == []
    )
    guard.refuse = False
    await client.complete(req)
    assert guard.asked[-1] == "anthropic-sonnet-5-5" and len(host.requests) == 1


async def test_every_paid_attempt_asks_the_guard_retries_too(monkeypatch: pytest.MonkeyPatch) -> None:
    """A broken-off attempt can use the budget up just before its retry."""
    busy = _sse(_start(), {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}})
    host = Host((200, busy, {}), (200, TOOL_STREAM, {}))
    guard = Guard()
    client = _claude_client(monkeypatch, host, guard, max_retries=1)
    req = LlmRequest(
        role="frontier_executor",
        messages=[{"role": "user", "content": "go"}],
        pin_model="claude-sonnet-5-5",
        run_key="r1",
    )
    await client.complete(req)
    assert guard.asked == ["anthropic-sonnet-5-5", "anthropic-sonnet-5-5"] and len(host.requests) == 2
    assert guard.lost == []  # the API answered with an error: not billed


async def test_a_paid_call_that_breaks_off_is_still_charged(monkeypatch: pytest.MonkeyPatch) -> None:
    cut = _sse(_start(cache_creation_input_tokens=1000), *_block(0, {"type": "text", "text": ""}))
    host = Host((200, cut, {}))
    guard = Guard()
    client = _claude_client(monkeypatch, host, guard)
    req = LlmRequest(
        role="frontier_executor",
        messages=[{"role": "user", "content": "go"}],
        pin_model="claude-sonnet-5-5",
        run_key="r1",
    )
    with pytest.raises(LlmError):
        await client.complete(req)
    [(endpoint, usage, costs)] = guard.lost
    assert endpoint == "anthropic-sonnet-5-5" and (usage.input_uncached, usage.cache_write) == (20, 1000)
    # $2 in, $2.50 cache write and $10 out (the 1 token message_start counts) per million tokens
    assert costs.cost_usd == Decimal("0.000040") + Decimal("0.002500") + Decimal("0.000010")


async def test_a_call_that_sonnet_5_answered_costs_sonnet_5s_price(monkeypatch: pytest.MonkeyPatch) -> None:
    """After a server-side fallback Anthropic bills the model that answered: Sonnet 5 reads its cache at $0.20."""
    start = _start(cache_read_input_tokens=10000)
    start["message"]["model"] = "claude-sonnet-5"
    host = Host((200, _sse(start, *_block(0, {"type": "text", "text": "ok"}), *_end("end_turn", 10)), {}))
    client = _claude_client(monkeypatch, host, Guard())
    result = await client.complete(
        LlmRequest(role="frontier_executor", messages=[{"role": "user", "content": "go"}], run_key="r1")
    )
    assert result.endpoint_id == "anthropic-sonnet-5-5"
    # 20 in at $2, 10,000 cache read at $0.20, 10 out at $10 per million tokens
    assert result.costs.cost_usd == Decimal("0.000040") + Decimal("0.002000") + Decimal("0.000100")


async def test_the_model_client_sends_claude_its_history_and_prices_the_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = Host((200, TOOL_STREAM, {}))

    async def chat(**kw: Any) -> claude.Reply:
        return await REAL_CHAT(**kw, http_client=_http(host))

    monkeypatch.setattr(claude, "chat", chat)
    registry = Registry(
        file=FREE,
        settings=Settings(LLM_MODE="live"),
        env={"GEMINI_API_KEY": "g", "ANTHROPIC_API_KEY": "secret-a"},
    )
    client = ModelClient(registry, health=MemoryHealthStore())
    messages = [
        {"role": "system", "content": "Rules", "cache": True},
        {"role": "user", "content": "Read a.txt"},
    ]
    result = await client.complete(LlmRequest(role="frontier_executor", messages=messages, tools=TOOLS))
    assert (result.model_key, result.endpoint_id) == ("claude-sonnet-5-5", "anthropic-sonnet-5-5")
    body = host.body()
    assert body["model"] == "claude-sonnet-5-5" and body["max_tokens"] == 8000
    assert body["system"] == [{"type": "text", "text": "Rules", "cache_control": {"type": "ephemeral"}}]
    assert body["output_config"] == {"effort": "medium"} and body["fallbacks"] == "default"
    assert host.requests[0].headers["authorization"] == "Bearer secret-a"
    assert result.assistant_message["thinking_blocks"] == [
        {"type": "thinking", "thinking": "", "signature": "sig-1"}
    ]
    assert [c.args for c in result.tool_calls] == [{"path": "a.txt"}]
    u = result.usage
    assert (u.input_uncached, u.cache_read, u.cache_write, u.output) == (20, 3000, 200, 40)
    # $2 in, $0.10 cache read, $2.50 cache write, $10 out per million tokens
    assert result.costs.cost_usd == Decimal("0.000040") + Decimal("0.000300") + Decimal("0.000500") + Decimal(
        "0.000400"
    )


# ---------------------------------------------------------------- set-up


def test_client_anthropic_needs_an_anthropic_model() -> None:
    price = {"input": 0, "output": 0}
    Endpoint(id="a", litellm_model="anthropic/claude-haiku-5-5", client="anthropic", price=price)
    with pytest.raises(ValueError, match="needs an anthropic/ model"):
        Endpoint(id="b", litellm_model="gemini/gemini-3.5-flash-lite", client="anthropic", price=price)


async def test_the_sdk_is_loaded_at_start_only_when_a_claude_key_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []
    loaded: list[int] = []

    async def saved_keys() -> None:  # keys saved on the Settings page count too
        loaded.append(1)

    monkeypatch.setattr(claude, "warm_up", lambda: calls.append(1))
    monkeypatch.setattr(startup, "load_saved_keys", saved_keys)
    for env, expected in (({"GEMINI_API_KEY": "g"}, []), ({"ANTHROPIC_API_KEY": "a"}, [1])):
        reg = Registry(file=FREE, settings=Settings(LLM_MODE="live"), env=env)
        monkeypatch.setattr(startup, "get_registry", lambda reg=reg: reg)
        calls.clear()
        await startup.warm_up_claude()
        assert calls == expected
    assert loaded == [1, 1]


async def test_a_call_waits_for_the_sdk_without_holding_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(claude, "_sdk", None)
    monkeypatch.setattr(claude, "_loading", None)
    assert await claude.load_sdk() is anthropic and claude._loading is not None
