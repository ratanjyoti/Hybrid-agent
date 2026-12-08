"""Keyset pagination with opaque cursors: `?limit=50&cursor=...` returns {items, next_cursor}."""

from __future__ import annotations

import base64
import json
from datetime import datetime
from typing import Any

from fastapi import Query

from app.core.errors import bad_request

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


def encode_cursor(values: list[Any]) -> str:
    raw = json.dumps([v.isoformat() if isinstance(v, datetime) else v for v in values], separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> list[Any]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        values = json.loads(base64.urlsafe_b64decode(padded.encode()))
        if not isinstance(values, list):
            raise ValueError("cursor must be a list")
        return values
    except (ValueError, json.JSONDecodeError) as exc:
        raise bad_request("bad_cursor", "The cursor is not valid") from exc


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
