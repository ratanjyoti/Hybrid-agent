"""Which LLM errors are retried and which move on to the next endpoint (plan 5.11 rate limits)."""

from __future__ import annotations

from litellm import exceptions as le

from app.llm.client import classify_error


def test_out_of_credits_moves_on_instead_of_retrying() -> None:
    quota = le.RateLimitError(
        "You have no credits remaining. (insufficient_quota, credit_balance_exhausted)",
        llm_provider="openai",
        model="gpt-5.5",
    )
    assert classify_error(quota) == "endpoint"


def test_plain_rate_limit_is_retried() -> None:
    assert (
        classify_error(le.RateLimitError("Too many requests", llm_provider="openai", model="gpt-5.5"))
        == "retry"
    )


def test_auth_error_moves_on() -> None:
    assert (
        classify_error(le.AuthenticationError("bad key", llm_provider="openai", model="gpt-5.5"))
        == "endpoint"
    )


def test_out_of_credits_text() -> None:
    from app.llm.client import is_out_of_credits

    assert is_out_of_credits("RateLimitError: ... 'code': 'credit_balance_exhausted'")
    assert not is_out_of_credits("RateLimitError: Too many requests")
