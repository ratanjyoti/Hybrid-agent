"""Request IDs (logged with every line) and the CSRF origin check, as pure ASGI middleware (SSE-safe)."""

# Security guard for incoming requests
# every request a unique ID
from __future__ import annotations

import json
import re

import structlog
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import error_body
from app.core.ids import new_id
from app.core.security import origin_allowed
from app.core.settings import get_settings

# A client may name its request (the id shows in our logs and is echoed back) only with a short, plain value; anything
# else gets an id of ours, so a client cannot write long or odd text into every log line (QA AUTH-SECURITY-08).
_CLIENT_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")


def request_id_from(value: str | None) -> str:
    return value if value and _CLIENT_REQUEST_ID.fullmatch(value) else new_id()


def with_no_store(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    """API answers are per user: without a header of ours Vercel sent `Cache-Control: public`, which lets a shared
    cache keep them (QA AUTH-SECURITY-04). A route that sets its own (the event stream) keeps it."""
    if any(k.lower() == b"cache-control" for k, _ in headers):
        return headers
    return [*headers, (b"cache-control", b"no-store")]


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # ASGI header bytes are latin-1, as Starlette reads them; strict UTF-8 made a header with byte 0xe9 a 500.
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        request_id = request_id_from(headers.get("x-request-id"))
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)

        method = scope.get("method", "GET")
        path: str = scope.get("path", "")
        api = path.startswith("/api/")
        if api and not origin_allowed(get_settings(), method, headers.get("origin"), headers.get("referer")):
            body = json.dumps(
                error_body("csrf_origin", "This request must come from the app's own origin")
            ).encode()
            await send(
                {
                    "type": "http.response.start",
                    "status": 403,
                    "headers": with_no_store(
                        [(b"content-type", b"application/json"), (b"x-request-id", request_id.encode())]
                    ),
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                out = [*message.get("headers", []), (b"x-request-id", request_id.encode())]
                message["headers"] = with_no_store(out) if api else out
            await send(message)

        await self.app(scope, receive, send_with_id)
