"""Usage normalisation and pricing math (plan section 5.11)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.core.settings import Settings
from app.llm.pricing import cost_usd, costs_for, price_drift
from app.llm.usage import TokenUsage, normalize_usage
from app.registry.registry import Registry
from app.registry.schema import load_registry_file

FILE = load_registry_file(Path(__file__).resolve().parents[2] / "config" / "models.yaml")


def ep(model: str, i: int = 0):  # type: ignore[no-untyped-def]
    return FILE.models[model].endpoints[i]


def test_anthropic_style_usage_via_litellm() -> None:
    # LiteLLM adds cache reads and writes into prompt_tokens for Anthropic.
    raw = {
        "prompt_tokens": 100 + 1200 + 200,
        "completion_tokens": 350,
        "cache_read_input_tokens": 1200,
        "cache_creation_input_tokens": 200,
        "prompt_tokens_details": {"cached_tokens": 1200, "cache_creation_tokens": 200},
        "completion_tokens_details": {"reasoning_tokens": 50},
    }
    u = normalize_usage(raw, prompt_includes_cache=True)
    assert u == TokenUsage(input_uncached=100, cache_read=1200, cache_write=200, output=300, reasoning=50)


def test_anthropic_native_usage_flag_false() -> None:
    raw = {
        "input_tokens": 100,
        "output_tokens": 20,
        "cache_read_input_tokens": 1200,
        "cache_creation_input_tokens": 0,
    }
    u = normalize_usage(raw, prompt_includes_cache=False)
    assert u == TokenUsage(input_uncached=100, cache_read=1200, cache_write=0, output=20)


def test_openai_compatible_usage() -> None:
    raw = {
        "prompt_tokens": 2000,
        "completion_tokens": 300,
        "prompt_tokens_details": {"cached_tokens": 1500},
        "completion_tokens_details": {"reasoning_tokens": 100},
    }
    assert normalize_usage(raw) == TokenUsage(input_uncached=500, cache_read=1500, output=200, reasoning=100)


def test_nim_style_usage_without_details() -> None:
    raw: dict[str, Any] = {
        "prompt_tokens": 900,
        "completion_tokens": 40,
        "total_tokens": 940,
        "prompt_tokens_details": None,
    }
    assert normalize_usage(raw) == TokenUsage(input_uncached=900, output=40)


def test_deepseek_native_cache_hit_field() -> None:
    raw = {
        "prompt_tokens": 1000,
        "completion_tokens": 10,
        "prompt_cache_hit_tokens": 800,
        "prompt_cache_miss_tokens": 200,
    }
    assert normalize_usage(raw) == TokenUsage(input_uncached=200, cache_read=800, output=10)


def test_litellm_usage_object() -> None:
    from litellm.types.utils import Usage

    usage = Usage(
        prompt_tokens=1500,
        completion_tokens=10,
        total_tokens=1510,
        cache_read_input_tokens=1000,
        cache_creation_input_tokens=400,
    )
    assert normalize_usage(usage) == TokenUsage(
        input_uncached=100, cache_read=1000, cache_write=400, output=10
    )


def test_garbage_usage_is_zero() -> None:
    assert normalize_usage(None) == TokenUsage()
    assert normalize_usage({"prompt_tokens": "x", "completion_tokens": -5}) == TokenUsage()


def test_cost_one_million_each() -> None:
    p = ep("claude-opus-5-5").price
    assert cost_usd(TokenUsage(input_uncached=1_000_000), p) == Decimal("4.000000")
    assert cost_usd(TokenUsage(cache_read=1_000_000), p) == Decimal("0.200000")
    assert cost_usd(TokenUsage(cache_write=1_000_000), p) == Decimal("5.000000")
    assert cost_usd(TokenUsage(output=500_000, reasoning=500_000), p) == Decimal("20.000000")


def test_cost_reference_task_from_plan() -> None:
    # Plan section 20: 297k cache reads, 15k cache writes, 3.7k output (and the rest uncached input) on Opus 5.5.
    u = TokenUsage(input_uncached=0, cache_read=297_000, cache_write=15_000, output=3_700)
    assert cost_usd(u, ep("claude-opus-5-5").price) == Decimal("0.208400")


def test_haiku_long_context_price() -> None:
    e = ep("claude-haiku-5-5")
    short = TokenUsage(input_uncached=100_000, output=1000)
    long = TokenUsage(input_uncached=100_001, output=1000)
    assert cost_usd(short, e.price, e.long_context_price) == Decimal("0.010500")
    assert cost_usd(long, e.price, e.long_context_price) == Decimal("0.052501")


def test_trial_endpoint_costs() -> None:
    reg = Registry(file=FILE, settings=Settings(), env={})
    u = TokenUsage(input_uncached=10_000, cache_read=90_000, output=2_000)
    c = costs_for(u, ep("glm-5.3-flash", 0), reg.reference_price())
    assert c.cost_usd == Decimal("0.000000")  # free trial
    assert c.list_cost_usd == Decimal("0.005200")  # 0.01*0.15 + 0.09*0.03 + 0.002*0.50
    assert c.ref_cost_usd == Decimal("0.098000")  # at Opus 5.5: 0.04 + 0.018 + 0.04
    paid = costs_for(u, ep("glm-5.3-flash", 1), reg.reference_price())
    assert paid.cost_usd == paid.list_cost_usd == Decimal("0.005200")


def test_price_drift_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    import litellm

    table = {
        "anthropic/claude-opus-5-5": {"input_cost_per_token": 4e-6, "output_cost_per_token": 20e-6},
        "deepinfra/deepseek-ai/DeepSeek-V4.1-Flash": {
            "input_cost_per_token": 0.14e-6,
            "output_cost_per_token": 0.42e-6,
        },
    }

    def fake_info(model: str) -> dict[str, float]:
        if model not in table:
            raise ValueError(model)
        return table[model]

    monkeypatch.setattr(litellm, "get_model_info", fake_info)
    drifts = price_drift(Registry(file=FILE, settings=Settings(), env={}))
    assert [d["endpoint"] for d in drifts] == ["deepinfra-deepseek-v4.1-flash"]
