"""ModelClient over LiteLLM (plan sections 5.2, 5.7, 5.11).

- streaming with tool calls; text deltas go to `on_delta`
- cache breakpoints: messages marked `"cache": True` get `cache_control: ephemeral` on models with explicit caching
  (Anthropic); the marker is removed for every other model (they cache a stable prefix automatically)
- tool definitions sorted by name; `tool_choice` is always "auto" (forced tool use is a 400 on current Claude models)
- usage normalisation, cost at registry prices, list cost and reference cost
- retries: 429 and 5xx (and network errors) with backoff 1, 2, 4, 8, 16 s plus jitter, at most 5 times; then the
  endpoint is marked unhealthy for 5 minutes and the next endpoint or model is used (FR-R4)
- `pin_model`: inside a run the model must not change (plan 5.1); fallback then stays within that model's
  endpoints and raises `model_unavailable` when none is left, so the orchestrator can start a new run with a handoff
- a Redis token bucket per endpoint (`rpm` in the registry)
- LLM_MODE=fake answers from the FakeModel scripts, with the same result shape
"""

from __future__ import annotations

import asyncio
import json
import random
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from app.core.logging import get_logger, redact_text
from app.core.settings import get_settings
from app.llm.fake import FakeModel
from app.llm.pricing import Costs, costs_for
from app.llm.ratelimit import TokenBucket
from app.llm.usage import TokenUsage, normalize_usage
from app.registry.registry import HealthState, NoModelAvailable, Registry, Selection, get_registry

log = get_logger(__name__)

OnDelta = Callable[[str], Awaitable[None]]
OnRetry = Callable[[str, int, float], Awaitable[None]]  # (endpoint id, attempt, wait seconds)

MAX_RETRIES = 5
TEST_MAX_TOKENS = 10  # Models page connection test
TEST_INPUT_TOKENS = 20  # its prompt, rounded up (used for the cost shown before running)
REQUEST_TIMEOUT_S = 600
OPENAI_SDK_PROVIDERS = frozenset(
    {"openai", "nvidia_nim", "deepinfra"}
)  # LiteLLM calls these through the OpenAI SDK


# ---------------------------------------------------------------- types


@dataclass
class LlmRequest:
    role: str
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]] | None = None  # OpenAI function-tool format
    max_tokens: int | None = None
    profile: str | None = None
    pin_model: str | None = None
    run_key: str = ""  # identifies the run for logs and for FakeModel error injection


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str
    args: dict[str, Any] | None
    parse_error: str | None = None


@dataclass
class LlmResult:
    role: str
    model_key: str
    endpoint_id: str
    tier: str
    display_name: str
    text: str
    tool_calls: list[ToolCall]
    assistant_message: dict[str, Any]
    finish_reason: str
    usage: TokenUsage
    costs: Costs
    latency_ms: int
    ttft_ms: int | None
    attempts: int = 1
    failed_endpoints: list[tuple[str, str]] = field(default_factory=list)
    warning: str | None = None


class LlmError(Exception):
    def __init__(
        self, code: str, message: str, *, retryable: bool = False, details: dict[str, Any] | None = None
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details or {}


class HealthStore(Protocol):
    async def load(self) -> dict[str, HealthState]: ...
    async def unhealthy(self, endpoint_id: str, error: str) -> None: ...
    async def ok(self, endpoint_id: str, latency_ms: int) -> None: ...


class MemoryHealthStore:
    """In-process health (tests, and a fallback when the database is not used)."""

    def __init__(self) -> None:
        self.states: dict[str, HealthState] = {}
        self.errors: dict[str, str] = {}

    async def load(self) -> dict[str, HealthState]:
        return dict(self.states)

    async def unhealthy(self, endpoint_id: str, error: str) -> None:
        from datetime import timedelta

        self.states[endpoint_id] = HealthState("unhealthy", datetime.now(UTC) + timedelta(minutes=5))
        self.errors[endpoint_id] = error

    async def ok(self, endpoint_id: str, latency_ms: int) -> None:
        self.states[endpoint_id] = HealthState("ok")


class DbHealthStore:
    async def load(self) -> dict[str, HealthState]:
        from app.db.session import get_sessionmaker
        from app.registry.health import load_health

        async with get_sessionmaker()() as db:
            return await load_health(db)

    async def unhealthy(self, endpoint_id: str, error: str) -> None:
        from app.db.session import get_sessionmaker
        from app.registry.health import mark_unhealthy

        quota = is_out_of_credits(error)
        async with get_sessionmaker()() as db:
            await mark_unhealthy(
                db,
                endpoint_id,
                f"Out of credits: {error}" if quota else error,
                minutes=QUOTA_UNHEALTHY_MINUTES if quota else 5,
            )

    async def ok(self, endpoint_id: str, latency_ms: int) -> None:
        from app.db.session import get_sessionmaker
        from app.registry.health import mark_ok

        async with get_sessionmaker()() as db:
            await mark_ok(db, endpoint_id, latency_ms)


class NullBucket:
    async def acquire(self, endpoint_id: str, rpm: int, timeout_s: float = 120.0) -> float:
        return 0.0


# ---------------------------------------------------------------- error classes


class _Fatal(Exception):
    """Endpoint cannot serve this request (auth, not found): no retry, try the next endpoint."""


# A 429 that means "no credits" (OpenAI insufficient_quota / credit_balance_exhausted, Anthropic credit balance),
# not "slow down".
QUOTA_MARKERS = (
    "insufficient_quota",
    "credit_balance",
    "credit balance is too low",
    "exceeded your current quota",
)
QUOTA_UNHEALTHY_MINUTES = 60  # an account without credits stays out of routing for an hour, not 5 minutes


def is_out_of_credits(error: str) -> bool:
    text = error.lower()
    return any(marker in text for marker in QUOTA_MARKERS)


def classify_error(exc: BaseException) -> str:
    """retry | endpoint | context | bad_request"""
    from litellm import exceptions as litellm

    if isinstance(exc, litellm.ContextWindowExceededError):
        return "context"
    status = getattr(exc, "status_code", None)
    if is_out_of_credits(str(exc)):
        return "endpoint"  # out of credits: waiting does not help, move to the next endpoint or model
    if isinstance(
        exc, litellm.RateLimitError | litellm.InternalServerError | litellm.ServiceUnavailableError
    ):
        return "retry"
    if isinstance(exc, litellm.Timeout | litellm.APIConnectionError):
        return "retry"
    if isinstance(exc, litellm.AuthenticationError | litellm.PermissionDeniedError | litellm.NotFoundError):
        return "endpoint"
    if isinstance(exc, litellm.BadRequestError):
        return "bad_request"
    if isinstance(status, int):
        if status == 429 or status >= 500:
            return "retry"
        if status in (401, 403, 404):
            return "endpoint"
        if 400 <= status < 500:
            return "bad_request"
    return "retry"


def backoff_s(attempt: int, rng: random.Random | None = None) -> float:
    """1, 2, 4, 8, 16 s with +/-25 % jitter."""
    base = float(2**attempt)
    r = (rng or random).uniform(-0.25, 0.25)
    return base * (1 + r)


def _fake_exception(kind: str, model: str) -> Exception:
    from litellm import exceptions as litellm

    if kind == "rate_limit":
        return litellm.RateLimitError(message="fake rate limit", llm_provider="fake", model=model)
    if kind == "server_error":
        return litellm.InternalServerError(message="fake server error", llm_provider="fake", model=model)
    if kind == "auth":
        return litellm.AuthenticationError(message="fake auth error", llm_provider="fake", model=model)
    if kind == "context":
        return litellm.ContextWindowExceededError(
            message="fake context error", llm_provider="fake", model=model
        )
    return RuntimeError(f"fake error {kind}")


# ---------------------------------------------------------------- message preparation


def prepare_messages(messages: list[dict[str, Any]], explicit_cache: bool) -> list[dict[str, Any]]:
    """Turn `cache: True` markers into Anthropic cache_control blocks (or drop them)."""
    out: list[dict[str, Any]] = []
    for m in messages:
        msg = {k: v for k, v in m.items() if k != "cache"}
        if m.get("cache") and explicit_cache:
            content = msg.get("content")
            if isinstance(content, str):
                msg["content"] = [{"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}]
            elif isinstance(content, list) and content:
                blocks = [dict(b) for b in content]
                blocks[-1]["cache_control"] = {"type": "ephemeral"}
                msg["content"] = blocks
        out.append(msg)
    return out


def sort_tools(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    if not tools:
        return None
    return sorted(tools, key=lambda t: str(t.get("function", {}).get("name", t.get("name", ""))))


def parse_tool_calls(raw_calls: list[Any] | None) -> list[ToolCall]:
    calls: list[ToolCall] = []
    for i, c in enumerate(raw_calls or []):
        fn = c.get("function") if isinstance(c, dict) else getattr(c, "function", None)
        name = (fn.get("name") if isinstance(fn, dict) else getattr(fn, "name", None)) or ""
        arguments = (fn.get("arguments") if isinstance(fn, dict) else getattr(fn, "arguments", None)) or ""
        cid = (
            c.get("id") if isinstance(c, dict) else getattr(c, "id", None)
        ) or f"call_{secrets.token_hex(6)}_{i}"
        args: dict[str, Any] | None = None
        error: str | None = None
        try:
            parsed = json.loads(arguments) if arguments.strip() else {}
            if isinstance(parsed, dict):
                args = parsed
            else:
                error = "tool arguments must be a JSON object"
        except json.JSONDecodeError as exc:
            error = f"invalid JSON in tool arguments: {exc.msg}"
        calls.append(
            ToolCall(id=str(cid), name=str(name), arguments=str(arguments), args=args, parse_error=error)
        )
    return calls


# ---------------------------------------------------------------- client


class ModelClient:
    def __init__(
        self,
        registry: Registry | None = None,
        *,
        health: HealthStore | None = None,
        bucket: TokenBucket | NullBucket | None = None,
        fake: FakeModel | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        max_retries: int = MAX_RETRIES,
        rng: random.Random | None = None,
    ) -> None:
        self.registry = registry or get_registry()
        self.health: HealthStore = health or MemoryHealthStore()
        self.bucket = bucket or NullBucket()
        self._fake = fake
        self.sleep = sleep
        self.max_retries = max_retries
        self.rng = rng

    @property
    def fake(self) -> FakeModel:
        if self._fake is None:
            self._fake = FakeModel(get_settings().FAKE_SCRIPTS_DIR)
        return self._fake

    def select(self, req: LlmRequest, health: dict[str, HealthState], exclude: list[str]) -> Selection:
        try:
            return self.registry.select(
                req.role, req.profile, health=health, exclude=exclude, only_model=req.pin_model
            )
        except NoModelAvailable as exc:
            if req.pin_model and exclude:
                raise LlmError(
                    "model_unavailable",
                    f"{req.pin_model} is not reachable on any endpoint",
                    retryable=True,
                    details={"skipped": exc.skipped},
                ) from exc
            raise LlmError(
                "no_model_available",
                f"No model is available for the {req.role} role. Add an API key in .env (see the Models page).",
                details={"skipped": exc.skipped},
            ) from exc

    async def complete(
        self, req: LlmRequest, *, on_delta: OnDelta | None = None, on_retry: OnRetry | None = None
    ) -> LlmResult:
        health = await self.health.load()
        failed: list[tuple[str, str]] = []
        attempts_total = 0
        while True:
            sel = self.select(req, health, [eid for eid, _ in failed])
            ep = sel.endpoint
            last_error = ""
            for attempt in range(self.max_retries + 1):
                attempts_total += 1
                try:
                    if not ep.is_fake:
                        await self.bucket.acquire(ep.id, ep.rpm)
                    result = await self._call_once(sel, req, on_delta)
                except Exception as exc:
                    kind = classify_error(exc)
                    last_error = f"{type(exc).__name__}: {redact_text(str(exc))[:300]}"
                    log.warning(
                        "llm.call_failed",
                        endpoint=ep.id,
                        kind=kind,
                        attempt=attempt,
                        error_type=type(exc).__name__,
                    )
                    if kind == "context":
                        raise LlmError(
                            "context_too_long", "The conversation is longer than the model's context"
                        ) from exc
                    if kind == "bad_request":
                        raise LlmError("bad_request", last_error, details={"endpoint": ep.id}) from exc
                    if kind == "endpoint" or attempt >= self.max_retries:
                        break
                    wait = backoff_s(attempt, self.rng)
                    if on_retry is not None:
                        await on_retry(ep.id, attempt + 1, wait)
                    await self.sleep(wait)
                    continue
                result.attempts = attempts_total
                result.failed_endpoints = list(failed)
                result.warning = sel.warning
                await self.health.ok(ep.id, result.latency_ms)
                return result
            failed.append((ep.id, last_error))
            await self.health.unhealthy(ep.id, last_error)
            health[ep.id] = HealthState("unhealthy", None)  # skip it for the rest of this request too

    async def test_endpoint(self, endpoint_id: str) -> LlmResult:
        """Models page "Test connection": one tiny request to one endpoint, no retries or fallback (about 10 tokens
        out). Health is updated with the result. Raises LlmError when the endpoint has no key or the call fails."""
        key, model, ep = self.registry.endpoint(endpoint_id)
        if not self.registry.has_key(ep):
            raise LlmError("no_key", f"{ep.key_env} is not set in .env")
        sel = Selection("small", "test", key, model, ep)
        req = LlmRequest(
            role="small",
            messages=[{"role": "user", "content": "Reply with the single word OK."}],
            max_tokens=TEST_MAX_TOKENS,
            run_key="connection-test",
        )
        try:
            if not ep.is_fake:
                await self.bucket.acquire(ep.id, ep.rpm)
            result = await self._call_once(sel, req, None)
        except Exception as exc:
            message = f"{type(exc).__name__}: {redact_text(str(exc))[:300]}"
            await self.health.unhealthy(ep.id, message)
            raise LlmError("test_failed", message, retryable=True, details={"endpoint": ep.id}) from exc
        await self.health.ok(ep.id, result.latency_ms)
        return result

    async def _call_once(self, sel: Selection, req: LlmRequest, on_delta: OnDelta | None) -> LlmResult:
        if sel.endpoint.is_fake:
            return await self._call_fake(sel, req, on_delta)
        return await self._call_live(sel, req, on_delta)

    def _result(
        self,
        sel: Selection,
        req: LlmRequest,
        *,
        text: str,
        calls: list[ToolCall],
        assistant: dict[str, Any],
        finish: str,
        usage: TokenUsage,
        started: float,
        ttft: float | None,
    ) -> LlmResult:
        costs = costs_for(usage, sel.endpoint, self.registry.reference_price())
        return LlmResult(
            role=req.role,
            model_key=sel.model_key,
            endpoint_id=sel.endpoint.id,
            tier=sel.model.tier,
            display_name=sel.model.display_name,
            text=text,
            tool_calls=calls,
            assistant_message=assistant,
            finish_reason=finish,
            usage=usage,
            costs=costs,
            latency_ms=int((time.monotonic() - started) * 1000),
            ttft_ms=int((ttft - started) * 1000) if ttft is not None else None,
        )

    async def _call_fake(self, sel: Selection, req: LlmRequest, on_delta: OnDelta | None) -> LlmResult:
        started = time.monotonic()
        resp = self.fake.respond(
            role=req.role,
            messages=req.messages,
            tools=req.tools,
            cache_mode=sel.model.supports.prompt_cache,
            run_key=req.run_key,
        )
        if resp.error:
            raise _fake_exception(resp.error, sel.endpoint.litellm_model)
        ttft: float | None = None
        if resp.text and on_delta is not None:
            words = resp.text.split(" ")
            for i in range(0, len(words), 8):
                chunk = " ".join(words[i : i + 8]) + (" " if i + 8 < len(words) else "")
                if ttft is None:
                    ttft = time.monotonic()
                await on_delta(chunk)
        n = sum(1 for m in req.messages if m.get("role") == "assistant")
        raw_calls = [
            {
                "id": f"call_{req.run_key[-6:].lower() or 'fake'}_{n}_{i}",  # unique per run, like real IDs
                "type": "function",
                "function": {"name": c.name, "arguments": c.arguments},
            }
            for i, c in enumerate(resp.tool_calls)
        ]
        assistant: dict[str, Any] = {"role": "assistant", "content": resp.text or None}
        if raw_calls:
            assistant["tool_calls"] = raw_calls
        return self._result(
            sel,
            req,
            text=resp.text,
            calls=parse_tool_calls(raw_calls),
            assistant=assistant,
            finish="tool_calls" if raw_calls else "stop",
            usage=resp.usage,
            started=started,
            ttft=ttft,
        )

    def request_kwargs(self, sel: Selection, req: LlmRequest) -> dict[str, Any]:
        """The LiteLLM call for a live endpoint (also used by tests to check the cache prefix bytes)."""
        model, ep = sel.model, sel.endpoint
        messages = prepare_messages(req.messages, explicit_cache=model.supports.prompt_cache == "explicit")
        kwargs: dict[str, Any] = {
            "model": ep.litellm_model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_tokens": min(req.max_tokens or model.max_output, model.max_output),
            "timeout": REQUEST_TIMEOUT_S,
            "num_retries": 0,  # LiteLLM's own retry wrapper: off, this client retries
        }
        if ep.provider in OPENAI_SDK_PROVIDERS:
            # These hosts go through the OpenAI SDK, which retries 429/5xx twice by default. LiteLLM only passes
            # max_retries on to the SDK client when it is an allowed param (checked with LiteLLM 1.112.2).
            kwargs["max_retries"] = 0
            kwargs["allowed_openai_params"] = ["max_retries"]
        key = self.registry.key_for(ep)
        if key:
            kwargs["api_key"] = key
        if ep.api_base:
            kwargs["api_base"] = ep.api_base
        tools = sort_tools(req.tools)
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if ep.extra_body:
            kwargs["extra_body"] = ep.extra_body
        if ep.params:
            kwargs.update(ep.params)
        return kwargs

    async def _call_live(self, sel: Selection, req: LlmRequest, on_delta: OnDelta | None) -> LlmResult:
        import litellm

        model, ep = sel.model, sel.endpoint
        kwargs = self.request_kwargs(sel, req)
        messages = kwargs["messages"]

        started = time.monotonic()
        ttft: float | None = None
        chunks: list[Any] = []
        pieces: list[str] = []
        stream = await litellm.acompletion(**kwargs)
        async for chunk in stream:  # type: ignore[union-attr,unused-ignore]
            chunks.append(chunk)
            choices = getattr(chunk, "choices", None) or []
            delta = getattr(choices[0], "delta", None) if choices else None
            piece = getattr(delta, "content", None) if delta is not None else None
            if piece:
                pieces.append(piece)
                if ttft is None:
                    ttft = time.monotonic()
                if on_delta is not None:
                    await on_delta(piece)
        final = litellm.stream_chunk_builder(chunks, messages=messages)
        if final is None:
            from litellm import exceptions as lex

            raise lex.InternalServerError(
                message="empty stream", llm_provider=ep.provider, model=ep.litellm_model
            )
        choice: Any = final.choices[0]
        message: Any = choice.message
        text = message.content or ""
        streamed = "".join(pieces)
        if streamed and text != streamed:
            # The text is what the user saw stream. LiteLLM's chunk builder has returned it doubled for some hosts
            # (seen with NVIDIA NIM, LiteLLM 1.112), so the streamed pieces win.
            log.warning("llm.stream_text_mismatch", endpoint=ep.id, built=len(text), streamed=len(streamed))
            text = streamed
        raw_calls = []
        for c in message.tool_calls or []:
            fn: Any = getattr(c, "function", None)
            raw_calls.append(
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": getattr(fn, "name", ""), "arguments": getattr(fn, "arguments", "")},
                }
            )
        assistant: dict[str, Any] = {"role": "assistant", "content": text or None}
        if raw_calls:
            assistant["tool_calls"] = raw_calls
        thinking = getattr(message, "thinking_blocks", None)
        if thinking and model.quirks.keep_thinking_blocks:
            assistant["thinking_blocks"] = thinking
        reasoning = getattr(message, "reasoning_content", None)
        if reasoning and model.quirks.send_back_reasoning:
            assistant["reasoning_content"] = reasoning
        usage = normalize_usage(getattr(final, "usage", None), prompt_includes_cache=ep.prompt_includes_cache)
        return self._result(
            sel,
            req,
            text=text,
            calls=parse_tool_calls(raw_calls),
            assistant=assistant,
            finish=str(choice.finish_reason or "stop"),
            usage=usage,
            started=started,
            ttft=ttft,
        )
