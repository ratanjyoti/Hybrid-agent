"""Sortable IDs (ULID)."""

from __future__ import annotations

from ulid import ULID


def new_id() -> str:
    return str(ULID())


def short_id(ulid: str) -> str:
    """Short, human-friendly suffix used for branch and container names (random part of the ULID)."""
    return ulid[-6:].lower()
