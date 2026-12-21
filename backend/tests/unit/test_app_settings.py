"""Settings page API parts (ADR 0044) that need no database."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from app.api.app_settings import SessionDefaults, SessionDefaultsIn, load_session_defaults


class _Result:
    def __init__(self, row: Any) -> None:
        self.row = row

    def scalar_one_or_none(self) -> Any:
        return self.row


class _Row:
    def __init__(self, value: Any) -> None:
        self.value = value


class _Db:
    def __init__(self, row: Any) -> None:
        self.row = row

    async def execute(self, _stmt: Any) -> _Result:
        return _Result(self.row)


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (None, False),  # never saved: off, as before ADR 0044
        (_Row({"auto_approve_plans": True}), True),
        (_Row({"auto_approve_plans": False}), False),
        (_Row({"auto_approve_plans": "sometimes"}), False),  # a value that no longer fits
        (_Row(["not", "a", "dict"]), False),
    ],
)
async def test_load_session_defaults(row: Any, expected: bool) -> None:
    assert (await load_session_defaults(_Db(row))).auto_approve_plans is expected  # type: ignore[arg-type]


def test_session_defaults_input_is_strict() -> None:
    assert SessionDefaultsIn(auto_approve_plans=True).auto_approve_plans is True
    with pytest.raises(ValidationError):
        SessionDefaultsIn.model_validate({})
    with pytest.raises(ValidationError):
        SessionDefaultsIn.model_validate({"auto_approve_plans": True, "mode": "build"})
    assert SessionDefaults().auto_approve_plans is False


def test_routes_are_registered() -> None:
    from app.main import create_app

    paths = set(create_app().openapi()["paths"])
    assert {
        "/api/v1/settings",
        "/api/v1/settings/session-defaults",
        "/api/v1/settings/provider-keys",
    } <= paths
