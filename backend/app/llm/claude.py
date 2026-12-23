"""Claude over Anthropic's own Messages API, for endpoints with `client: anthropic` (ADR 0054).

The free public site does without LiteLLM (ADR 0048), and Anthropic's OpenAI-compatible interface caches no prompts, so a
Claude call there goes through the official `anthropic` SDK. The agent keeps its history in the OpenAI chat format that
LiteLLM uses; this module turns it into a Messages request, and the reply back:
- system messages become the top-level `system`, in order (as LiteLLM sends them);
- an assistant turn is its thinking blocks as they came, then its text, then a `tool_use` block per tool call;
- the tool messages after it become `tool_result` blocks at the start of the next user message, and a call that has no
  result gets an error result, because the API refuses a `tool_use` without one;
- `cache: True` markers (prepare_messages) arrive as cache_control on the last block of a message and stay there;
- a reply whose blocks were interleaved (a thinking block between two calls) keeps that order in `block_order`, because
  Claude 5.5 checks each thinking block against everything before it.

The SDK takes about 70 MB and over a second of CPU to load (2026-12-23, anthropic 2.25.0): it is loaded in a thread,
by warm_up() at start or by the first call, so that loading it does not stop a server with a tenth of a CPU.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.llm.direct import DirectError, NothingReceived, tls_context

CONNECT_TIMEOUT_S = 20.0
# Anthropic's error types as the HTTP status the model client reads. An error event inside a stream has status 200.
ERROR_STATUS = {
    "invalid_request_error": 400,
    "authentication_error": 401,
    "billing_error": 402,
    "permission_error": 403,
    "not_found_error": 404,
    "request_too_large": 413,
    "rate_limit_error": 429,
    "api_error": 500,
    "timeout_error": 504,
    "overloaded_error": 529,
}
# stop_reason -> the OpenAI finish_reason the agent reads. A refusal ends the turn like a content filter does with
# LiteLLM; on Sonnet 5.5 the server-side fallback (`fallbacks` in the endpoint's params) answers most of them first.
FINISH = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "pause_turn": "stop",
    "tool_use": "tool_calls",
    "max_tokens": "length",
    "model_context_window_exceeded": "length",
    "refusal": "content_filter",
}
THINKING_TYPES = frozenset({"thinking", "redacted_thinking"})
NOT_ID = re.compile(r"[^a-zA-Z0-9_-]")  # Anthropic's tool_use ids
EMPTY = "(empty)"
NO_RESULT = "This tool call has no result."
ORDER_KEY = "block_order"  # on an assistant message: its blocks' order, when it is not thinking, text, calls

_loading: asyncio.Task[Any] | None = None
_sdk: Any = None


@dataclass
class Reply:
    """`tool_calls` in OpenAI's format (arguments as a JSON string); `usage` with Anthropic's names (input_tokens leaves
    out the cache); `model` answered, which is another one after a server-side fallback. `order`: the blocks' order
    ("thinking", "text:<length>", "tool"), set only when it is not thinking, then text, then calls."""

    text: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    thinking_blocks: list[dict[str, Any]] = field(default_factory=list)
    finish: str = ""
    usage: dict[str, int] = field(default_factory=dict)
    model: str = ""
    order: list[str] = field(default_factory=list)


def warm_up() -> None:
    """Load the SDK in a thread now, so the first Claude call does not hold the event loop while it loads."""
    global _loading
    loop = asyncio.get_running_loop()
    stale = _loading is not None and (
        _loading.get_loop() is not loop
        or (_loading.done() and (_loading.cancelled() or _loading.exception()))
    )
    if _sdk is None and (_loading is None or stale):
        _loading = loop.create_task(asyncio.to_thread(importlib.import_module, "anthropic"))
        # A failure shows again at the next call, which starts a new load.
        _loading.add_done_callback(lambda t: t.cancelled() or t.exception())


async def load_sdk() -> Any:
    """The `anthropic` module, loaded off the event loop: a call never holds the loop for the 12 s that loading it takes
    on the public site, even when warm_up() did not run (a key saved on the Settings page) or has not finished."""
    global _sdk
    if _sdk is None:
        warm_up()
        assert _loading is not None
        _sdk = await asyncio.shield(_loading)
    return _sdk


# ---------------------------------------------------------------- request


def _text_blocks(content: Any) -> list[dict[str, Any]]:
    """A message's content as text blocks (cache_control kept). The API refuses empty text blocks."""
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content.strip() else []
    blocks: list[dict[str, Any]] = []
    for part in content if isinstance(content, list) else [content]:
        if isinstance(part, str):
            part = {"type": "text", "text": part}
        if not isinstance(part, dict) or part.get("type") != "text":
            continue  # the agent's history holds text only
        text = str(part.get("text") or "")
        if not text.strip():
            if part.get("cache_control") and blocks:
                blocks[-1]["cache_control"] = part["cache_control"]
            continue
        block: dict[str, Any] = {"type": "text", "text": text}
        if part.get("cache_control"):
            block["cache_control"] = part["cache_control"]
        blocks.append(block)
    return blocks


def _tool_input(arguments: Any) -> dict[str, Any]:
    if isinstance(arguments, dict):
        return arguments
    try:
        value = json.loads(arguments or "{}")
    except (TypeError, ValueError):
        return {}  # a call another model wrote badly: its result already says so
    return value if isinstance(value, dict) else {}


def to_messages(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The OpenAI-format history (after prepare_messages) as Anthropic's `system` and `messages`."""
    system: list[dict[str, Any]] = []
    # {"role", "results": [tool_result blocks], "blocks": [other blocks]}
    turns: list[dict[str, Any]] = []
    # (the history's call id, the id sent) of calls still waiting for a result
    pending: list[tuple[str, str]] = []
    used: set[str] = set()

    def user_turn() -> dict[str, Any]:
        if not turns or turns[-1]["role"] != "user":
            turns.append({"role": "user", "results": [], "blocks": []})
        return turns[-1]

    def close_pending() -> None:
        if pending:
            results = user_turn()["results"]
            results.extend(
                {"type": "tool_result", "tool_use_id": sent, "content": NO_RESULT, "is_error": True}
                for _, sent in pending
            )
            pending.clear()

    def sent_id(original: str) -> str:
        sid = NOT_ID.sub("_", original) or f"toolu_{len(used) + 1}"
        base, n = sid, 2
        while sid in used:  # ids must be unique in the conversation
            sid, n = f"{base}_{n}", n + 1
        used.add(sid)
        return sid

    for m in messages:
        role = m.get("role")
        if role == "system":
            system.extend(_text_blocks(m.get("content")))
        elif role == "tool":
            original = str(m.get("tool_call_id") or "")
            match = next((p for p in pending if p[0] == original), None)
            content = _text_blocks(m.get("content"))
            if match is None:
                # A result with no call in the turn before it: keep what it says, as text.
                user_turn()["blocks"].extend(content)
                continue
            pending.remove(match)
            cache = content[-1].pop("cache_control", None) if content else None
            result: dict[str, Any] = {
                "type": "tool_result",
                "tool_use_id": match[1],
                "content": content or [{"type": "text", "text": EMPTY}],
            }
            if cache:
                result["cache_control"] = cache
            user_turn()["results"].append(result)
        elif role == "assistant":
            close_pending()
            thinking = [dict(b) for b in m.get("thinking_blocks") or [] if b.get("type") in THINKING_TYPES]
            texts = _text_blocks(m.get("content"))
            calls: list[dict[str, Any]] = []
            for call in m.get("tool_calls") or []:
                fn = call.get("function") or {}
                original = str(call.get("id") or "")
                sid = sent_id(original)
                pending.append((original, sid))
                calls.append(
                    {
                        "type": "tool_use",
                        "id": sid,
                        "name": str(fn.get("name") or "unknown"),
                        "input": _tool_input(fn.get("arguments")),
                    }
                )
            blocks = _in_order(m.get(ORDER_KEY), thinking, m.get("content"), calls)
            if blocks is None:
                blocks = [*thinking, *texts, *calls]
            if not any(b["type"] not in THINKING_TYPES for b in blocks):
                continue  # an empty reply: the API refuses an assistant message without content
            if turns and turns[-1]["role"] == "assistant":
                turns[-1]["blocks"].extend(blocks)
            else:
                turns.append({"role": "assistant", "results": [], "blocks": blocks})
        else:
            close_pending()
            user_turn()["blocks"].extend(_text_blocks(m.get("content")))
    close_pending()

    out: list[dict[str, Any]] = []
    for t in turns:
        content = [*t["results"], *t["blocks"]]  # tool results first: the API requires it
        out.append({"role": t["role"], "content": content or [{"type": "text", "text": EMPTY}]})
    if not out or out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": [{"type": "text", "text": EMPTY}]})
    return system, out


def _in_order(
    order: Any, thinking: list[dict[str, Any]], content: Any, calls: list[dict[str, Any]]
) -> list[dict[str, Any]] | None:
    """An assistant turn's blocks in the order the model wrote them, or None when the turn has no order or does not
    match it any more (edited, or written by another model)."""
    if not isinstance(order, list) or not order or not isinstance(content, str | None):
        return None
    text = content or ""
    lengths = [int(o[5:]) for o in order if isinstance(o, str) and o.startswith("text:") and o[5:].isdigit()]
    if (
        sum(lengths) != len(text)
        or order.count("tool") != len(calls)
        or order.count("thinking") < len(thinking)
    ):
        return None
    blocks: list[dict[str, Any]] = []
    left_thinking, left_calls, at = list(thinking), list(calls), 0
    for o in order:
        if o == "thinking":
            if left_thinking:  # left out once the thinking was taken off the history
                blocks.append(left_thinking.pop(0))
        elif o == "tool":
            blocks.append(left_calls.pop(0))
        elif isinstance(o, str) and o.startswith("text:") and o[5:].isdigit():
            piece = text[at : at + int(o[5:])]
            at += len(piece)
            if piece.strip():
                blocks.append({"type": "text", "text": piece})
        else:
            return None
    return blocks


def to_tools(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """OpenAI function tools as Anthropic tools."""
    out: list[dict[str, Any]] = []
    for t in tools or []:
        fn = t.get("function", t) if t.get("type") == "function" else t
        tool: dict[str, Any] = {
            "name": fn["name"],
            "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
        }
        if fn.get("description"):
            tool["description"] = fn["description"]
        out.append(tool)
    return out


# ---------------------------------------------------------------- reply


def usage_of(u: dict[str, Any]) -> dict[str, int]:
    """Tokens of the whole call. After a server-side fallback the top level counts only the attempt that answered, and
    `iterations` has every attempt."""
    names = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    parts = [p for p in u.get("iterations") or [] if isinstance(p, dict)]
    return {n: max(int(u.get(n) or 0), sum(int(p.get(n) or 0) for p in parts)) for n in names}


def from_message(msg: dict[str, Any]) -> Reply:
    """The final message (the SDK's, as a dict) in the agent's terms."""
    blocks = [b for b in msg.get("content") or [] if isinstance(b, dict)]
    stop = str(msg.get("stop_reason") or "")
    reply = Reply(model=str(msg.get("model") or ""), finish=FINISH.get(stop, "stop"))
    reply.usage = usage_of(msg.get("usage") or {})
    if stop == "refusal":
        # Declined, maybe in the middle of the answer: Anthropic says to leave out what came before. An empty reply
        # lets the agent try again or move on instead of taking half an answer as the whole one.
        return reply
    # After a server-side fallback inside the reply, the declined model's thinking and unfinished calls are not sent
    # back or run: only the blocks after the last switch count (text is kept, as the API allows).
    cut = max((i for i, b in enumerate(blocks) if b.get("type") == "fallback"), default=-1)
    order: list[str] = []
    for i, b in enumerate(blocks):
        kind = b.get("type")
        if kind == "text" and b.get("text"):
            reply.text += str(b["text"])
            order.append(f"text:{len(str(b['text']))}")
        elif kind in THINKING_TYPES and cut < 0:
            reply.thinking_blocks.append(b)
            order.append("thinking")
        elif kind == "tool_use" and i > cut:
            fn = {"name": str(b.get("name") or ""), "arguments": json.dumps(b.get("input") or {})}
            reply.tool_calls.append({"id": str(b.get("id") or ""), "type": "function", "function": fn})
            order.append("tool")
    usual = sorted(order, key=lambda o: 0 if o == "thinking" else 2 if o == "tool" else 1)
    if order != usual:
        reply.order = order
    if stop == "max_tokens" and reply.tool_calls and blocks and blocks[-1].get("type") == "tool_use":
        # The limit cut the last call off, and the SDK fills a cut-off input in as a valid but partial object (a file
        # with half its text). Broken JSON makes the agent say "invalid arguments" instead of running it. A call
        # before a cut-off thinking or text block is whole and stays as it is.
        fn = reply.tool_calls[-1]["function"]
        fn["arguments"] = fn["arguments"][:-1]
    if stop == "max_tokens" and not reply.text and not reply.tool_calls:
        # Every output token went to thinking: say so, so the agent handles it as running out of room (ADR 0037).
        reply.usage["reasoning_tokens"] = reply.usage.get("output_tokens", 0)
    return reply


# ---------------------------------------------------------------- call


def billed(exc: BaseException) -> bool:
    """Whether Anthropic bills a call that ended in this error after the reply had begun: yes, unless the API itself
    answered with an error (an overloaded or error event in the stream)."""
    return _sdk is None or not isinstance(exc.__cause__, _sdk.APIStatusError)


def _seconds(value: Any) -> float | None:
    try:
        return max(0.0, float(value)) if value is not None else None
    except (TypeError, ValueError):
        return None


def _error(exc: Any) -> DirectError:
    """An APIStatusError as the error the model client reads (status, message, Retry-After)."""
    body = exc.body if isinstance(exc.body, dict) else {}
    err = body.get("error", body)
    kind = str(err.get("type") or "") if isinstance(err, dict) else ""
    message = (err.get("message") if isinstance(err, dict) else None) or str(exc)
    details = err.get("details") if isinstance(err, dict) else None
    # A 429 with `enforced_spend_limit_reached` is the account's spend limit, not a rate limit: the model client reads
    # the code (QUOTA_MARKERS) and leaves the endpoint out for an hour instead of waiting a minute.
    code = details.get("error_code") if isinstance(details, dict) else None
    status = int(exc.status_code or 0)
    if status < 400:
        status = ERROR_STATUS.get(kind, 502)
    headers = getattr(exc.response, "headers", None) or {}
    named = f"{kind or 'error'} ({code})" if code else kind or "error"
    return DirectError(status, f"{named}: {message}"[:1000], _seconds(headers.get("retry-after")))


async def chat(
    *,
    key: str,
    model: str,
    max_tokens: int,
    system: list[dict[str, Any]],
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    params: dict[str, Any],
    idle_s: float,
    base_url: str | None = None,
    on_text: Callable[[str], Awaitable[None]] | None = None,
    on_usage: Callable[[dict[str, int], str], None] | None = None,
    http_client: Any = None,
) -> Reply:
    """One streamed Messages call. `params`: the endpoint's own request fields (thinking, output_config, fallbacks...);
    `betas` among them sends the call to the beta API with those beta headers. `idle_s`: the longest wait for the next
    bytes. `on_usage`: the tokens counted so far and the model that answers, as the stream reports them, so a call that
    is stopped or breaks off can still be charged (the input is billed once the reply has started)."""
    anthropic = await load_sdk()

    body: dict[str, Any] = {"model": model, "max_tokens": max_tokens, "messages": messages, **params}
    betas = body.pop("betas", None)
    if system:
        body["system"] = system
    if tools:
        body["tools"] = tools
        body.setdefault("tool_choice", {"type": "auto"})  # Claude 5.5 models refuse forced tool use
    if betas:
        body["betas"] = list(betas)
    client = anthropic.AsyncAnthropic(
        api_key=key,
        base_url=base_url or None,
        max_retries=0,  # the model client retries, and moves to the next model
        timeout=anthropic.Timeout(idle_s, connect=CONNECT_TIMEOUT_S),
        # Reading the certificates again for every call would hold the small server's loop for a third of a second.
        http_client=http_client or anthropic.DefaultAsyncHttpxClient(verify=tls_context()),
    )
    received = False
    try:
        async with client:
            api: Any = client.beta.messages if betas else client.messages
            async with api.stream(**body) as stream:
                async for event in stream:
                    received = True
                    if event.type in ("message_start", "message_delta") and on_usage is not None:
                        snapshot = stream.current_message_snapshot
                        on_usage(usage_of(snapshot.usage.to_dict()), str(snapshot.model or ""))
                    if event.type == "text" and event.text and on_text is not None:
                        await on_text(event.text)
                final = await stream.get_final_message()
    except anthropic.APIStatusError as exc:
        raise _error(exc) from exc
    except anthropic.APITimeoutError as exc:
        if received:
            raise TimeoutError(f"the stream sent nothing for {idle_s:.0f} s") from exc
        raise NothingReceived(f"no response within {idle_s:.0f} s") from exc
    except anthropic.APIConnectionError as exc:
        raise ConnectionError(f"{type(exc).__name__}: {exc}") from exc
    if not final.stop_reason:
        # The stream ended without its last events: a cut-off call would look whole (the SDK completes its JSON).
        raise DirectError(502, "the reply stopped in the middle")
    return from_message(final.to_dict())
