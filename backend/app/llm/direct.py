"""A small client for OpenAI-style chat completions, for endpoints with `client: direct` (ADR 0048).

LiteLLM needs 245 MB of memory, and on the free server's tenth of a CPU loading it stops the whole site for 45 s. The
free site calls one host only, so it does without. Checked live on 2026-12-21 with Google's OpenAI-compatible interface:
- tool calls come one per chunk, without `index`. The first of a reply carries `extra_content.google.thought_signature`,
  and a history without it is refused with a 400, so it goes back as it came;
- `completion_tokens` leaves out the thinking, which is in `total_tokens`;
- a 429 for "5 requests a minute" says "exceeded your current quota", the words other hosts use for an empty account.
  Only its `quotaId` tells a minute's limit from a day's.
"""

from __future__ import annotations

import json
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from functools import lru_cache
from types import SimpleNamespace
from typing import Any

import httpx

GOOGLE_HOST = "generativelanguage.googleapis.com"
# Google accepts this in place of the signature for a tool call that another model made (its "thought signatures" page).
NO_SIGNATURE = {"google": {"thought_signature": "skip_thought_signature_validator"}}
CONNECT_TIMEOUT_S = 20.0


class DirectError(Exception):
    """An error answer. It has the fields that the model client reads on LiteLLM's errors."""

    def __init__(self, status_code: int, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        headers = {} if retry_after is None else {"retry-after": str(retry_after)}
        self.response = SimpleNamespace(text=message, headers=headers)


class NothingReceived(TimeoutError):
    """The host sent nothing at all within the time limit."""


@dataclass
class Reply:
    text: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    finish: str = ""
    usage: dict[str, Any] = field(default_factory=dict)


@lru_cache(maxsize=1)
def tls_context() -> ssl.SSLContext:
    """Read once: reading the certificates takes a third of a second on the small server."""
    return httpx.create_ssl_context()


def _number(value: Any) -> float | None:
    try:
        return max(0.0, float(str(value).removesuffix("s")))
    except ValueError:
        return None


def error_from(status: int, body: str, headers: Any = None) -> DirectError:
    """The host's message in one line, with the reason of a 429 in words that is_out_of_credits() reads correctly."""
    try:
        data = json.loads(body)
        data = data[0] if isinstance(data, list) else data
        error = data.get("error", data)
        message = str(error.get("message") or body) if isinstance(error, dict) else str(error)
        details = (
            [d for d in error.get("details") or [] if isinstance(d, dict)] if isinstance(error, dict) else []
        )
    except (ValueError, AttributeError, IndexError):
        message, details = body.strip() or "no message", []
    wait = _number((headers or {}).get("retry-after"))
    for d in details:
        if d.get("retryDelay"):
            wait = _number(d["retryDelay"])
    if status == 429:
        broken = [v for d in details for v in d.get("violations") or [] if isinstance(v, dict)]
        quotas = {str(v.get("quotaId")): v.get("quotaValue") for v in broken}
        daily = next((v for k, v in quotas.items() if "PerDay" in k), None)
        if any("PerDay" in k for k in quotas):
            message, wait = (
                f"insufficient_quota: the free requests of today are used up ({daily} a day)",
                None,
            )
        elif quotas:
            message = "Too many requests: the free limit is " + ", ".join(
                f"{v} ({k})" for k, v in quotas.items()
            )
    return DirectError(status, message[:1000], wait)


def outgoing(messages: list[dict[str, Any]], google: bool) -> list[dict[str, Any]]:
    """The history as the host takes it: no other provider's thinking, and for Google a signature on each reply."""
    out = []
    for m in messages:
        msg = {k: v for k, v in m.items() if k not in {"thinking_blocks", "reasoning_content", "block_order"}}
        calls = msg.get("tool_calls")
        if google and calls and not calls[0].get("extra_content"):
            msg["tool_calls"] = [{**calls[0], "extra_content": NO_SIGNATURE}, *calls[1:]]
        out.append(msg)
    return out


def _add_call(calls: list[dict[str, Any]], delta: dict[str, Any]) -> None:
    """Join a piece of a tool call to its call: by `index` (OpenAI), or a new `id` starts the next one (Google)."""
    index, cid = delta.get("index"), delta.get("id")
    call = next((c for c in reversed(calls) if index is not None and c["index"] == index), None)
    if call is None and index is None and calls and (not cid or calls[-1]["id"] == cid):
        call = calls[-1]
    if call is None or (cid and call["id"] and call["id"] != cid):
        call = {"index": index, "id": "", "type": "function", "function": {"name": "", "arguments": ""}}
        calls.append(call)
    call["id"] = call["id"] or cid or ""
    fn = delta.get("function") or {}
    call["function"]["name"] += fn.get("name") or ""
    call["function"]["arguments"] += fn.get("arguments") or ""
    if delta.get("extra_content"):
        call["extra_content"] = delta["extra_content"]


def _usage(u: dict[str, Any]) -> dict[str, Any]:
    prompt, completion = int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
    thinking = int(u.get("total_tokens") or 0) - prompt - completion
    if thinking <= 0:
        return u
    details = {**(u.get("completion_tokens_details") or {}), "reasoning_tokens": thinking}
    return {**u, "completion_tokens": completion + thinking, "completion_tokens_details": details}


async def _events(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """The JSON of each `data:` line. Split on newlines only: httpx's own line reader also splits inside a JSON string
    that holds U+2028."""
    rest = b""
    async for block in response.aiter_bytes():
        *lines, rest = (rest + block).split(b"\n")
        for line in lines:
            if (body := line.strip()).startswith(b"data:") and (body := body[5:].strip()) != b"[DONE]":
                yield json.loads(body)


async def chat(
    *,
    base: str,
    key: str,
    body: dict[str, Any],
    idle_s: float,
    on_text: Callable[[str], Awaitable[None]] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Reply:
    """One streamed chat completion. `idle_s`: the longest wait for the next bytes."""
    body = {**body, "messages": outgoing(body["messages"], GOOGLE_HOST in base)}
    reply, received = Reply(), False
    timeout = httpx.Timeout(CONNECT_TIMEOUT_S, read=idle_s)
    try:
        async with (
            httpx.AsyncClient(verify=tls_context(), timeout=timeout, transport=transport) as http,
            http.stream(
                "POST",
                f"{base.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json=body,
            ) as r,
        ):
            if r.status_code >= 400:
                raise error_from(r.status_code, (await r.aread()).decode(errors="replace"), r.headers)
            async for event in _events(r):
                received = True
                if event.get("error"):
                    code = event["error"].get("code") if isinstance(event["error"], dict) else None
                    raise error_from(code if isinstance(code, int) else 502, json.dumps(event))
                if event.get("usage"):
                    reply.usage = event["usage"]
                for choice in event.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        reply.text += delta["content"]
                        if on_text is not None:
                            await on_text(delta["content"])
                    for c in delta.get("tool_calls") or []:
                        _add_call(reply.tool_calls, c)
                    reply.finish = choice.get("finish_reason") or reply.finish
    except httpx.TimeoutException as exc:
        if received:
            raise TimeoutError(f"the stream sent nothing for {idle_s:.0f} s") from exc
        raise NothingReceived(f"no response within {idle_s:.0f} s") from exc
    except httpx.TransportError as exc:
        raise ConnectionError(f"{type(exc).__name__}: {exc}") from exc
    if not reply.finish:
        raise DirectError(502, "the reply stopped in the middle")
    for call in reply.tool_calls:
        call.pop("index")
    if reply.tool_calls and reply.finish == "stop":
        reply.finish = "tool_calls"
    reply.usage = _usage(reply.usage)
    return reply
