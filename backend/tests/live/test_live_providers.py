"""Live provider checks (plan section 15): opt-in, they call real models.

Run with `LIVE_LLM_TESTS=1 scripts/dev.sh test -m live tests/live`. A provider is tested only when its key is set.
Each test sends a few small requests (well under USD 0.05 per provider at list price; NVIDIA NIM trial is free).

1. tool-call round trip: the model calls `read_file`, gets the result and answers from it
2. caching: the same long prefix twice; the second call reports cache-read tokens (asserted for explicit caching,
   reported for providers that cache automatically, where a hit is likely but not guaranteed)
"""

from __future__ import annotations

import os
import warnings
from decimal import Decimal
from pathlib import Path

import pytest

from app.core.settings import Settings, get_settings
from app.llm.client import LlmRequest, LlmResult, ModelClient
from app.registry.registry import Registry
from app.registry.schema import load_registry_file

pytestmark = pytest.mark.live

CONFIG = Path(__file__).resolve().parents[2] / "config"
FILE = load_registry_file(CONFIG / "models.yaml")

# key -> (model key, role): the cheapest configured model on that provider
CASES = {
    "NVIDIA_API_KEY": ("glm-5.3-flash", "small"),
    "DEEPINFRA_API_KEY": ("glm-5.3-flash", "small"),
    "OPENROUTER_API_KEY": ("deepseek-v4.1-flash", "open_executor"),
    "ANTHROPIC_API_KEY": ("claude-haiku-5-5", "small"),
    "OPENAI_API_KEY": ("gpt-5.5", "frontier_executor"),
    "GEMINI_API_KEY": ("gemini-3.5-flash", "small"),
}

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a text file from the project and return its content.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path relative to the project root"}
                },
                "required": ["path"],
            },
        },
    }
]


SPENT = {"usd": Decimal(0)}  # at list price, across this test run


def _spend(*results: LlmResult) -> None:
    SPENT["usd"] += sum((r.costs.list_cost_usd for r in results), Decimal(0))


def _client(key_env: str) -> ModelClient:
    if os.environ.get("LIVE_LLM_TESTS") != "1":
        pytest.skip("set LIVE_LLM_TESTS=1 to call real models")
    cap = get_settings().LIVE_TEST_MAX_USD
    if SPENT["usd"] >= cap:
        pytest.skip(f"live test budget of ${cap} used up (LIVE_TEST_MAX_USD)")
    value = os.environ.get(key_env, "")
    if not value:
        pytest.skip(f"{key_env} is not set")
    settings = Settings(LLM_MODE="live", CONFIDENTIAL_MODE=False, ALLOW_TRIAL_ENDPOINTS=True)
    # Only this provider's key: the pinned model then resolves to this provider's endpoint.
    return ModelClient(Registry(file=FILE, settings=settings, env={key_env: value}), max_retries=2)


@pytest.mark.parametrize("key_env", list(CASES))
async def test_tool_call_round_trip(key_env: str) -> None:
    client = _client(key_env)
    model, role = CASES[key_env]
    msgs = [
        {
            "role": "system",
            "content": "You are a coding agent. Use the tools to look at files before answering.",
        },
        {
            "role": "user",
            "content": "Use read_file to read README.md, then tell me the first word of the file.",
        },
    ]
    first = await client.complete(
        LlmRequest(role=role, messages=msgs, tools=TOOLS, pin_model=model, max_tokens=4000)
    )
    assert first.endpoint_id.split("-")[0] in {
        "nim",
        "deepinfra",
        "openrouter",
        "anthropic",
        "openai",
        "gemini",
    }
    assert first.tool_calls, f"no tool call from {first.endpoint_id}: {first.text[:200]!r}"
    call = first.tool_calls[0]
    assert (
        call.name == "read_file" and call.parse_error is None and "README" in str(call.args.get("path", ""))
    )
    assert first.usage.prompt_total > 0 and first.usage.output_total > 0
    convo = [
        *msgs,
        first.assistant_message,
        {"role": "tool", "tool_call_id": call.id, "content": "Pelican\n\nA tiny web framework.\n"},
    ]
    second = await client.complete(
        LlmRequest(role=role, messages=convo, tools=TOOLS, pin_model=model, max_tokens=4000)
    )
    _spend(first, second)
    assert "pelican" in second.text.lower(), second.text[:300]
    print(  # shown with -s; recorded in docs/progress.md
        f"\n{first.endpoint_id}: attempts={first.attempts + second.attempts} "
        f"usage1={first.usage} usage2={second.usage} cost=${first.costs.cost_usd + second.costs.cost_usd} "
        f"list=${first.costs.list_cost_usd + second.costs.list_cost_usd} ttft_ms={first.ttft_ms}"
    )


@pytest.mark.parametrize("key_env", list(CASES))
async def test_second_call_reads_from_cache(key_env: str) -> None:
    client = _client(key_env)
    model, role = CASES[key_env]
    rules = "\n".join(
        f"Rule {i}: keep functions short, name things clearly, and test behaviour rather than implementation "
        f"details (guideline {i} of the project's style guide)."
        for i in range(1, 121)
    )  # about 4,000 tokens: above every provider's minimum cacheable prefix
    msgs = [
        {"role": "system", "content": "You are a coding agent.\n" + rules, "cache": True},
        {"role": "user", "content": "Reply with the single word OK."},
    ]
    req = LlmRequest(role=role, messages=msgs, pin_model=model, max_tokens=2000)
    first = await client.complete(req)
    second = await client.complete(req)
    _spend(first, second)
    explicit = FILE.models[model].supports.prompt_cache == "explicit"
    print(
        f"\n{second.endpoint_id}: first={first.usage} second={second.usage} "
        f"cost1=${first.costs.cost_usd} cost2=${second.costs.cost_usd}"
    )
    if explicit:
        assert first.usage.cache_write > 0 or first.usage.cache_read > 0
        assert second.usage.cache_read > 0
    elif second.usage.cache_read == 0:
        warnings.warn(f"{second.endpoint_id}: no cache-read tokens reported on the second call", stacklevel=1)
