"""The client without LiteLLM (ADR 0048), on replies recorded from Google's OpenAI-compatible interface on 2026-12-21."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.core.settings import Settings
from app.llm import direct
from app.llm.client import (
    LlmError,
    LlmRequest,
    MemoryHealthStore,
    ModelClient,
    StalledEndpoint,
    classify_error,
    is_out_of_credits,
    is_rate_limit,
    retry_after_s,
)
from app.registry.registry import Registry
from app.registry.schema import load_registry_file

BACKEND = Path(__file__).resolve().parents[2]
FREE = load_registry_file(BACKEND / "config" / "models.free.yaml")
GOOGLE = "https://generativelanguage.googleapis.com/v1beta/openai"
SIGNED = {"google": {"thought_signature": "EqMBCqAB"}}
REAL_CHAT = direct.chat
ASK = [{"role": "user", "content": "Read a.txt and b.txt"}]


def _call(path: str, cid: str, **more: Any) -> dict[str, Any]:
    fn = {"name": "read_file", "arguments": json.dumps({"path": path})}
    return {**more, "function": fn, "id": cid, "type": "function"}


def _chunk(
    delta: dict[str, Any], out: int = 18, total: int = 95, finish: str | None = None
) -> dict[str, Any]:
    choice: dict[str, Any] = {"delta": {"role": "assistant", **delta}, "index": 0}
    if finish:
        choice["finish_reason"] = finish
    return {
        "choices": [choice],
        "usage": {"completion_tokens": out, "prompt_tokens": 77, "total_tokens": total},
    }


TWO_CALLS = [
    _chunk({"tool_calls": [_call("a.txt", "call_1", extra_content=SIGNED)]}),
    _chunk({"tool_calls": [_call("b.txt", "call_2")]}, 36, 98),
    _chunk({}, 36, 233, "stop"),
]
TEXT = [_chunk({"content": "App\u2028"}), _chunk({"content": "les"}), _chunk({}, 2, 142, "stop")]


def _sse(events: list[dict[str, Any]]) -> bytes:
    lines = [f"data: {json.dumps(e, ensure_ascii=False)}\r\n\r\n" for e in events]
    return "".join([*lines, "data: [DONE]\r\n\r\n"]).encode()


def _refusal(quota: str, value: str, delay: str) -> bytes:
    violation = {"quotaId": f"GenerateRequests{quota}PerProjectPerModel-FreeTier", "quotaValue": value}
    details = [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [violation]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay},
    ]
    message = "You exceeded your current quota, please check your plan and billing details."
    return json.dumps([{"error": {"code": 429, "message": message, "details": details}}]).encode()


BUSY = json.dumps(
    [{"error": {"code": 503, "message": "This model is currently experiencing high demand."}}]
).encode()


class Host:
    """Answers in turn, and keeps what it was sent."""

    def __init__(self, *answers: tuple[int, bytes] | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer[0], content=answer[1])

    def body(self, i: int = -1) -> dict[str, Any]:
        return json.loads(self.requests[i].content)  # type: ignore[no-any-return]


async def _chat(host: Host, messages: list[dict[str, Any]] = ASK, **kw: Any) -> direct.Reply:
    body = {"model": "m", "messages": messages}
    return await direct.chat(
        base=GOOGLE, key="k", body=body, idle_s=5, transport=httpx.MockTransport(host), **kw
    )


async def test_parallel_tool_calls_keep_their_signature() -> None:
    host = Host((200, _sse(TWO_CALLS)), (200, _sse(TEXT)))
    reply = await _chat(host)
    assert [json.loads(c["function"]["arguments"]) for c in reply.tool_calls] == [
        {"path": "a.txt"},
        {"path": "b.txt"},
    ]
    assert [c.get("extra_content") for c in reply.tool_calls] == [SIGNED, None]
    assert reply.finish == "tool_calls"  # Google says "stop"
    # 233 tokens in all: 77 asked, 36 answered, the rest was thinking
    assert reply.usage["completion_tokens"] == 156
    assert reply.usage["completion_tokens_details"]["reasoning_tokens"] == 120

    history = [*ASK, {"role": "assistant", "content": None, "tool_calls": reply.tool_calls}]
    pieces: list[str] = []

    async def on_text(piece: str) -> None:
        pieces.append(piece)

    assert (await _chat(host, history, on_text=on_text)).text == "App\u2028les" == "".join(pieces)
    assert host.body()["messages"][1]["tool_calls"] == reply.tool_calls
    assert host.requests[0].headers["authorization"] == "Bearer k"
    assert str(host.requests[0].url) == f"{GOOGLE}/chat/completions"


async def test_another_models_history_gets_the_signature_google_accepts() -> None:
    history = [
        *ASK,
        {"role": "assistant", "tool_calls": [_call("a", "1"), _call("b", "2")], "thinking_blocks": [1]},
    ]
    host = Host((200, _sse(TEXT)))
    await _chat(host, history)
    sent = host.body()["messages"][1]
    assert [c.get("extra_content") for c in sent["tool_calls"]] == [direct.NO_SIGNATURE, None]
    assert "thinking_blocks" not in sent
    assert "extra_content" not in history[1]["tool_calls"][0]  # the caller's history stays as it was
    assert direct.outgoing(history, google=False)[1]["tool_calls"] == history[1]["tool_calls"]


async def test_tool_calls_in_pieces_by_index() -> None:
    """The way OpenAI and most other hosts stream them."""
    first = {"index": 0, "id": "c1", "function": {"name": "read_file", "arguments": ""}}
    second = {"index": 1, "id": "c2", "function": {"name": "search", "arguments": "{}"}}
    parts = [
        [first],
        [{"index": 0, "function": {"arguments": '{"path":'}}],
        [second],
        [{"index": 0, "function": {"arguments": ' "x"}'}}],
    ]
    events = [*(_chunk({"tool_calls": p}) for p in parts), _chunk({}, finish="tool_calls")]
    reply = await _chat(Host((200, _sse(events))))
    assert [(c["id"], c["function"]["name"], c["function"]["arguments"]) for c in reply.tool_calls] == [
        ("c1", "read_file", '{"path": "x"}'),
        ("c2", "search", "{}"),
    ]


async def test_errors_read_right() -> None:
    async def error(answer: tuple[int, bytes] | Exception) -> BaseException:
        with pytest.raises(Exception) as err:
            await _chat(Host(answer))
        return err.value

    minute = await error((429, _refusal("PerMinute", "5", "24s")))
    assert is_rate_limit(minute, str(minute)) and retry_after_s(minute) == 24
    assert "5 (GenerateRequestsPerMinute" in str(minute)
    day = await error((429, _refusal("PerDay", "20", "3600s")))
    assert is_out_of_credits(str(day)) and classify_error(day) == "endpoint" and "(20 a day)" in str(day)
    busy = await error((503, BUSY))
    assert classify_error(busy) == "retry" and "high demand" in str(busy)
    assert classify_error(await error((400, b'{"error": {"message": "bad schema"}}'))) == "bad_request"
    too_long = b'{"error": {"message": "exceeds the maximum context length"}}'
    assert classify_error(await error((400, too_long))) == "context"
    assert classify_error(await error((403, b"<html>no</html>"))) == "endpoint"
    assert isinstance(await error(httpx.ReadTimeout("slow")), direct.NothingReceived)
    assert classify_error(await error(httpx.ConnectError("no route"))) == "retry"
    cut_off = await error((200, _sse(TWO_CALLS[:1])))
    assert classify_error(cut_off) == "retry" and "stopped in the middle" in str(cut_off)
    in_stream = await error((200, _sse([TEXT[0], json.loads(BUSY)[0]])))
    assert classify_error(in_stream) == "retry"


def test_googles_requests_per_minute_are_not_an_empty_account() -> None:
    """Through LiteLLM the raw text arrives, for the local app with a Gemini key."""
    text = "You exceeded your current quota ... quotaId: GenerateRequestsPerMinutePerProjectPerModel-FreeTier"
    assert not is_out_of_credits(text)
    assert is_out_of_credits(text.replace("PerMinute", "PerDay"))


def _client(monkeypatch: pytest.MonkeyPatch, host: Host) -> tuple[ModelClient, list[float]]:
    sleeps: list[float] = []

    async def chat(**kw: Any) -> direct.Reply:
        return await REAL_CHAT(**kw, transport=httpx.MockTransport(host))

    async def sleep(s: float) -> None:
        sleeps.append(s)

    monkeypatch.setattr(direct, "chat", chat)
    registry = Registry(file=FREE, settings=Settings(LLM_MODE="live"), env={"GEMINI_API_KEY": "secret-key"})
    return ModelClient(registry, health=MemoryHealthStore(), sleep=sleep), sleeps


async def test_a_busy_big_model_is_left_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    host = Host((503, BUSY), (200, _sse(TWO_CALLS)))
    client, sleeps = _client(monkeypatch, host)
    tools = [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object"}}}]
    result = await client.complete(LlmRequest(role="advisor", messages=ASK, tools=tools))
    assert [json.loads(r.content)["model"] for r in host.requests] == [
        "gemini-4-hydrogen",
        "gemini-3.5-flash-lite",
    ]
    assert result.model_key == "gemini-3.5-flash-lite" and not sleeps
    assert [c.args for c in result.tool_calls] == [{"path": "a.txt"}, {"path": "b.txt"}]
    assert (result.usage.output, result.usage.reasoning) == (36, 120) and result.costs.cost_usd == 0
    assert result.costs.list_cost_usd > 0
    body = host.body()
    assert body["reasoning_effort"] == "medium" and body["stream_options"] == {"include_usage": True}
    assert set(body) == {
        *(
            "model",
            "messages",
            "stream",
            "stream_options",
            "max_tokens",
            "tools",
            "tool_choice",
            "reasoning_effort",
        )
    }  # nothing meant for LiteLLM, and no key


async def test_a_silent_host_is_left_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    client, sleeps = _client(monkeypatch, Host(httpx.ReadTimeout("slow"), (200, _sse(TEXT))))
    assert (
        await client.complete(LlmRequest(role="advisor", messages=ASK))
    ).model_key == "gemini-3.5-flash-lite"
    assert not sleeps
    client, _ = _client(monkeypatch, Host(httpx.ReadTimeout("slow")))
    with pytest.raises(LlmError, match="StalledEndpoint") as err:
        await client.complete(LlmRequest(role="advisor", messages=ASK, pin_model="gemini-4-hydrogen"))
    assert err.value.code == "model_unavailable"
    assert StalledEndpoint.__mro__[1] is TimeoutError


async def test_when_every_model_is_busy_it_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    host = Host(*[(503, BUSY)] * 20)
    client, sleeps = _client(monkeypatch, host)
    health = client.health = MemoryHealthStore()
    with pytest.raises(LlmError, match="Every model is busy or over its limit right now") as err:
        await client.complete(LlmRequest(role="ask", messages=ASK))
    assert err.value.code == "models_busy" and err.value.retryable
    # 3.5 Flash-Lite is asked 8 times in about a minute, 3.1 Flash-Lite 3 times, the four with 20 requests a day once.
    assert len(host.requests) == 15 and 45 < sum(sleeps) < 85
    rest = {
        k: round((s.unhealthy_until - datetime.now(UTC)).total_seconds() / 60)
        for k, s in health.states.items()
        if s.unhealthy_until
    }
    assert rest.pop("gemini-3.5-flash-lite-free") == 1 and rest.pop("gemini-3.1-flash-lite-free") == 2
    assert set(rest.values()) == {30} and len(rest) == 4
    client.registry = Registry(file=FREE, settings=Settings(LLM_MODE="live"), env={})
    with pytest.raises(LlmError, match="Add an API key"):
        await client.complete(LlmRequest(role="ask", messages=ASK))


def test_the_free_site_never_loads_litellm() -> None:
    """It would not fit into the free server's memory. In a process of its own, because other tests load it."""
    code = """
import asyncio, sys, httpx
from app.llm import direct, tokens
from app.llm.client import LlmError, LlmRequest, ModelClient
import app.main, app.workers.main, app.workers.handlers

async def busy(_request):
    return httpx.Response(503, text="busy")

async def main():
    real = direct.chat
    direct.chat = lambda **kw: real(**kw, transport=httpx.MockTransport(busy))
    async def sleep(_s): pass
    try:
        await ModelClient(sleep=sleep).complete(LlmRequest(role="ask", messages=[{"role": "user", "content": "hi"}]))
    except LlmError as exc:
        print(exc.code)

print(tokens.count_text("x" * 330))
asyncio.run(main())
print("litellm" in sys.modules)
"""
    env = {**os.environ, "MODELS_CONFIG": str(BACKEND / "config" / "models.free.yaml"), "LLM_MODE": "live"}
    env["GEMINI_API_KEY"] = "not-a-key"
    done = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, env=env, capture_output=True, text=True)
    said = [line for line in done.stdout.splitlines() if line in {"100", "models_busy", "False", "True"}]
    assert said == ["100", "models_busy", "False"], done.stderr[-2000:]
