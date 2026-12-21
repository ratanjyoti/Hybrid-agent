"""Keyset pagination with opaque cursors: `?limit=50&cursor=...` returns {items, next_cursor}."""

# Divides large amounts of data
from __future__ import annotations

import base64
import json
import re
from datetime import datetime
from typing import Any

from fastapi import Query

from app.core.errors import bad_request

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
# A row id: a ULID, 26 characters of Crockford base32 (app.core.ids).
_ULID = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")


def encode_cursor(values: list[Any]) -> str:
    raw = json.dumps([v.isoformat() if isinstance(v, datetime) else v for v in values], separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str, size: int | None = None) -> list[Any]:
    """The values of a cursor; `size`: how many it must hold (a wrong count was a 500 when the caller unpacked it).
    Every value is a string PostgreSQL accepts: a NUL byte was a 500 (QA AUTH-SECURITY-03), and so would be a lone
    surrogate from a JSON `\\ud800` escape, which has no UTF-8 form."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        values = json.loads(base64.urlsafe_b64decode(padded.encode()))
        if not isinstance(values, list) or (size is not None and len(values) != size):
            raise ValueError("cursor must be a list of the right length")
        for v in values:
            if not isinstance(v, str) or "\x00" in v:
                raise ValueError("cursor values must be strings without NUL")
            v.encode()  # UnicodeEncodeError is a ValueError
        return values
    except (ValueError, json.JSONDecodeError) as exc:
        raise bad_request("bad_cursor", "The cursor is not valid") from exc


def parse_id(value: Any) -> str:
    """The row id part of a cursor. Ids are ULIDs, so anything else is a made-up cursor."""
    if isinstance(value, str) and _ULID.fullmatch(value):
        return value
    raise bad_request("bad_cursor", "The cursor is not valid")


def parse_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise bad_request("bad_cursor", "The cursor is not valid") from exc


class PageParams:
    def __init__(
        self,
        limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
        cursor: str | None = Query(None, max_length=500),
    ) -> None:
        self.limit = limit
        self.cursor = cursor
