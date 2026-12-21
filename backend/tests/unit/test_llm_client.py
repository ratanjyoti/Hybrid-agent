"""ModelClient on recorded provider responses (served with respx through LiteLLM's real parsing) and on the FakeModel.

Recorded shapes: Anthropic Messages SSE (with cache usage), OpenAI-compatible SSE (DeepInfra, with
prompt_tokens_details.cached_tokens and reasoning tokens) and NIM-style SSE (plain usage, no details).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from app.core.settings import Settings
from app.llm.client import LlmError, LlmRequest, MemoryHealthStore, ModelClient, prepare_messages
from app.llm.fake import FakeModel
from app.llm.usage import TokenUsage
from app.registry.registry import Registry
from app.registry.schema import load_registry_file

BACKEND = Path(__file__).resolve().parents[2]
FILE = load_registry_file(BACKEND / "config" / "models.yaml")
SCRIPTS = BACKEND / "app" / "llm" / "fake_scripts"

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
DEEPINFRA_URL = "https://api.deepinfra.com/v1/openai/chat/completions"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
NIM_URL = "https://integrate.api.nvidia.com/v1/chat/completions"

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search",
            "description": "Search",
            "parameters": {
                "type": "object",
                "properties": {"pattern": {"type": "string"}},
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
]
MESSAGES: list[dict[str, Any]] = [
    {"role": "system", "content": "You are the executor.", "cache": True},
    {"role": "user", "content": "Project context: a tiny Python app.", "cache": True},
    {"role": "user", "content": "TASK: read app.py"},
]


@pytest.fixture(autouse=True)
def _litellm_offline() -> None:
    import litellm

    litellm.disable_aiohttp_transport = True  # let respx intercept httpx
    litellm.telemetry = False


async def _no_sleep(_: float) -> None:
    return None


def client_for(env: dict[str, str], **settings: object) -> tuple[ModelClient, MemoryHealthStore, list[float]]:
    base: dict[str, object] = {"LLM_MODE": "live", "DEFAULT_PROFILE": "hybrid"}
    base.update(settings)
    sleeps: list[float] = []

    async def sleep(s: float) -> None:
        sleeps.append(s)

    health = MemoryHealthStore()
    reg = Registry(file=FILE, settings=Settings(**base), env=env)  # type: ignore[arg-type]
    return ModelClient(reg, health=health, sleep=sleep, fake=FakeModel(SCRIPTS)), health, sleeps


def sse(events: list[tuple[str | None, dict[str, Any] | str]]) -> bytes:
    out = []
    for name, data in events:
        if name:
            out.append(f"event: {name}")
        out.append("data: " + (data if isinstance(data, str) else json.dumps(data)))
        out.append("")
    return ("\n".join(out) + "\n").encode()


ANTHROPIC_STREAM = sse(
    [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": "msg_01",
                    "type": "message",
                    "role": "assistant",
                    "model": "claude-sonnet-5-5",
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {
                        "input_tokens": 12,
                        "cache_creation_input_tokens": 0,
                        "cache_read_input_tokens": 1800,
                        "output_tokens": 1,
                    },
                },
            },
        ),
        (
            "content_block_start",
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "Reading the file."},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "tool_use", "id": "toolu_01", "name": "read_file", "input": {}},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "input_json_delta", "partial_json": '{"path": "app'},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "input_json_delta", "partial_json": '.py"}'},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 1}),
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": "tool_use", "stop_sequence": None},
                "usage": {"output_tokens": 42},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]
)


def openai_stream(model: str, usage: dict[str, Any]) -> bytes:
    base = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": model}
    return sse(
        [
            (
                None,
                {
                    **base,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "content": "Let me "},
                            "finish_reason": None,
                        }
                    ],
                },
            ),
            (None, {**base, "choices": [{"index": 0, "delta": {"content": "look."}, "finish_reason": None}]}),
            (
                None,
                {
                    **base,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {"name": "read_file", "arguments": ""},
                                    }
                                ]
                            },
                            "finish_reason": None,
                        }
                    ],
                },
            ),
            (
                None,
                {
                    **base,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {
                                "tool_calls": [{"index": 0, "function": {"arguments": '{"path": "a.py"}'}}]
                            },
                            "finish_reason": None,
                        }
                    ],
                },
            ),
            (None, {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}),
            (None, {**base, "choices": [], "usage": usage}),
            (None, "[DONE]"),
        ]
    )


def stream_response(body: bytes) -> httpx.Response:
    return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})


@respx.mock
async def test_anthropic_stream_tool_call_and_cache_usage() -> None:
    route = respx.post(ANTHROPIC_URL).mock(return_value=stream_response(ANTHROPIC_STREAM))
    client, _health, _ = client_for({"ANTHROPIC_API_KEY": "sk-ant-test"})
    deltas: list[str] = []

    async def on_delta(t: str) -> None:
        deltas.append(t)

    res = await client.complete(
        LlmRequest(role="frontier_executor", messages=MESSAGES, tools=TOOLS), on_delta=on_delta
    )
    assert res.model_key == "claude-sonnet-5-5" and res.endpoint_id == "anthropic-sonnet-5-5"
    assert "".join(deltas) == res.text == "Reading the file."
    assert [(c.name, c.args) for c in res.tool_calls] == [("read_file", {"path": "app.py"})]
    assert res.tool_calls[0].id == "toolu_01"
    assert res.usage == TokenUsage(input_uncached=12, cache_read=1800, cache_write=0, output=42)
    # Sonnet 5.5: 12*2 + 1800*0.10 + 42*10 per 1M
    assert str(res.costs.cost_usd) == "0.000624"

    body = json.loads(route.calls.last.request.content)
    assert body["model"] == "claude-sonnet-5-5"
    assert [t["name"] for t in body["tools"]] == ["read_file", "search"]  # sorted by name
    assert body.get("tool_choice", {"type": "auto"})["type"] == "auto"
    assert "temperature" not in body
    system = body["system"]
    assert system[-1]["cache_control"] == {"type": "ephemeral"}  # breakpoint 1
    first_user = body["messages"][0]["content"]
    assert any(b.get("cache_control") == {"type": "ephemeral"} for b in first_user)  # breakpoint 2
    assert route.calls.last.request.headers["x-api-key"] == "sk-ant-test"


@respx.mock
async def test_openai_compatible_stream_usage() -> None:
    usage = {
        "prompt_tokens": 2000,
        "completion_tokens": 300,
        "total_tokens": 2300,
        "prompt_tokens_details": {"cached_tokens": 1500},
        "completion_tokens_details": {"reasoning_tokens": 100},
    }
    route = respx.post(DEEPINFRA_URL).mock(
        return_value=stream_response(openai_stream("deepseek-ai/DeepSeek-V4.1-Flash", usage))
    )
    client, _h, _ = client_for({"DEEPINFRA_API_KEY": "di-test"})
    res = await client.complete(LlmRequest(role="open_executor", messages=MESSAGES, tools=TOOLS))
    assert res.endpoint_id == "deepinfra-deepseek-v4.1-flash"
    assert res.text == "Let me look."
    assert res.tool_calls[0].args == {"path": "a.py"}
    assert res.usage == TokenUsage(
        input_uncached=500, cache_read=1500, cache_write=0, output=200, reasoning=100
    )
    body = json.loads(route.calls.last.request.content)
    assert all(
        isinstance(m["content"], str) for m in body["messages"]
    )  # no cache_control blocks for auto caching
    assert "cache" not in json.dumps(body["messages"])


@respx.mock
async def test_nim_style_stream_usage() -> None:
    usage = {"prompt_tokens": 900, "completion_tokens": 40, "total_tokens": 940}
    respx.post(NIM_URL).mock(
        return_value=stream_response(openai_stream("minimaxai/minimax-m3.1-flash", usage))
    )
    client, _h, _ = client_for({"NVIDIA_API_KEY": "nvapi-test"})
    res = await client.complete(LlmRequest(role="open_executor", messages=MESSAGES, tools=TOOLS))
    assert res.endpoint_id == "nim-minimax-m3.1-flash"
    assert res.usage == TokenUsage(input_uncached=900, output=40)
    assert str(res.costs.cost_usd) == "0.000000"
    assert str(res.costs.list_cost_usd) == "0.000159"  # 900*0.15 + 40*0.60 per 1M


@respx.mock
async def test_retries_429_then_succeeds() -> None:
    usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    respx.post(NIM_URL).mock(
        side_effect=[
            httpx.Response(429, json={"error": {"message": "slow down"}}),
            httpx.Response(503, json={"error": {"message": "busy"}}),
            stream_response(openai_stream("minimaxai/minimax-m3.1-flash", usage)),
        ]
    )
    client, health, sleeps = client_for({"NVIDIA_API_KEY": "nvapi-test"})
    res = await client.complete(LlmRequest(role="open_executor", messages=MESSAGES))
    assert res.attempts == 3
    assert len(sleeps) == 2 and 0.75 <= sleeps[0] <= 1.25 and 1.5 <= sleeps[1] <= 2.5
    assert health.states["nim-minimax-m3.1-flash"].status == "ok"


@respx.mock
async def test_auth_error_falls_back_to_next_endpoint_and_marks_unhealthy() -> None:
    usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    respx.post(DEEPINFRA_URL).mock(return_value=httpx.Response(401, json={"error": {"message": "bad key"}}))
    respx.post(OPENROUTER_URL).mock(
        return_value=stream_response(openai_stream("deepseek/deepseek-v4.1-flash", usage))
    )
    client, health, sleeps = client_for({"DEEPINFRA_API_KEY": "bad", "OPENROUTER_API_KEY": "or-test"})
    res = await client.complete(LlmRequest(role="open_executor", messages=MESSAGES))
    assert res.endpoint_id == "openrouter-deepseek-v4.1-flash"
    assert res.model_key == "deepseek-v4.1-flash"
    assert [eid for eid, _ in res.failed_endpoints] == ["deepinfra-deepseek-v4.1-flash"]
    assert health.states["deepinfra-deepseek-v4.1-flash"].status == "unhealthy"
    assert sleeps == []  # auth errors are not retried
    body = json.loads(respx.calls.last.request.content)
    assert body["provider"] == {
        "data_collection": "deny"
    }  # OpenRouter: only providers that do not collect data


@respx.mock
async def test_pinned_model_does_not_switch_models() -> None:
    respx.post(DEEPINFRA_URL).mock(return_value=httpx.Response(401, json={"error": {"message": "bad key"}}))
    respx.post(OPENROUTER_URL).mock(return_value=httpx.Response(401, json={"error": {"message": "bad key"}}))
    client, _h, _ = client_for({"DEEPINFRA_API_KEY": "bad", "OPENROUTER_API_KEY": "bad"})
    with pytest.raises(LlmError) as exc:
        await client.complete(
            LlmRequest(role="open_executor", messages=MESSAGES, pin_model="deepseek-v4.1-flash")
        )
    assert exc.value.code == "model_unavailable"
    assert "last error: AuthenticationError" in exc.value.message  # the escalation reason says why


@respx.mock
async def test_pinned_model_unavailable_names_the_rate_limit() -> None:
    respx.post(NIM_URL).mock(return_value=httpx.Response(429, json={"error": {"message": "slow down"}}))
    client, _h, _ = client_for({"NVIDIA_API_KEY": "nvapi-test"})
    with pytest.raises(LlmError) as exc:
        await client.complete(
            LlmRequest(role="open_executor", messages=MESSAGES, pin_model="minimax-m3.1-flash")
        )
    assert exc.value.code == "model_unavailable"
    assert "last error: RateLimitError" in exc.value.message


async def test_pinned_model_already_unhealthy_is_model_unavailable() -> None:
    """A parallel call marked the run's model unhealthy (NIM 503) before this step: the planner must get
    model_unavailable and move to the next model, not "No model is available ... Add an API key" (2026-12-12)."""
    client, health, _ = client_for({"NVIDIA_API_KEY": "nvapi-test", "ANTHROPIC_API_KEY": "sk-ant-test"})
    await health.unhealthy("nim-kimi-k3.1-pro", "ServiceUnavailableError: router policy")
    with pytest.raises(LlmError) as exc:
        await client.complete(LlmRequest(role="planner", messages=MESSAGES, pin_model="kimi-k3.1-pro"))
    assert exc.value.code == "model_unavailable" and exc.value.retryable
    assert "unhealthy" in exc.value.message.lower() or "ServiceUnavailable" in exc.value.message
    assert "API key" not in exc.value.message


async def test_missing_keys_give_no_model_available() -> None:
    client, _h, _ = client_for({})
    with pytest.raises(LlmError) as exc:
        await client.complete(LlmRequest(role="open_executor", messages=MESSAGES))
    assert exc.value.code == "no_model_available"


def test_prepare_messages_markers() -> None:
    explicit = prepare_messages(MESSAGES, explicit_cache=True)
    assert explicit[0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert explicit[2]["content"] == "TASK: read app.py"
    auto = prepare_messages(MESSAGES, explicit_cache=False)
    assert all("cache" not in m and isinstance(m["content"], str) for m in auto)


# ---------------------------------------------------------------- FakeModel


async def test_fake_mode_default_script_and_cache_simulation() -> None:
    client, _h, _ = client_for({}, LLM_MODE="fake")
    tools = [*TOOLS, {"type": "function", "function": {"name": "finish", "parameters": {"type": "object"}}}]
    first = await client.complete(LlmRequest(role="open_executor", messages=MESSAGES, tools=tools))
    assert first.model_key == "fake-open" and first.tool_calls[0].name == "list_dir"
    assert first.usage.cache_read == 0 and 0 < first.costs.cost_usd < first.costs.ref_cost_usd  # fake prices
    convo = [
        *MESSAGES,
        first.assistant_message,
        {"role": "tool", "tool_call_id": first.tool_calls[0].id, "content": "README.md\napp.py"},
    ]
    second = await client.complete(LlmRequest(role="open_executor", messages=convo, tools=tools))
    assert second.tool_calls[0].name == "finish"
    assert second.usage.cache_read > 0  # the prefix is a cache read on later steps


async def test_fake_resilience_script_retry_parse_error_and_fallback() -> None:
    client, health, sleeps = client_for({}, LLM_MODE="fake")
    msgs = [{"role": "system", "content": "x"}, {"role": "user", "content": "TEST resilience please"}]
    res = await client.complete(LlmRequest(role="open_executor", messages=msgs, tools=TOOLS, run_key="r1"))
    assert len(sleeps) == 1  # one rate limit, then success on the retry
    assert res.text == "Reading."
    assert [c.parse_error is not None for c in res.tool_calls] == [False, True]
    # frontier_executor: auth error on the only fake frontier endpoint -> falls back to the open model with a warning
    res2 = await client.complete(LlmRequest(role="frontier_executor", messages=msgs, run_key="r2"))
    assert res2.model_key == "fake-open" and res2.warning
    assert health.states["fake-frontier"].status == "unhealthy"


@respx.mock
async def test_quick_call_timeout_moves_to_the_next_endpoint() -> None:
    """A utility call with timeout_s: a stalled endpoint is parked at once (no retries), the next one answers."""
    import asyncio

    usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    async def stall(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(500)

    respx.post(DEEPINFRA_URL).mock(side_effect=stall)
    respx.post(OPENROUTER_URL).mock(
        return_value=stream_response(openai_stream("deepseek/deepseek-v4.1-flash", usage))
    )
    client, health, sleeps = client_for({"DEEPINFRA_API_KEY": "di-test", "OPENROUTER_API_KEY": "or-test"})
    started = asyncio.get_running_loop().time()
    res = await client.complete(LlmRequest(role="open_executor", messages=MESSAGES, timeout_s=0.5))
    assert asyncio.get_running_loop().time() - started < 10
    assert res.endpoint_id == "openrouter-deepseek-v4.1-flash"
    assert [eid for eid, _ in res.failed_endpoints] == ["deepinfra-deepseek-v4.1-flash"]
    assert health.states["deepinfra-deepseek-v4.1-flash"].status == "unhealthy"
    assert sleeps == []  # a timeout on a quick call is not retried on the same endpoint


@respx.mock
async def test_thinking_binding_error_retries_without_thinking_blocks() -> None:
    """Claude 5.5 rejects a thinking block whose earlier history changed (masking edits old tool results). The client
    retries once with no thinking blocks, which is a valid history."""
    error = (
        "messages.1.content.0: Invalid `signature` in `thinking` block. The block is bound to a different "
        'conversation. Remove the block, or set `thinking.block_binding.prefix_mismatch_behavior` to "drop_block".'
    )
    route = respx.post(ANTHROPIC_URL).mock(
        side_effect=[
            httpx.Response(
                400, json={"type": "error", "error": {"type": "invalid_request_error", "message": error}}
            ),
            stream_response(ANTHROPIC_STREAM),
        ]
    )
    client, health, sleeps = client_for({"ANTHROPIC_API_KEY": "sk-ant-test"})
    thinking = [{"type": "thinking", "thinking": "", "signature": "sig-1"}]
    messages = [
        *MESSAGES,
        {
            "role": "assistant",
            "content": None,
            "thinking_blocks": thinking,
            "tool_calls": [
                {"id": "toolu_00", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "toolu_00", "content": "[masked: 120 lines]"},
    ]
    res = await client.complete(LlmRequest(role="frontier_executor", messages=messages, tools=TOOLS))
    assert res.text == "Reading the file."
    first, second = (json.loads(c.request.content) for c in route.calls)
    assert '"thinking"' in json.dumps(first["messages"]) and "sig-1" in json.dumps(first["messages"])
    assert "sig-1" not in json.dumps(second["messages"])
    assert sleeps == [] and health.states["anthropic-sonnet-5-5"].status == "ok"
    assert messages[3]["thinking_blocks"] == thinking  # the caller's history is not changed


@respx.mock
async def test_agent_step_moves_on_from_a_stalled_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """An agent step (no timeout_s) on a host that never sends a byte moves to the next endpoint after
    FIRST_CHUNK_TIMEOUT_S, instead of waiting REQUEST_TIMEOUT_S on each of its retries."""
    import asyncio

    import app.llm.client as client_module

    monkeypatch.setattr(client_module, "FIRST_CHUNK_TIMEOUT_S", 0.5)
    usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    async def stall(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(500)

    respx.post(DEEPINFRA_URL).mock(side_effect=stall)
    respx.post(OPENROUTER_URL).mock(
        return_value=stream_response(openai_stream("deepseek/deepseek-v4.1-flash", usage))
    )
    client, health, sleeps = client_for({"DEEPINFRA_API_KEY": "di-test", "OPENROUTER_API_KEY": "or-test"})
    started = asyncio.get_running_loop().time()
    res = await client.complete(LlmRequest(role="open_executor", messages=MESSAGES, tools=TOOLS))
    assert asyncio.get_running_loop().time() - started < 10
    assert res.endpoint_id == "openrouter-deepseek-v4.1-flash"
    assert [eid for eid, _ in res.failed_endpoints] == ["deepinfra-deepseek-v4.1-flash"]
    assert "StalledEndpoint" in res.failed_endpoints[0][1]
    assert health.states["deepinfra-deepseek-v4.1-flash"].status == "unhealthy"
    assert sleeps == []


@pytest.mark.parametrize(
    ("model", "limited"),
    [
        ("glm-5.3-flash", True),  # the NIM model that stalled live
        ("kimi-k3.1-pro", True),  # streams its reasoning, so the first chunk comes early
        ("gpt-5.5", False),  # sends nothing while it reasons (Chat Completions)
        ("gemini-3.5-flash", False),
        ("claude-sonnet-5-5", False),  # thinking is on by default
    ],
)
def test_first_chunk_limit_spares_models_that_reason_silently(model: str, limited: bool) -> None:
    """ADR 0015 D2 limits the wait for a first chunk, but not for models that may think for minutes first
    (ADR 0011 point 5)."""
    from app.llm.client import FIRST_CHUNK_TIMEOUT_S, first_chunk_limit

    client, _, _ = client_for({})
    assert first_chunk_limit(client.registry.model(model)) == (FIRST_CHUNK_TIMEOUT_S if limited else None)


@respx.mock
async def test_a_reasoning_model_may_think_past_the_first_chunk_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Claude sends its first chunk after the first-chunk limit: the call waits for it instead of moving on."""
    import asyncio

    import app.llm.client as client_module

    monkeypatch.setattr(client_module, "FIRST_CHUNK_TIMEOUT_S", 0.2)

    async def think(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.8)
        return stream_response(ANTHROPIC_STREAM)

    respx.post(ANTHROPIC_URL).mock(side_effect=think)
    client, _, sleeps = client_for({"ANTHROPIC_API_KEY": "sk-ant-test"})
    res = await client.complete(LlmRequest(role="frontier_executor", messages=MESSAGES, tools=TOOLS))
    assert res.text == "Reading the file."
    assert res.failed_endpoints == []
    assert sleeps == []


# ---------------------------------------------------------------- spare keys (ADR 0017)
NIM_OK = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
TWO_KEYS = {"NVIDIA_API_KEY": "nvapi-one", "NVIDIA_API_KEY_2": "nvapi-two"}


def _keys_used(route: respx.Route) -> list[str]:
    return [c.request.headers["authorization"].removeprefix("Bearer ") for c in route.calls]


@respx.mock
async def test_a_429_moves_to_the_spare_key_at_once() -> None:
    route = respx.post(NIM_URL).mock(
        side_effect=[
            httpx.Response(429, json={"error": {"message": "slow down"}}),
            stream_response(openai_stream("minimaxai/minimax-m3.1-flash", NIM_OK)),
        ]
    )
    client, health, sleeps = client_for(TWO_KEYS)
    res = await client.complete(LlmRequest(role="open_executor", messages=MESSAGES))
    assert res.endpoint_id == "nim-minimax-m3.1-flash" and res.attempts == 2
    assert _keys_used(route) == ["nvapi-one", "nvapi-two"]
    assert sleeps == []  # no backoff: the other key had nothing to wait for
    assert health.states["nim-minimax-m3.1-flash"].status == "ok"


@respx.mock
async def test_a_rejected_key_rests_and_the_next_call_starts_on_the_spare() -> None:
    route = respx.post(NIM_URL).mock(
        side_effect=[
            httpx.Response(401, json={"error": {"message": "bad key"}}),
            stream_response(openai_stream("minimaxai/minimax-m3.1-flash", NIM_OK)),
            stream_response(openai_stream("minimaxai/minimax-m3.1-flash", NIM_OK)),
        ]
    )
    client, health, _ = client_for(TWO_KEYS)
    await client.complete(LlmRequest(role="open_executor", messages=MESSAGES))
    await client.complete(LlmRequest(role="open_executor", messages=MESSAGES))
    assert _keys_used(route) == ["nvapi-one", "nvapi-two", "nvapi-two"]
    assert health.states["nim-minimax-m3.1-flash"].status == "ok"  # the endpoint itself is fine


@respx.mock
async def test_a_server_error_stays_on_the_same_key() -> None:
    # A 503 is the model's or the host's: another key of the same host would not help.
    route = respx.post(NIM_URL).mock(
        side_effect=[
            httpx.Response(503, json={"error": {"message": "busy"}}),
            stream_response(openai_stream("minimaxai/minimax-m3.1-flash", NIM_OK)),
        ]
    )
    client, _h, sleeps = client_for(TWO_KEYS)
    await client.complete(LlmRequest(role="open_executor", messages=MESSAGES))
    assert _keys_used(route) == ["nvapi-one", "nvapi-one"] and len(sleeps) == 1


class _MainKeyBusy:
    """The main key's rpm budget is used up; the spare key's is not."""

    async def try_acquire(self, endpoint_id: str, rpm: int) -> float:
        return 5.0 if endpoint_id == "nim-minimax-m3.1-flash" else 0.0

    async def acquire(self, endpoint_id: str, rpm: int, timeout_s: float = 120.0) -> float:
        raise AssertionError("no key should have to wait")


@respx.mock
async def test_the_spare_key_takes_calls_when_the_main_keys_budget_is_used() -> None:
    route = respx.post(NIM_URL).mock(
        return_value=stream_response(openai_stream("minimaxai/minimax-m3.1-flash", NIM_OK))
    )
    client, _h, _ = client_for(TWO_KEYS)
    client.bucket = _MainKeyBusy()  # type: ignore[assignment]
    await client.complete(LlmRequest(role="open_executor", messages=MESSAGES))
    assert _keys_used(route) == ["nvapi-two"]


@respx.mock
async def test_a_spare_key_alone_is_enough() -> None:
    route = respx.post(NIM_URL).mock(
        return_value=stream_response(openai_stream("minimaxai/minimax-m3.1-flash", NIM_OK))
    )
    client, _h, _ = client_for({"NVIDIA_API_KEY_3": "nvapi-three"})
    res = await client.complete(LlmRequest(role="open_executor", messages=MESSAGES))
    assert res.endpoint_id == "nim-minimax-m3.1-flash"
    assert _keys_used(route) == ["nvapi-three"]


@pytest.mark.parametrize(
    "keys",
    [
        {"spare_key_envs": ["NVIDIA_API_KEY_2"]},  # spare keys need a main key
        {"key_env": "NVIDIA_API_KEY", "spare_key_envs": ["NVIDIA_API_KEY"]},  # the same key twice
        {"key_env": "NVIDIA_API_KEY", "spare_key_envs": [""]},
    ],
)
def test_bad_spare_key_lists_are_refused(keys: dict[str, Any]) -> None:
    from pydantic import ValidationError

    from app.registry.schema import Endpoint

    price = {"input": 0, "cache_read": 0, "cache_write": 0, "output": 0}
    with pytest.raises(ValidationError):
        Endpoint.model_validate({"id": "nim-x", "litellm_model": "nvidia_nim/x/y", "price": price, **keys})


# ---------------------------------------------------------------- waiting out a rate limit (ADR 0024)
THREE_KEYS = {**TWO_KEYS, "NVIDIA_API_KEY_3": "nvapi-three"}
SLOW_DOWN = {"error": {"message": "slow down"}}


@respx.mock
async def test_when_every_key_is_rate_limited_the_call_waits_for_the_first_key() -> None:
    route = respx.post(NIM_URL).mock(
        side_effect=[
            httpx.Response(429, json=SLOW_DOWN),
            httpx.Response(429, json=SLOW_DOWN),
            httpx.Response(429, json=SLOW_DOWN),
            stream_response(openai_stream("minimaxai/minimax-m3.1-flash", NIM_OK)),
        ]
    )
    client, health, sleeps = client_for(THREE_KEYS)
    res = await client.complete(LlmRequest(role="open_executor", messages=MESSAGES))
    assert res.endpoint_id == "nim-minimax-m3.1-flash" and res.failed_endpoints == []
    assert _keys_used(route) == ["nvapi-one", "nvapi-two", "nvapi-three", "nvapi-one"]
    # one wait, until the first key's rest (60 s from its 429) is over: no hammering with short backoffs
    assert len(sleeps) == 1 and 55 <= sleeps[0] <= 60
    assert health.states["nim-minimax-m3.1-flash"].status == "ok"


@respx.mock
async def test_a_rate_limit_that_outlasts_the_wait_moves_to_the_next_model() -> None:
    respx.post(NIM_URL).mock(return_value=httpx.Response(429, json=SLOW_DOWN))
    client, health, sleeps = client_for({"NVIDIA_API_KEY": "nvapi-test"})
    with pytest.raises(LlmError) as exc:
        await client.complete(
            LlmRequest(role="open_executor", messages=MESSAGES, pin_model="minimax-m3.1-flash")
        )
    assert exc.value.code == "model_unavailable"
    assert 59 <= sum(sleeps) <= 60.001  # waited out the whole minute, no longer
    assert health.states["nim-minimax-m3.1-flash"].status == "unhealthy"


@respx.mock
async def test_the_hosts_retry_after_is_honoured() -> None:
    respx.post(NIM_URL).mock(
        side_effect=[
            httpx.Response(429, json=SLOW_DOWN, headers={"retry-after": "12"}),
            stream_response(openai_stream("minimaxai/minimax-m3.1-flash", NIM_OK)),
        ]
    )
    client, _h, sleeps = client_for({"NVIDIA_API_KEY": "nvapi-test"})
    await client.complete(LlmRequest(role="open_executor", messages=MESSAGES))
    assert sleeps == [12.0]


@respx.mock
async def test_a_quick_call_waits_no_longer_than_its_timeout() -> None:
    respx.post(NIM_URL).mock(return_value=httpx.Response(429, json=SLOW_DOWN))
    client, _h, sleeps = client_for({"NVIDIA_API_KEY": "nvapi-test"})
    with pytest.raises(LlmError):
        await client.complete(
            LlmRequest(role="open_executor", messages=MESSAGES, pin_model="minimax-m3.1-flash", timeout_s=10)
        )
    assert sum(sleeps) <= 10


@respx.mock
async def test_every_rate_limit_wait_is_followed_by_another_try() -> None:
    """The waits are not bounded by max_retries (ADR 0024), but they used to raise `attempt` past it: after the
    sixth 429 the client waited about 25 s more and then gave up without calling again."""
    route = respx.post(NIM_URL).mock(
        side_effect=[
            *(httpx.Response(429, json=SLOW_DOWN) for _ in range(6)),
            stream_response(openai_stream("minimaxai/minimax-m3.1-flash", NIM_OK)),
        ]
    )
    client, health, sleeps = client_for({"NVIDIA_API_KEY": "nvapi-test"})
    res = await client.complete(
        LlmRequest(role="open_executor", messages=MESSAGES, pin_model="minimax-m3.1-flash")
    )
    assert res.endpoint_id == "nim-minimax-m3.1-flash"
    assert route.call_count == 7 and len(sleeps) == 6 and sum(sleeps) <= 60.001
    assert health.states["nim-minimax-m3.1-flash"].status == "ok"


# ---------------------------------------------------------------- out of credits (402)
OUT_OF_CREDITS_402 = {
    "error": {
        "message": "This request requires more credits, or fewer max_tokens. You requested up to 8000 tokens, but "
        "can only afford 120.",
        "code": 402,
    }
}


@respx.mock
async def test_a_402_out_of_credits_moves_to_the_next_endpoint() -> None:
    """OpenRouter answers 402 Payment Required (LiteLLM: APIError) when the account is short of credits. It was a
    bad_request: the call failed with no fallback and the endpoint was never parked."""
    respx.post(OPENROUTER_URL).mock(return_value=httpx.Response(402, json=OUT_OF_CREDITS_402))
    respx.post(NIM_URL).mock(
        return_value=stream_response(openai_stream("minimaxai/minimax-m3.1-flash", NIM_OK))
    )
    client, health, sleeps = client_for({"OPENROUTER_API_KEY": "or-test", "NVIDIA_API_KEY": "nvapi-test"})
    res = await client.complete(LlmRequest(role="open_executor", messages=MESSAGES))
    assert res.endpoint_id == "nim-minimax-m3.1-flash"
    assert [eid for eid, _ in res.failed_endpoints] == [
        "openrouter-deepseek-v4.1-flash",
        "openrouter-minimax-m3",
    ]
    assert sleeps == []  # no retries: waiting does not bring credits
    assert health.states["openrouter-deepseek-v4.1-flash"].status == "unhealthy"


# ---------------------------------------------------------------- a local server that is not running (ADR 0022)
LMSTUDIO_BASE = "http://lmstudio.test:1234/v1"


@respx.mock
async def test_a_stopped_local_server_moves_on_at_once() -> None:
    """LM Studio closed: LiteLLM 1.112 reports the refused connection as InternalServerError (500) "Connection
    error.", which was retried six times over about 40 s before the next model got the call."""
    respx.post(f"{LMSTUDIO_BASE}/chat/completions").mock(
        side_effect=httpx.ConnectError("[Errno 111] Connection refused")
    )
    respx.post(NIM_URL).mock(
        return_value=stream_response(openai_stream("nvidia/nemotron-3.5-lightning-30b-a3b", NIM_OK))
    )
    client, health, sleeps = client_for({"LMSTUDIO_API_BASE": LMSTUDIO_BASE, "NVIDIA_API_KEY": "nvapi-test"})
    res = await client.complete(LlmRequest(role="judge", messages=MESSAGES))
    assert res.endpoint_id == "nim-nemotron-3.5-lightning"
    [(failed_id, error)] = res.failed_endpoints
    assert failed_id == "lmstudio-local" and error.startswith("InternalServerError")  # the shape seen live
    assert sleeps == []
    assert health.states["lmstudio-local"].status == "unhealthy"  # parked: the next call does not wait again
    # A utility call pins its model: it gets model_unavailable at once and moves to the next model itself.
    client, _h, sleeps = client_for({"LMSTUDIO_API_BASE": LMSTUDIO_BASE})
    with pytest.raises(LlmError) as exc:
        await client.complete(LlmRequest(role="judge", messages=MESSAGES, pin_model="lmstudio-local"))
    assert exc.value.code == "model_unavailable" and sleeps == []


@respx.mock
async def test_a_hosted_endpoint_keeps_retrying_a_connection_error() -> None:
    """Only local servers move on at once: a hosted API's connection error is usually a passing network fault."""
    route = respx.post(NIM_URL).mock(
        side_effect=[
            httpx.ConnectError("[Errno 111] Connection refused"),
            stream_response(openai_stream("minimaxai/minimax-m3.1-flash", NIM_OK)),
        ]
    )
    client, _h, sleeps = client_for({"NVIDIA_API_KEY": "nvapi-test"})
    res = await client.complete(LlmRequest(role="open_executor", messages=MESSAGES))
    assert res.endpoint_id == "nim-minimax-m3.1-flash" and route.call_count == 2 and len(sleeps) == 1
