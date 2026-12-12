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


def test_errors_wrapped_while_streaming_are_classified_by_their_cause() -> None:
    """LiteLLM wraps errors raised mid-stream in MidStreamFallbackError (a 503). An OpenAI insufficient_quota 429
    arrived that way and was retried 5 times as a 503 instead of moving on."""
    from app.llm.client import root_error

    quota = le.RateLimitError("insufficient_quota: no credits", llm_provider="openai", model="gpt-5.5")
    wrapped = le.MidStreamFallbackError(
        "stream failed", model="gpt-5.5", llm_provider="openai", original_exception=quota
    )
    assert root_error(wrapped) is quota
    assert classify_error(wrapped) == "endpoint"
    bare = le.MidStreamFallbackError("stream failed", model="gpt-5.5", llm_provider="openai")
    assert classify_error(bare) == "retry"  # a real mid-stream 503 is still retried


LMSTUDIO_OVERFLOW = (
    '{"error":"The number of tokens to keep from the initial prompt is greater than the context length '
    '(n_keep: 39600>= n_ctx: 8192). Try to load the model with a larger context length, or provide a shorter input."}'
)


def test_lmstudio_context_overflow_is_a_context_error() -> None:
    """LiteLLM's message is only "Error code: 400"; the reason is in the HTTP body (ADR 0022)."""
    import httpx

    response = httpx.Response(
        400, text=LMSTUDIO_OVERFLOW, request=httpx.Request("POST", "http://lms/v1/chat/completions")
    )
    err = le.BadRequestError(
        "Lm_studioException - Error code: 400",
        model="qwen3-4b-instruct-2507",
        llm_provider="lm_studio",
        response=response,
    )
    assert classify_error(err) == "context"
    other = le.BadRequestError("Error code: 400 - invalid tool schema", model="m", llm_provider="openai")
    assert classify_error(other) == "bad_request"
