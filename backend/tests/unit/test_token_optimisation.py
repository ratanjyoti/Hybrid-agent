"""Token optimisation (ADR 0010): output filtering, token estimates, per-role limits, the response cache, the local
Ollama endpoint and the running session summary."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx

from app.agent.session_turn import HISTORY_RECENT, HISTORY_SUMMARY_BATCH, render_history, split_history
from app.db.models import Message
from app.llm.client import LlmRequest
from app.llm.response_cache import MemoryResponseCache, cache_key
from app.llm.tokens import MAX_FACTOR, TokenEstimator, count_messages, count_text
from app.sandbox.output import (
    COMMAND_HEAD_CHARS,
    COMMAND_TAIL_CHARS,
    clean_command_output,
    shape_command_output,
)
from tests.unit.test_llm_client import (
    MESSAGES,
    NIM_URL,
    TOOLS,
    client_for,
    openai_stream,
    sse,
    stream_response,
)


@pytest.fixture(autouse=True)
def _litellm_offline() -> None:
    """Route LiteLLM through httpx so respx intercepts every request: no test reaches a provider."""
    import litellm

    litellm.disable_aiohttp_transport = True
    litellm.telemetry = False


# ---------------------------------------------------------------- output filtering


def test_clean_removes_escape_codes_and_progress_redraws() -> None:
    raw = "\x1b[32mPASS\x1b[0m tests\r\n\x1b]0;title\x07Downloading  10%\rDownloading  55%\rDownloading 100%\ndone"
    assert clean_command_output(raw) == "PASS tests\nDownloading 100%\ndone"


def test_clean_collapses_repeats_similar_lines_and_blank_runs() -> None:
    same = "\n".join(["warning: deprecated"] * 5)
    assert clean_command_output(same) == "warning: deprecated\n[... the line above repeated 4 more times ...]"
    counters = "\n".join(f"Collecting package {i} of 20" for i in range(1, 21))
    out = clean_command_output("start\n" + counters + "\nend")
    assert out.splitlines() == [
        "start",
        "Collecting package 1 of 20",
        "[... 18 similar lines omitted ...]",
        "Collecting package 20 of 20",
        "end",
    ]
    # Three similar lines are kept as they are; lines that differ in words are never merged.
    few = "test_1 ok\ntest_2 ok\ntest_3 ok\ntest_bad FAILED"
    assert clean_command_output(few) == few
    assert clean_command_output("a\n\n\n\nb") == "a\n\nb"


def test_shape_command_output_keeps_the_tail() -> None:
    lines = [f"line {chr(65 + i % 26)}{i * 7919 % 1000}x{'y' * (i % 5)}" for i in range(3000)]
    lines[-1] = "Error: the real failure"
    out = shape_command_output("\n".join(lines))
    assert len(out) < COMMAND_HEAD_CHARS + COMMAND_TAIL_CHARS + 100
    assert "characters omitted" in out and out.endswith("Error: the real failure")


# ---------------------------------------------------------------- token estimates


def test_count_text_uses_a_tokenizer() -> None:
    code = "def add(a, b):\n    return a + b  # sum\n" * 200
    assert count_text("") == 0
    assert count_text(code) > len(code) // 4  # characters / 4 undercounts code


def test_estimator_learns_the_providers_ratio() -> None:
    msgs = [{"role": "system", "content": "rules " * 200}, {"role": "user", "content": "task " * 300}]
    est = TokenEstimator()
    raw = count_messages(msgs)
    assert est.messages(msgs) == raw
    est.observe(raw, round(raw * 1.3))
    assert est.factor == pytest.approx(1.3, rel=0.01)
    assert est.messages(msgs) == pytest.approx(raw * 1.3, rel=0.01)
    est.observe(raw, raw)  # smoothed towards the new ratio
    assert est.factor == pytest.approx(1.15, rel=0.01)
    est.observe(raw, raw * 50)  # clamped
    assert est.factor <= MAX_FACTOR
    before = est.factor
    est.observe(raw, 50)  # tiny prompts (cached answers, errors) do not move it
    assert est.factor == before


# ---------------------------------------------------------------- per-role limits


def test_role_limits_and_reasoning_effort() -> None:
    client, _h, _ = client_for({"OPENAI_API_KEY": "sk-test", "ANTHROPIC_API_KEY": "sk-ant"})
    reg = client.registry

    def kwargs(role: str, model: str, **extra: Any) -> dict[str, Any]:
        req = LlmRequest(role=role, messages=MESSAGES, pin_model=model, **extra)
        sel = reg.select(role, None, health={}, only_model=model)
        return client.request_kwargs(sel, req)

    gpt = kwargs("frontier_executor", "gpt-5.5")
    assert gpt["max_tokens"] == 8000 and gpt["reasoning_effort"] == "medium"  # ADR 0013: edits are small
    assert kwargs("planner", "gpt-5.5")["reasoning_effort"] == "medium"
    assert kwargs("planner_deep", "gpt-5.5")["reasoning_effort"] == "high"
    reviewer = kwargs("reviewer", "gpt-5.5")
    assert reviewer["max_tokens"] == 2000 and reviewer["reasoning_effort"] == "low"
    sonnet = kwargs("frontier_executor", "claude-sonnet-5-5")
    assert sonnet["max_tokens"] == 8000 and "reasoning_effort" not in sonnet  # would switch thinking on
    assert (
        kwargs("frontier_executor", "gpt-5.5", max_tokens=500)["max_tokens"] == 500
    )  # the call's own limit wins
    assert kwargs("rescue", "claude-fable-5-2")["max_tokens"] == 32000


# ---------------------------------------------------------------- response cache


def text_stream(model: str, text: str, finish: str = "stop") -> bytes:
    base = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": model}
    return sse(
        [
            (None, {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": text}}]}),
            (None, {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}),
            (
                None,
                {
                    **base,
                    "choices": [],
                    "usage": {"prompt_tokens": 400, "completion_tokens": 20, "total_tokens": 420},
                },
            ),
            (None, "[DONE]"),
        ]
    )


@respx.mock
async def test_cacheable_call_is_answered_from_the_cache() -> None:
    route = respx.post(NIM_URL).mock(
        side_effect=lambda _req: stream_response(text_stream("z-ai/glm-5.3-flash", "Add a cart"))
    )
    client, _h, _ = client_for({"NVIDIA_API_KEY": "nvapi-test"})
    client.response_cache = MemoryResponseCache()
    client.response_cache_ttl_s = 3600
    msgs = [{"role": "user", "content": "title for: add a shopping cart"}]
    first = await client.complete(LlmRequest(role="small", messages=msgs, max_tokens=64, cacheable=True))
    second = await client.complete(LlmRequest(role="small", messages=msgs, max_tokens=64, cacheable=True))
    assert route.call_count == 1
    assert not first.cached and second.cached
    assert second.text == first.text == "Add a cart"
    assert second.usage.prompt_total == 0 and second.costs.cost_usd == 0
    # Not cacheable, or another request: the model is called.
    await client.complete(LlmRequest(role="small", messages=msgs, max_tokens=64))
    await client.complete(LlmRequest(role="small", messages=msgs, max_tokens=65, cacheable=True))
    assert route.call_count == 3


@respx.mock
async def test_cut_off_answers_and_fake_models_are_not_cached() -> None:
    respx.post(NIM_URL).mock(
        side_effect=lambda _req: stream_response(text_stream("z-ai/glm-5.3-flash", "partial", "length"))
    )
    client, _h, _ = client_for({"NVIDIA_API_KEY": "nvapi-test"})
    cache = MemoryResponseCache()
    client.response_cache = cache
    msgs = [{"role": "user", "content": "summarise"}]
    await client.complete(LlmRequest(role="small", messages=msgs, cacheable=True))
    assert cache.items == {}

    fake, _h2, _ = client_for({}, LLM_MODE="fake")
    fake.response_cache = cache
    await fake.complete(LlmRequest(role="small", messages=msgs, cacheable=True))
    assert cache.items == {}


def test_cache_key_covers_model_and_messages() -> None:
    base: dict[str, Any] = {"role": "small", "messages": [{"role": "user", "content": "a"}], "tools": None}
    k1 = cache_key(model_key="m1", max_tokens=10, **base)
    assert k1 == cache_key(model_key="m1", max_tokens=10, **base)
    assert k1 != cache_key(model_key="m2", max_tokens=10, **base)
    assert k1 != cache_key(model_key="m1", max_tokens=11, **base)


# ---------------------------------------------------------------- local model (Ollama)


def test_ollama_endpoint_needs_its_base_url() -> None:
    client, _h, _ = client_for({})
    reg = client.registry
    _key, _model, ep = reg.endpoint("ollama-local")
    assert reg.skip_reason(ep) == "OLLAMA_API_BASE is not set"

    client, _h, _ = client_for({"OLLAMA_API_BASE": "http://host.docker.internal:11434"})
    reg = client.registry
    assert reg.skip_reason(ep) is None
    sel = reg.select("small", None, health={})
    assert sel.model_key == "ollama-local"  # the only small model without a missing key
    kw = client.request_kwargs(sel, LlmRequest(role="small", messages=MESSAGES))
    assert kw["api_base"] == "http://host.docker.internal:11434"
    assert kw["model"].startswith("ollama_chat/") and kw["num_ctx"] == 32768
    assert "api_key" not in kw
    with pytest.raises(Exception):
        reg.select("open_executor", None, health={})  # never an executor


# ---------------------------------------------------------------- local model (LM Studio, ADR 0022)

LMSTUDIO_BASE = "http://host.docker.internal:1234/v1"


def test_lmstudio_endpoint_needs_its_base_url() -> None:
    client, _h, _ = client_for({})
    reg = client.registry
    _key, _model, ep = reg.endpoint("lmstudio-local")
    assert reg.skip_reason(ep) == "LMSTUDIO_API_BASE is not set"

    client, _h, _ = client_for({"LMSTUDIO_API_BASE": LMSTUDIO_BASE})
    reg = client.registry
    assert reg.skip_reason(ep) is None
    for role in ("small", "intake", "judge"):
        assert reg.select(role, None, health={}).model_key == "lmstudio-local"
    sel = reg.select("small", None, health={})
    kw = client.request_kwargs(sel, LlmRequest(role="small", messages=MESSAGES))
    assert kw["api_base"] == LMSTUDIO_BASE
    assert kw["model"].startswith("lm_studio/")
    assert kw["max_retries"] == 0  # LiteLLM uses the OpenAI SDK here; the client does the retrying
    assert "api_key" not in kw
    with pytest.raises(Exception):
        reg.select("open_executor", None, health={})  # never an executor


def test_ollama_comes_before_lmstudio_when_both_are_set() -> None:
    client, _h, _ = client_for(
        {"OLLAMA_API_BASE": "http://host.docker.internal:11434", "LMSTUDIO_API_BASE": LMSTUDIO_BASE}
    )
    assert client.registry.select("judge", None, health={}).model_key == "ollama-local"


@respx.mock
async def test_lmstudio_streamed_tool_call() -> None:
    usage = {"prompt_tokens": 120, "completion_tokens": 9, "total_tokens": 129}
    route = respx.post(f"{LMSTUDIO_BASE}/chat/completions").mock(
        return_value=stream_response(openai_stream("qwen3-4b-instruct-2507", usage))
    )
    client, _h, _ = client_for({"LMSTUDIO_API_BASE": LMSTUDIO_BASE})
    res = await client.complete(LlmRequest(role="small", messages=MESSAGES, tools=TOOLS))
    assert route.called
    assert res.endpoint_id == "lmstudio-local"
    assert res.tool_calls[0].args == {"path": "a.py"}
    assert str(res.costs.cost_usd) == "0.000000"
    assert json.loads(route.calls.last.request.content)["model"] == "qwen3-4b-instruct-2507"


@respx.mock
async def test_lmstudio_with_a_short_loaded_context_moves_on_to_the_next_model() -> None:
    """LM Studio loaded the model at 8k: its 400 must not end the call, the next model takes it (ADR 0022)."""
    from tests.unit.test_classify_error import LMSTUDIO_OVERFLOW

    respx.post(f"{LMSTUDIO_BASE}/chat/completions").mock(
        return_value=httpx.Response(400, text=LMSTUDIO_OVERFLOW)
    )
    usage = {"prompt_tokens": 30000, "completion_tokens": 9, "total_tokens": 30009}
    respx.post(NIM_URL).mock(
        return_value=stream_response(openai_stream("nvidia/nemotron-3.5-lightning-30b-a3b", usage))
    )
    client, health, _ = client_for({"LMSTUDIO_API_BASE": LMSTUDIO_BASE, "NVIDIA_API_KEY": "nvapi-test"})
    res = await client.complete(LlmRequest(role="judge", messages=MESSAGES))
    assert res.endpoint_id == "nim-nemotron-3.5-lightning"
    assert health.states["lmstudio-local"].status == "unhealthy"


# ---------------------------------------------------------------- running session summary


def _msgs(n: int) -> list[Message]:
    return [Message(role="user" if i % 2 == 0 else "assistant", content={"text": f"m{i}"}) for i in range(n)]


def test_split_history_waits_for_a_batch() -> None:
    few = _msgs(HISTORY_RECENT + HISTORY_SUMMARY_BATCH - 1)
    assert split_history(few) == ([], few)
    many = _msgs(HISTORY_RECENT + HISTORY_SUMMARY_BATCH)
    pending, recent = split_history(many)
    assert len(pending) == HISTORY_SUMMARY_BATCH and len(recent) == HISTORY_RECENT
    assert pending + recent == many


def test_render_history_with_summary() -> None:
    out = render_history(_msgs(2), "GOAL: a cart")
    assert out == (
        "## Earlier in this session\nSummary of the older messages:\nGOAL: a cart\n\n"
        "Recent messages:\nUser: m0\n\nAssistant: m1"
    )
    assert render_history([], "GOAL: x").endswith("GOAL: x")
    assert json.dumps(render_history(_msgs(1))) == json.dumps("## Earlier in this session\nUser: m0")


@respx.mock
async def test_answers_that_fail_the_cache_check_are_not_stored_or_reused() -> None:
    """ADR 0015: an intake reply with broken JSON was cached and replayed to the next identical request for a day."""
    replies = iter(["not json", '{"ok": true}', "never used"])
    route = respx.post(NIM_URL).mock(
        side_effect=lambda _req: stream_response(text_stream("z-ai/glm-5.3-flash", next(replies)))
    )
    client, _h, _ = client_for({"NVIDIA_API_KEY": "nvapi-test"})
    cache = MemoryResponseCache()
    client.response_cache = cache
    client.response_cache_ttl_s = 3600
    msgs = [{"role": "user", "content": "classify: add a cart"}]

    def is_json(text: str) -> bool:
        return text.startswith("{")

    def request() -> LlmRequest:
        return LlmRequest(role="small", messages=msgs, max_tokens=64, cacheable=True, cache_check=is_json)

    bad = await client.complete(request())
    assert bad.text == "not json" and cache.items == {}  # not stored
    good = await client.complete(request())
    assert good.text == '{"ok": true}' and not good.cached and len(cache.items) == 1
    again = await client.complete(request())
    assert again.cached and again.text == good.text and route.call_count == 2

    # An invalid answer already in the cache (stored before this check existed) is not reused.
    key = next(iter(cache.items))
    expires, value = cache.items[key]
    cache.items[key] = (expires, {**value, "text": "stale broken reply"})
    replies = iter(['{"ok": 2}'])
    fresh = await client.complete(request())
    assert fresh.text == '{"ok": 2}' and not fresh.cached and route.call_count == 3
