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


def test_a_402_is_out_of_credits() -> None:
    """OpenRouter and DeepInfra answer 402 Payment Required, which LiteLLM raises as APIError (seen with 1.112)."""
    from app.llm.client import KEY_REST_LONG_S, is_out_of_credits, key_rest_s

    openrouter = le.APIError(
        status_code=402,
        message="OpenrouterException - This request requires more credits, or fewer max_tokens.",
        llm_provider="openrouter",
        model="deepseek/deepseek-v4.1-flash",
    )
    text = "DeepinfraException - Insufficient credits"
    deepinfra = le.APIError(status_code=402, message=text, llm_provider="deepinfra", model="m")
    unworded = le.APIError(status_code=402, message="Payment Required", llm_provider="openai", model="m")
    for err in (openrouter, deepinfra, unworded):
        assert classify_error(err) == "endpoint"
        assert key_rest_s(err, str(err)) == KEY_REST_LONG_S  # a spare key of the host takes over at once
    assert is_out_of_credits(str(openrouter)) and is_out_of_credits(str(deepinfra))  # parked for an hour


def test_connection_errors() -> None:
    """A stopped LM Studio (InternalServerError 500 "Connection error.") or Ollama (APIConnectionError): no server at
    all, which the client moves on from for local endpoints (ADR 0022). A timeout or a busy host is not one."""
    from app.llm.client import is_connection_error

    lmstudio = le.InternalServerError(
        "InternalServerError: Lm_studioException - Connection error.",
        llm_provider="lm_studio",
        model="qwen3-4b-instruct-2507",
    )
    ollama = le.APIConnectionError(
        "Ollama_chatException - All connection attempts failed", llm_provider="ollama_chat", model="qwen3:8b"
    )
    assert is_connection_error(lmstudio) and is_connection_error(ollama)
    assert classify_error(lmstudio) == "retry"  # on a hosted endpoint it is still retried
    busy = le.InternalServerError("busy", llm_provider="nvidia_nim", model="m")
    timeout = le.Timeout("Request timed out.", model="m", llm_provider="lm_studio")
    assert not is_connection_error(busy) and not is_connection_error(timeout)


def test_a_degraded_nim_host_moves_to_the_next_model() -> None:
    """NVIDIA NIM answers 400 "DEGRADED function cannot be invoked" while a model's host is down (live, 2026-12-13).
    The request is fine, so it is an endpoint error and the next model takes it; other 400s stay bad requests."""
    import httpx

    body = '{"status":400,"detail":"Function id \'eb8265c4\': DEGRADED function cannot be invoked"}'
    response = httpx.Response(
        400, text=body, request=httpx.Request("POST", "https://nim/v1/chat/completions")
    )
    degraded = le.BadRequestError(
        "Nvidia_nimException - Error code: 400",
        model="minimaxai/minimax-m3.1-flash",
        llm_provider="nvidia_nim",
        response=response,
    )
    assert classify_error(degraded) == "endpoint"
    in_message = le.BadRequestError(
        "Nvidia_nimException - DEGRADED function cannot be invoked", model="m", llm_provider="nvidia_nim"
    )
    assert classify_error(in_message) == "endpoint"
    plain = le.BadRequestError(
        "Nvidia_nimException - Error code: 400 - bad tool schema", model="m", llm_provider="nvidia_nim"
    )
    assert classify_error(plain) == "bad_request"
