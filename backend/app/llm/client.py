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
import re
import secrets
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol

from app.core.logging import get_logger, redact_text
from app.core.settings import get_settings
from app.llm import claude, direct
from app.llm.direct import DirectError
from app.llm.fake import FakeModel
from app.llm.pricing import Costs, costs_for
from app.llm.ratelimit import TokenBucket
from app.llm.response_cache import ResponseCache, cache_key
from app.llm.usage import TokenUsage, normalize_usage
from app.registry.registry import HealthState, NoModelAvailable, Registry, Selection, get_registry
from app.registry.schema import Endpoint, ModelSpec, cache_mode

log = get_logger(__name__)

OnDelta = Callable[[str], Awaitable[None]]
OnRetry = Callable[[str, int, float], Awaitable[None]]  # (endpoint id, attempt, wait seconds)

MAX_RETRIES = 5
TEST_MAX_TOKENS = 10  # Models page connection test
TEST_INPUT_TOKENS = 20  # its prompt, rounded up (used for the cost shown before running)
REQUEST_TIMEOUT_S = 600
# No first byte for this long: the host is stalled (seen live: an NVIDIA NIM model accepted calls and never
# answered), so the call moves to the next endpoint instead of waiting 600 s up to 6 times (ADR 0015 D2).
# Not applied to models that may think for minutes before they send anything (see `first_chunk_limit`).
FIRST_CHUNK_TIMEOUT_S = 180.0
# Once a stream has started, a gap this long between chunks is a stalled stream: give up and retry or move on.
STREAM_IDLE_TIMEOUT_S = 120.0
# The same two limits for the free models of ADR 0048: they answer in seconds, or not at all.
DIRECT_IDLE_TIMEOUT_S = 60.0
OPENAI_SDK_PROVIDERS = frozenset(
    {"openai", "nvidia_nim", "deepinfra", "lm_studio"}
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
    # A short limit for quick calls: on timeout the endpoint is parked and the next one is tried (no retries).
    timeout_s: float | None = None
    # One-shot calls whose answer depends only on the request (intake, titles, summaries) may be answered from the
    # response cache (ADR 0010). Never set it for agent steps.
    cacheable: bool = False
    # For cacheable calls: an answer is stored, and a stored answer reused, only when this returns True (a schema
    # call passes its parser, so an invalid answer is not replayed for a day: ADR 0015). Not part of the cache key.
    cache_check: Callable[[str], bool] | None = None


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
    cached: bool = False  # answered from the response cache: no tokens, no cost


class LlmError(Exception):
    def __init__(
        self, code: str, message: str, *, retryable: bool = False, details: dict[str, Any] | None = None
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details or {}


class SpendGuard(Protocol):
    """The budgets' hold on paid calls (ADR 0054). `before_paid_call` raises LlmError("budget_reached") when a budget of
    the call's run is used up; `lost_spend` charges a paid call that broke off after the host had started on it."""

    async def before_paid_call(self, req: LlmRequest, sel: Selection) -> None: ...
    async def lost_spend(self, req: LlmRequest, sel: Selection, usage: TokenUsage, costs: Costs) -> None: ...


# Set when a worker starts (app/workers/startup.py). A module setting, not only a ModelClient argument: each session
# turn builds its own client.
_spend_guard: SpendGuard | None = None


def set_spend_guard(guard: SpendGuard | None) -> None:
    global _spend_guard
    _spend_guard = guard


class HealthStore(Protocol):
    async def load(self) -> dict[str, HealthState]: ...
    async def unhealthy(self, endpoint_id: str, error: str, minutes: int = 5) -> None: ...
    async def ok(self, endpoint_id: str, latency_ms: int) -> None: ...


class MemoryHealthStore:
    """In-process health (tests, and a fallback when the database is not used)."""

    def __init__(self) -> None:
        self.states: dict[str, HealthState] = {}
        self.errors: dict[str, str] = {}

    async def load(self) -> dict[str, HealthState]:
        return dict(self.states)

    async def unhealthy(self, endpoint_id: str, error: str, minutes: int = 5) -> None:
        from datetime import timedelta

        self.states[endpoint_id] = HealthState("unhealthy", datetime.now(UTC) + timedelta(minutes=minutes))
        self.errors[endpoint_id] = error

    async def ok(self, endpoint_id: str, latency_ms: int) -> None:
        self.states[endpoint_id] = HealthState("ok")


class DbHealthStore:
    async def load(self) -> dict[str, HealthState]:
        from app.db.session import get_sessionmaker
        from app.registry.health import load_health

        async with get_sessionmaker()() as db:
            return await load_health(db)

    async def unhealthy(self, endpoint_id: str, error: str, minutes: int = 5) -> None:
        from app.db.session import get_sessionmaker
        from app.registry.health import mark_unhealthy

        quota = is_out_of_credits(error)
        async with get_sessionmaker()() as db:
            await mark_unhealthy(
                db,
                endpoint_id,
                f"Out of credits: {error}" if quota else error,
                minutes=QUOTA_UNHEALTHY_MINUTES if quota else minutes,
            )

    async def ok(self, endpoint_id: str, latency_ms: int) -> None:
        from app.db.session import get_sessionmaker
        from app.registry.health import mark_ok

        async with get_sessionmaker()() as db:
            await mark_ok(db, endpoint_id, latency_ms)


class NullBucket:
    async def acquire(self, endpoint_id: str, rpm: int, timeout_s: float = 120.0) -> float:
        return 0.0

    async def try_acquire(self, endpoint_id: str, rpm: int) -> float:
        return 0.0


# ---------------------------------------------------------------- error classes


class _Fatal(Exception):
    """Endpoint cannot serve this request (auth, not found): no retry, try the next endpoint."""


# A 429 that means "no credits" (OpenAI insufficient_quota / credit_balance_exhausted, Anthropic credit balance),
# not "slow down"; and the 402 of OpenRouter ("requires more credits, or fewer max_tokens") and DeepInfra
# ("Insufficient credits").
QUOTA_MARKERS = (
    "spend_limit_reached",  # Anthropic's error_code for a spend limit (enforced_..., contract_..., linked_organization_...)
    "insufficient_quota",
    "credit_balance",
    "credit balance is too low",
    "exceeded your current quota",
    "insufficient credits",
    "more credits",
)
QUOTA_UNHEALTHY_MINUTES = 60  # an account without credits stays out of routing for an hour, not 5 minutes


def is_out_of_credits(error: str) -> bool:
    text = error.lower()
    if "perminute" in text:  # Google says "exceeded your current quota" for its requests per minute too
        return False
    return any(marker in text for marker in QUOTA_MARKERS)


# Spare keys (ADR 0017): how long a refused key is left out when its endpoint has another key.
KEY_REST_S = 60.0  # 429: the key's rate limit
KEY_REST_LONG_S = 3600.0  # 401/403 or no credits: waiting minutes does not help
# A host's rate limit (429) is waited out up to this long per endpoint before the call moves to the next model
# (ADR 0024): free tiers limit requests per minute, so a minute's wait usually lets the same model answer.
RATE_LIMIT_WAIT_S = 60.0


def _litellm_error(exc: BaseException, *names: str) -> bool:
    """Is it one of these LiteLLM errors? LiteLLM is not loaded just to ask: without it there are none."""
    errors = sys.modules.get("litellm.exceptions")
    return errors is not None and isinstance(exc, tuple(getattr(errors, n) for n in names))


def key_rest_s(root: BaseException, error: str) -> float | None:
    """How long the key rests after this error; None when the error is not about the key (a 5xx or a timeout is
    the model's or the host's, and another key of the same host would not help)."""
    status = getattr(root, "status_code", None)
    if is_out_of_credits(error) or status == 402:
        return KEY_REST_LONG_S
    if _litellm_error(root, "AuthenticationError", "PermissionDeniedError") or status in (401, 403):
        return KEY_REST_LONG_S
    if _litellm_error(root, "RateLimitError") or status == 429:
        return KEY_REST_S
    return None


def is_rate_limit(root: BaseException, error: str) -> bool:
    """A plain 429 (too many requests), not an out-of-credits refusal that some hosts also send as a 429."""
    return key_rest_s(root, error) == KEY_REST_S


def retry_after_s(root: BaseException) -> float | None:
    """The host's Retry-After header in seconds, when it sent one as a number."""
    response = getattr(root, "response", None)
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    try:
        value = headers.get("retry-after")
        return max(0.0, float(value)) if value is not None else None
    except (TypeError, ValueError):
        return None


def key_bucket(ep: Endpoint, key_env: str) -> str:
    """The rpm bucket of one key: the main key keeps the endpoint's own bucket."""
    return ep.id if key_env == ep.key_env else f"{ep.id}:{key_env.lower()}"


# Anthropic's 400 for a thinking block whose earlier history changed ("preserved thinking" on Claude 5.5 models).
THINKING_BINDING_MARKERS = ("bound to a different conversation", "invalid `signature` in `thinking` block")


def is_thinking_binding_error(error: str) -> bool:
    text = error.lower()
    return any(marker in text for marker in THINKING_BINDING_MARKERS)


def has_thinking(messages: list[dict[str, Any]]) -> bool:
    return any(m.get("thinking_blocks") for m in messages)


def without_thinking(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in m.items() if k != "thinking_blocks"} for m in messages]


def root_error(exc: BaseException) -> BaseException:
    """The provider's own error. LiteLLM wraps an error raised while streaming in MidStreamFallbackError (a 503) and
    keeps the real one in `original_exception`: an OpenAI "insufficient_quota" 429 arrived that way, was retried 5
    times as a 503, and was never recognised as "out of credits"."""
    for _ in range(5):
        inner = getattr(exc, "original_exception", None)
        if not isinstance(inner, BaseException) or inner is exc:
            break
        exc = inner
    return exc


# Context overflow said in words: LiteLLM maps only some providers' messages to ContextWindowExceededError. LM Studio
# answers 400 "... greater than the context length (n_keep: 39600>= n_ctx: 8192) ..." (ADR 0022).
CONTEXT_OVERFLOW = re.compile(
    r"maximum context length|greater than the context length|exceeds? (?:the )?(?:available )?context"
    r"|context (?:size|window) (?:has been )?exceeded|n_ctx|prompt is too long",
    re.I,
)
# A host outage sent as 400 (VERIFY 2026-12-13, live): NVIDIA NIM answers every request to a model it has taken down
# with 400 "Function id '...': DEGRADED function cannot be invoked". The request is fine, so the next model takes it;
# as bad_request the task failed at its first step (live check, MiniMax M3.1 Flash).
HOST_DOWN = re.compile(r"DEGRADED function|function cannot be invoked", re.I)


def _error_text(exc: BaseException) -> str:
    """The message plus the HTTP body: for LM Studio, LiteLLM's message is only "Error code: 400"."""
    response = getattr(exc, "response", None)
    try:
        body = str(getattr(response, "text", "") or "")
    except Exception:  # an unread streamed body
        body = ""
    return f"{exc} {body[:2000]}"


def classify_error(exc: BaseException) -> str:
    """retry | endpoint | context | bad_request"""
    exc = root_error(exc)
    if _litellm_error(exc, "ContextWindowExceededError"):
        return "context"
    status = getattr(exc, "status_code", None)
    if is_out_of_credits(str(exc)) or status == 402:
        # Out of credits (402 Payment Required, LiteLLM's APIError): waiting does not help, and the request itself is
        # fine, so move to the next key, endpoint or model.
        return "endpoint"
    if _litellm_error(exc, "RateLimitError", "InternalServerError", "ServiceUnavailableError"):
        return "retry"
    if _litellm_error(exc, "Timeout", "APIConnectionError"):
        return "retry"
    if _litellm_error(exc, "AuthenticationError", "PermissionDeniedError", "NotFoundError"):
        return "endpoint"
    if _litellm_error(exc, "BadRequestError") or (isinstance(exc, DirectError) and status == 400):
        text = _error_text(exc)
        if HOST_DOWN.search(text):
            return "endpoint"
        return "context" if CONTEXT_OVERFLOW.search(text) else "bad_request"
    if isinstance(status, int):
        if status == 429 or status >= 500:
            return "retry"
        if status in (401, 403, 404):
            return "endpoint"
        if 400 <= status < 500:
            return "bad_request"
    return "retry"


class StalledEndpoint(TimeoutError):
    """The host sent nothing at all within FIRST_CHUNK_TIMEOUT_S: it is stalled, so the next endpoint is tried."""


def first_chunk_limit(model: ModelSpec) -> float | None:
    """How long a call waits for its first chunk before the host counts as stalled (ADR 0015 D2). None (only the
    request timeout applies) for models that may reason for minutes before they send anything, as ADR 0011 point 5
    intended: models that take `reasoning_effort` (GPT-5.5 streams no reasoning on Chat Completions) and Claude
    (thinking is on by default). Models that stream their reasoning, or do not reason, start within seconds."""
    if model.supports.reasoning_effort or model.quirks.keep_thinking_blocks:
        return None
    return FIRST_CHUNK_TIMEOUT_S


async def iter_with_idle_limit(
    stream: Any, idle_s: float, first_s: float | None = None
) -> AsyncIterator[Any]:
    """The stream's chunks; after the first one, `TimeoutError` when the next does not come within `idle_s`.
    `first_s` limits the wait for the first chunk (StalledEndpoint)."""
    iterator = stream.__aiter__()
    started = False
    while True:
        try:
            if started:
                chunk = await asyncio.wait_for(iterator.__anext__(), idle_s)
            elif first_s is not None:
                chunk = await asyncio.wait_for(iterator.__anext__(), first_s)
            else:
                chunk = await iterator.__anext__()
        except StopAsyncIteration:
            return
        except TimeoutError as exc:
            if not started:
                raise StalledEndpoint(f"the stream sent nothing for {first_s or 0:.0f} s") from exc
            raise TimeoutError(f"the stream sent nothing for {idle_s:.0f} s") from exc
        started = True
        yield chunk


def is_timeout(exc: BaseException) -> bool:
    return isinstance(exc, TimeoutError) or _litellm_error(exc, "Timeout")


# No server answered at all. With LiteLLM 1.112, a stopped LM Studio gives InternalServerError (500) "Lm_studioException
# - Connection error." over the OpenAI SDK's APIConnectionError and httpx.ConnectError; a stopped Ollama gives
# APIConnectionError "All connection attempts failed".
CONNECTION_FAILED = re.compile(
    r"connection error|connection refused|all connection attempts failed|connect call failed", re.I
)


def is_connection_error(exc: BaseException) -> bool:
    """The host could not be reached (connection refused, no server listening), as opposed to a slow or busy one."""
    seen: set[int] = set()
    e: BaseException | None = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if is_timeout(e):
            return False
        if isinstance(e, ConnectionError) or _litellm_error(e, "APIConnectionError"):
            return True
        if CONNECTION_FAILED.search(str(e)):
            return True
        inner = getattr(e, "original_exception", None)
        e = inner if isinstance(inner, BaseException) else (e.__cause__ or e.__context__)
    return False


def backoff_s(attempt: int, rng: random.Random | None = None) -> float:
    """1, 2, 4, 8, then 16 s each time, with +/-25 % jitter."""
    base = float(2 ** min(attempt, 4))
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
        response_cache: ResponseCache | None = None,
        response_cache_ttl_s: int | None = None,
        spend_guard: SpendGuard | None = None,
    ) -> None:
        self.registry = registry or get_registry()
        self.spend_guard = spend_guard
        self.response_cache = response_cache
        self.response_cache_ttl_s = (
            get_settings().RESPONSE_CACHE_TTL_S if response_cache_ttl_s is None else response_cache_ttl_s
        )
        self.health: HealthStore = health or MemoryHealthStore()
        self.bucket = bucket or NullBucket()
        self._fake = fake
        self.sleep = sleep
        self.max_retries = max_retries
        self.rng = rng
        # (endpoint id, key env) -> monotonic time until which a refused key is left out (ADR 0017)
        self._key_rest: dict[tuple[str, str], float] = {}

    @property
    def guard(self) -> SpendGuard | None:
        return self.spend_guard or _spend_guard

    @property
    def fake(self) -> FakeModel:
        if self._fake is None:
            self._fake = FakeModel(get_settings().FAKE_SCRIPTS_DIR)
        return self._fake

    def select(
        self,
        req: LlmRequest,
        health: dict[str, HealthState],
        exclude: list[str],
        last_error: str = "",
    ) -> Selection:
        try:
            return self.registry.select(
                req.role, req.profile, health=health, exclude=exclude, only_model=req.pin_model
            )
        except NoModelAvailable as exc:
            if req.pin_model and any(
                self.registry.skip_reason(ep) is None for ep in self.registry.model(req.pin_model).endpoints
            ):
                # A run's model that is set up went away: failed in this call, or already marked unhealthy by another
                # call (a 503 seen by a parallel session). Either way the caller should move to the next model
                # (planner: a new run; executor: E7), not report a missing key. Say why: a 429 from a free tier reads
                # very differently from a model that sends broken tool calls. A model with no key stays
                # no_model_available.
                reason = last_error or "; ".join(f"{eid}: {r}" for eid, r in exc.skipped)
                why = f" (last error: {reason[:160]})" if reason else ""
                raise LlmError(
                    "model_unavailable",
                    f"{req.pin_model} is not reachable on any endpoint{why}",
                    retryable=True,
                    details={"skipped": exc.skipped},
                ) from exc
            code, message = self.registry.none_left(req.role, req.profile)
            raise LlmError(
                code, message, retryable=code == "models_busy", details={"skipped": exc.skipped}
            ) from exc

    async def complete(
        self, req: LlmRequest, *, on_delta: OnDelta | None = None, on_retry: OnRetry | None = None
    ) -> LlmResult:
        health = await self.health.load()
        failed: list[tuple[str, str]] = []
        attempts_total = 0
        cache_key_: str | None = None
        while True:
            sel = self.select(req, health, [eid for eid, _ in failed], failed[-1][1] if failed else "")
            ep = sel.endpoint
            last_error = ""
            if self._cache_on(req, sel):
                cache_key_ = cache_key(
                    model_key=sel.model_key,
                    role=req.role,
                    messages=req.messages,
                    tools=sort_tools(req.tools),
                    max_tokens=req.max_tokens,
                )
                hit = await self.response_cache.get(cache_key_)  # type: ignore[union-attr]
                if hit is not None:
                    cached = self._from_cache(sel, req, hit)
                    if cached is not None and (req.cache_check is None or req.cache_check(cached.text)):
                        return cached
            attempt = 0
            rate_waited = 0.0  # seconds spent waiting out this endpoint's rate limit (ADR 0024)
            # Every way out is below: retries stop at max_retries, rate-limit waits at RATE_LIMIT_WAIT_S (they raise
            # `attempt` for the backoff step but are not bounded by max_retries, so a wait is always followed by a call).
            while True:
                attempts_total += 1
                key_env: str | None = None
                if not ep.is_free and self.guard is not None:
                    # The hard limit, before every paid attempt (retries too: a broken-off attempt may have just used
                    # the budget up): whatever route led here, a policy changed in the middle of a turn or a free
                    # role whose list goes on to a paid model, no paid call once a budget of this run is used up
                    # (ADR 0054).
                    await self.guard.before_paid_call(req, sel)
                try:
                    if not ep.is_fake:
                        key_env = await self._take_key(ep)
                    if req.timeout_s and not ep.is_fake:
                        result = await asyncio.wait_for(
                            self._call_once(sel, req, on_delta, key_env), req.timeout_s + 5
                        )
                    else:
                        result = await self._call_once(sel, req, on_delta, key_env)
                except Exception as exc:
                    kind = classify_error(exc)
                    root = root_error(exc)
                    if (req.timeout_s and is_timeout(exc)) or isinstance(root, StalledEndpoint):
                        # Too slow for a quick call, or no first byte at all: move on instead of waiting again.
                        kind = "endpoint"
                    local = bool(ep.api_base_env)
                    if local and (kind == "context" or (kind == "retry" and is_connection_error(exc))):
                        # A local server (LM Studio, Ollama: ADR 0022). Its real context is its load setting, which
                        # can be below the registry's figure; and a server that is not running refuses at once, so
                        # retrying it for half a minute helps nobody. The next model may take this call, and the
                        # endpoint is parked so the next call does not try it again.
                        kind = "endpoint"
                    last_error = f"{type(root).__name__}: {redact_text(str(root))[:300]}"
                    log.warning(
                        "llm.call_failed",
                        endpoint=ep.id,
                        kind=kind,
                        attempt=attempt,
                        error_type=type(exc).__name__,
                    )
                    if key_env is not None and self._rest_key(ep, key_env, root, last_error):
                        # This key was refused (429, 401/403, no credits) and another key of the host is ready:
                        # use it at once. Not a retry: the request itself did nothing wrong (ADR 0017).
                        log.info("llm.key_switch", endpoint=ep.id, key_env=key_env)
                        continue
                    if kind == "context":
                        raise LlmError(
                            "context_too_long", "The conversation is longer than the model's context"
                        ) from exc
                    if kind == "bad_request":
                        if (
                            is_thinking_binding_error(str(root))
                            and has_thinking(req.messages)
                            and attempt < self.max_retries
                        ):
                            # Claude 5.5 binds each thinking block to the history before it, and masking or
                            # compaction edited that history. A history with no thinking blocks is valid: retry once.
                            log.warning("llm.thinking_binding_mismatch", endpoint=ep.id, attempt=attempt)
                            req = replace(req, messages=without_thinking(req.messages))
                            attempt += 1
                            continue
                        raise LlmError("bad_request", last_error, details={"endpoint": ep.id}) from exc
                    if kind == "retry" and is_rate_limit(root, last_error):
                        # Every key of the host is over its limit: wait for the first one to be ready again (or
                        # the host's Retry-After) instead of moving to a slower or paid model at once (ADR 0024).
                        wait_rl = self._rate_limit_wait(ep, req, root, attempt, rate_waited)
                        if wait_rl is None:
                            break
                        rate_waited += wait_rl
                        log.info("llm.rate_limit_wait", endpoint=ep.id, wait_s=round(wait_rl, 1))
                        if on_retry is not None:
                            await on_retry(ep.id, attempt + 1, wait_rl)
                        await self.sleep(wait_rl)
                        attempt += 1
                        continue
                    tries = self.max_retries if ep.max_retries is None else ep.max_retries
                    if kind == "endpoint" or attempt >= tries:
                        break
                    wait = backoff_s(attempt, self.rng)
                    if on_retry is not None:
                        await on_retry(ep.id, attempt + 1, wait)
                    await self.sleep(wait)
                    attempt += 1
                    continue
                result.attempts = attempts_total
                result.failed_endpoints = list(failed)
                result.warning = sel.warning
                await self.health.ok(ep.id, result.latency_ms)
                if (
                    cache_key_ is not None
                    and self._cache_on(req, sel)
                    and (req.cache_check is None or req.cache_check(result.text))
                ):
                    await self._to_cache(cache_key_, result)
                return result
            failed.append((ep.id, last_error))
            await self.health.unhealthy(ep.id, last_error, ep.rest_minutes)
            health[ep.id] = HealthState("unhealthy", None)  # skip it for the rest of this request too

    # ------------------------------------------------------------ response cache (ADR 0010)
    def _cache_on(self, req: LlmRequest, sel: Selection) -> bool:
        return (
            req.cacheable
            and self.response_cache is not None
            and self.response_cache_ttl_s > 0
            and not sel.endpoint.is_fake
            and not req.tools
        )

    def _from_cache(self, sel: Selection, req: LlmRequest, hit: dict[str, Any]) -> LlmResult | None:
        try:
            text = str(hit["text"])
            assistant = dict(hit["assistant_message"])
        except (KeyError, TypeError, ValueError):
            return None
        zero = Decimal(0)
        log.info("llm.cache_hit", role=req.role, model=sel.model_key)
        return LlmResult(
            role=req.role,
            model_key=sel.model_key,
            endpoint_id=sel.endpoint.id,
            tier=sel.model.tier,
            display_name=sel.model.display_name,
            text=text,
            tool_calls=[],
            assistant_message=assistant,
            finish_reason="stop",
            usage=TokenUsage(),
            costs=Costs(zero, zero, zero),
            latency_ms=0,
            ttft_ms=None,
            attempts=0,
            warning=sel.warning,
            cached=True,
        )

    async def _to_cache(self, key: str, result: LlmResult) -> None:
        # Only complete answers: a reply cut off at the token limit, or with tool calls, is not stored.
        if result.finish_reason != "stop" or result.tool_calls or not result.text.strip():
            return
        assistant = {k: v for k, v in result.assistant_message.items() if k in {"role", "content"}}
        await self.response_cache.set(  # type: ignore[union-attr]
            key, {"text": result.text, "assistant_message": assistant}, self.response_cache_ttl_s
        )

    async def test_endpoint(self, endpoint_id: str) -> LlmResult:
        """Models page "Test connection": one tiny request to one endpoint, no retries or fallback (about 10 tokens
        out). Health is updated with the result. Raises LlmError when the endpoint has no key or the call fails."""
        key, model, ep = self.registry.endpoint(endpoint_id)
        if not self.registry.has_key(ep):
            raise LlmError("no_key", f"{self.registry.missing_env(ep)} is not set in .env")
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

    # ------------------------------------------------------------ spare keys (ADR 0017)
    async def _take_key(self, ep: Endpoint) -> str | None:
        """The key for the next call: the first key that is not resting and has room in its rpm budget, main key
        first, so a spare key is used only when needed. With one key: wait for its budget, as before."""
        names = self.registry.key_envs(ep)
        if len(names) <= 1:
            await self.bucket.acquire(ep.id, ep.rpm)
            return names[0] if names else None
        now = time.monotonic()
        ready = [n for n in names if self._key_rest.get((ep.id, n), 0.0) <= now] or names
        for name in ready:
            if await self.bucket.try_acquire(key_bucket(ep, name), ep.rpm) <= 0:
                return name
        await self.bucket.acquire(key_bucket(ep, ready[0]), ep.rpm)
        return ready[0]

    def _rate_limit_wait(
        self, ep: Endpoint, req: LlmRequest, root: BaseException, attempt: int, waited: float
    ) -> float | None:
        """How long to wait before the next try on a rate-limited endpoint; None when its wait budget is spent.
        The wait is the longest of: the usual backoff, the host's Retry-After, and the time until the first
        resting key of the host is ready again. A quick call (one with a timeout) waits no longer than that."""
        budget = RATE_LIMIT_WAIT_S if not req.timeout_s else min(RATE_LIMIT_WAIT_S, float(req.timeout_s))
        left = budget - waited
        if left < 1.0:
            return None
        names = self.registry.key_envs(ep)
        ready_in = 0.0
        if len(names) >= 2:
            now = time.monotonic()
            ready_in = max(0.0, min(self._key_rest.get((ep.id, n), 0.0) - now for n in names))
        wait = max(backoff_s(attempt, self.rng), retry_after_s(root) or 0.0, ready_in)
        return min(wait, left)

    def _rest_key(self, ep: Endpoint, key_env: str, root: BaseException, error: str) -> bool:
        """Rest a key the host refused; True when another key of the endpoint is ready to take the call."""
        rest_s = key_rest_s(root, error)
        names = self.registry.key_envs(ep)
        if rest_s is None or len(names) < 2:
            return False
        now = time.monotonic()
        self._key_rest[(ep.id, key_env)] = now + rest_s
        return any(self._key_rest.get((ep.id, n), 0.0) <= now for n in names if n != key_env)

    async def _call_once(
        self, sel: Selection, req: LlmRequest, on_delta: OnDelta | None, key_env: str | None = None
    ) -> LlmResult:
        if sel.endpoint.is_fake:
            return await self._call_fake(sel, req, on_delta)
        if sel.endpoint.client == "direct":
            return await self._call_direct(sel, req, on_delta, key_env)
        if sel.endpoint.client == "anthropic":
            return await self._call_anthropic(sel, req, on_delta, key_env)
        return await self._call_live(sel, req, on_delta, key_env)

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
        priced: Endpoint | None = None,
    ) -> LlmResult:
        """`priced`: the endpoint whose price the call costs, when another model answered it (a server-side fallback)."""
        costs = costs_for(usage, priced or sel.endpoint, self.registry.reference_price())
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
            cache_mode=cache_mode(sel.model, sel.endpoint),
            run_key=req.run_key,
            # The limit a live call gets, so a scripted model runs out of room where a real one would (ADR 0037).
            max_tokens=self.max_tokens(sel, req),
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

    def max_tokens(self, sel: Selection, req: LlmRequest) -> int:
        """The call's output limit: its own, else the role's (`role_limits`), never above the model's."""
        limit = self.registry.role_limit(req.role)
        role_max = limit.max_output_tokens if limit else None
        return min(req.max_tokens or role_max or sel.model.max_output, sel.model.max_output)

    def request_kwargs(self, sel: Selection, req: LlmRequest, key_env: str | None = None) -> dict[str, Any]:
        """The LiteLLM call for a live endpoint (also used by tests to check the cache prefix bytes). `key_env`:
        which of the endpoint's keys to send (default: its first key that is set)."""
        model, ep = sel.model, sel.endpoint
        limit = self.registry.role_limit(req.role)
        messages = [
            {k: v for k, v in m.items() if k != claude.ORDER_KEY}  # only the Claude client reads it
            for m in prepare_messages(req.messages, explicit_cache=cache_mode(model, ep) == "explicit")
        ]
        kwargs: dict[str, Any] = {
            "model": ep.litellm_model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_tokens": self.max_tokens(sel, req),
            "timeout": req.timeout_s or REQUEST_TIMEOUT_S,
            "num_retries": 0,  # LiteLLM's own retry wrapper: off, this client retries
        }
        if ep.provider in OPENAI_SDK_PROVIDERS:
            # These hosts go through the OpenAI SDK, which retries 429/5xx twice by default. LiteLLM only passes
            # max_retries on to the SDK client when it is an allowed param (checked with LiteLLM 1.112.2).
            kwargs["max_retries"] = 0
            kwargs["allowed_openai_params"] = ["max_retries"]
        key = self.registry.key_for(ep, key_env) or self.registry.key_for(ep)
        if key:
            kwargs["api_key"] = key
        api_base = self.registry.api_base_for(ep)
        if api_base:
            kwargs["api_base"] = api_base
        tools = sort_tools(req.tools)
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if ep.extra_body:
            kwargs["extra_body"] = ep.extra_body
        if limit and limit.reasoning_effort and model.supports.reasoning_effort:
            kwargs["reasoning_effort"] = limit.reasoning_effort  # an endpoint's own params (below) still win
        if limit and not limit.thinking and ep.no_thinking_params:
            # ADR 0013: tiny jobs need no hidden reasoning. extra_body is merged with the endpoint's own.
            for k, v in ep.no_thinking_params.items():
                if k == "extra_body" and isinstance(v, dict):
                    kwargs["extra_body"] = {**kwargs.get("extra_body", {}), **v}
                else:
                    kwargs[k] = v
        if ep.params:
            kwargs.update(ep.params)
        return kwargs

    async def _call_direct(
        self, sel: Selection, req: LlmRequest, on_delta: OnDelta | None, key_env: str | None = None
    ) -> LlmResult:
        """Without LiteLLM (ADR 0048)."""
        ep = sel.endpoint
        kwargs = self.request_kwargs(sel, req, key_env)
        extra = kwargs.pop("extra_body", None) or {}
        for name in ("timeout", "num_retries", "max_retries", "allowed_openai_params", "api_base"):
            kwargs.pop(name, None)
        started = time.monotonic()
        ttft: float | None = None

        async def on_text(piece: str) -> None:
            nonlocal ttft
            ttft = ttft or time.monotonic()
            if on_delta is not None:
                await on_delta(piece)

        key = kwargs.pop("api_key", "")
        body = {**kwargs, **extra, "model": ep.litellm_model.split("/", 1)[1]}
        try:
            reply = await direct.chat(
                base=str(ep.api_base), key=key, body=body, idle_s=DIRECT_IDLE_TIMEOUT_S, on_text=on_text
            )
        except direct.NothingReceived as exc:
            raise StalledEndpoint(str(exc)) from exc
        assistant: dict[str, Any] = {"role": "assistant", "content": reply.text or None}
        if reply.tool_calls:
            assistant["tool_calls"] = reply.tool_calls
        return self._result(
            sel,
            req,
            text=reply.text,
            calls=parse_tool_calls(reply.tool_calls),
            assistant=assistant,
            finish=reply.finish,
            usage=normalize_usage(reply.usage, prompt_includes_cache=ep.prompt_includes_cache),
            started=started,
            ttft=ttft,
        )

    async def _call_anthropic(
        self, sel: Selection, req: LlmRequest, on_delta: OnDelta | None, key_env: str | None = None
    ) -> LlmResult:
        """Claude over Anthropic's own API, without LiteLLM (ADR 0054). Thinking and effort are the model's defaults, as
        on the LiteLLM path; an endpoint sets others in `params`."""
        model, ep = sel.model, sel.endpoint
        messages = prepare_messages(req.messages, explicit_cache=cache_mode(model, ep) == "explicit")
        system, history = claude.to_messages(messages)
        params = {**(ep.extra_body or {}), **(ep.params or {})}
        limit = self.registry.role_limit(req.role)
        if limit and not limit.thinking and ep.no_thinking_params:
            params.update(ep.no_thinking_params)  # ADR 0013
        started = time.monotonic()
        ttft: float | None = None

        async def on_text(piece: str) -> None:
            nonlocal ttft
            ttft = ttft or time.monotonic()
            if on_delta is not None:
                await on_delta(piece)

        requested = ep.litellm_model.split("/", 1)[1]
        seen: dict[str, int] = {}  # tokens the stream has counted so far
        answering = [requested]  # the model that answers: another one after a server-side fallback

        def on_usage(usage: dict[str, int], served: str) -> None:
            seen.update(usage)
            answering[0] = served or requested

        try:
            reply = await claude.chat(
                key=self.registry.key_for(ep, key_env) or self.registry.key_for(ep) or "",
                model=requested,
                max_tokens=self.max_tokens(sel, req),
                system=system,
                messages=history,
                tools=claude.to_tools(sort_tools(req.tools)),
                params=params,
                base_url=self.registry.api_base_for(ep),
                idle_s=STREAM_IDLE_TIMEOUT_S,
                on_text=on_text,
                on_usage=on_usage,
            )
        except BaseException as exc:
            # Stopped by the user, too slow, or cut off after the reply had begun: Anthropic bills what it had read
            # and written, so the budgets must count it too (ADR 0054). An error the API answered with is not billed.
            if seen and claude.billed(exc):
                await self._lost_spend(sel, req, seen, self._served(ep, requested, answering[0]))
            raise
        assistant: dict[str, Any] = {"role": "assistant", "content": reply.text or None}
        if reply.tool_calls:
            assistant["tool_calls"] = reply.tool_calls
        if reply.thinking_blocks and model.quirks.keep_thinking_blocks:
            assistant["thinking_blocks"] = reply.thinking_blocks
            if reply.order:
                assistant[claude.ORDER_KEY] = reply.order
        priced = self._served(ep, requested, reply.model)
        return self._result(
            sel,
            req,
            text=reply.text,
            calls=parse_tool_calls(reply.tool_calls),
            assistant=assistant,
            finish=reply.finish,
            usage=normalize_usage(reply.usage, prompt_includes_cache=False),
            started=started,
            ttft=ttft,
            priced=priced,
        )

    def _served(self, ep: Endpoint, requested: str, served: str) -> Endpoint | None:
        """The endpoint whose price a Claude call costs when another model answered it: after a server-side fallback
        Anthropic bills the fallback model's rates (Sonnet 5 reads its cache at twice Sonnet 5.5's price). None: the
        requested one."""
        if not served or served == requested:
            return None
        for _, _, other in self.registry.all_endpoints():
            if other.client == "anthropic" and other.litellm_model == f"anthropic/{served}":
                return other
        log.warning("llm.served_model_unpriced", endpoint=ep.id, served=served)
        return None

    async def _lost_spend(
        self, sel: Selection, req: LlmRequest, seen: dict[str, int], priced: Endpoint | None
    ) -> None:
        guard = self.guard
        if guard is None:
            return
        usage = normalize_usage(seen, prompt_includes_cache=False)
        costs = costs_for(usage, priced or sel.endpoint, self.registry.reference_price())
        try:
            # Shielded: the row is written even when the call was stopped because its task was cancelled.
            await asyncio.shield(guard.lost_spend(req, sel, usage, costs))
        except Exception as exc:  # never in place of the call's own error
            log.warning(
                "llm.lost_spend_not_recorded", endpoint=sel.endpoint.id, error_type=type(exc).__name__
            )

    async def _call_live(
        self, sel: Selection, req: LlmRequest, on_delta: OnDelta | None, key_env: str | None = None
    ) -> LlmResult:
        import litellm

        model, ep = sel.model, sel.endpoint
        kwargs = self.request_kwargs(sel, req, key_env)
        messages = kwargs["messages"]

        started = time.monotonic()
        ttft: float | None = None
        chunks: list[Any] = []
        pieces: list[str] = []
        limit_s = first_chunk_limit(model)
        first_s: float | None = None
        if limit_s is None:
            stream = await litellm.acompletion(**kwargs)
        else:
            try:
                stream = await asyncio.wait_for(litellm.acompletion(**kwargs), limit_s)
            except TimeoutError as exc:
                raise StalledEndpoint(f"no response within {limit_s:.0f} s") from exc
            first_s = max(1.0, limit_s - (time.monotonic() - started))
        async for chunk in iter_with_idle_limit(stream, STREAM_IDLE_TIMEOUT_S, first_s=first_s):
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
