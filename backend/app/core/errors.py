"""Error format: {"error": {"code", "message", "details"}} with a matching HTTP status (plan section 4.5)."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import get_logger

log = get_logger(__name__)


class AppError(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def not_found(what: str) -> AppError:
    return AppError(404, "not_found", f"{what} was not found")


def conflict(code: str, message: str, details: dict[str, Any] | None = None) -> AppError:
    return AppError(409, code, message, details)


def bad_request(code: str, message: str, details: dict[str, Any] | None = None) -> AppError:
    return AppError(400, code, message, details)


def error_body(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "details": details or {}}}


_LOC_ROOTS = {"body", "query", "path", "header", "cookie"}
_ACRONYMS = {"url": "URL", "id": "ID", "usd": "USD", "api": "API"}
_FIELD_LABELS = {"text": "Message"}  # a session message's body is the field `text`
_MSG_PREFIXES = ("Value error, ", "Assertion failed, ")


def validation_message(errors: list[dict[str, Any]]) -> str:
    """The first validation problem as one line that says what to fix, e.g.
    "Name: String should have at most 200 characters". The field is the last named part of its location."""
    if not errors:
        return "The request is not valid"
    first = errors[0]
    msg = str(first.get("msg") or "").strip() or "Not valid"
    for prefix in _MSG_PREFIXES:
        msg = msg.removeprefix(prefix)
    msg = msg[:1].upper() + msg[1:]
    loc = list(first.get("loc") or [])
    if loc and loc[0] in _LOC_ROOTS:
        loc = loc[1:]
    names = [p for p in loc if isinstance(p, str)]
    if not names:
        return msg
    field = names[-1]
    words = [_ACRONYMS.get(w.lower(), w.lower()) for w in field.replace("-", "_").split("_") if w]
    label = _FIELD_LABELS.get(field) or " ".join(words)
    return f"{label[:1].upper()}{label[1:]}: {msg}" if label else msg


_STATUS_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "too_large",
    429: "rate_limited",
}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(error_body(exc.code, exc.message, exc.details), status_code=exc.status)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _STATUS_CODES.get(exc.status_code, "error")
        return JSONResponse(
            error_body(code, str(exc.detail)), status_code=exc.status_code, headers=exc.headers
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {"loc": list(e.get("loc", [])), "msg": e.get("msg", ""), "type": e.get("type", "")}
            for e in exc.errors()
        ]
        return JSONResponse(
            error_body("validation_error", validation_message(errors), {"errors": errors}),
            status_code=422,
        )

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        log.exception("api.unhandled_error", error_type=type(exc).__name__)
        return JSONResponse(
            error_body("internal_error", "Something went wrong on the server"), status_code=500
        )
