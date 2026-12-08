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
