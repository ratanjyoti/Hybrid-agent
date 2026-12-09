"""Routing settings saved from the Models page (plan 7.4 "Routing card", M8).

They live in the `settings` table under the key `routing` and are layered over the files: the registry
(`models.yaml`) and the routing policy (`routing.yaml`) stay the defaults, and "Reset to file defaults" deletes the row.
Validated against the same pydantic models as the files, so a saved value can never break routing.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, model_validator
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Setting
from app.registry.schema import ROLES, RegistryFile, Role, RoutingDefaults, RoutingFile, _Strict

SETTING_KEY = "routing"
Profile = Literal["hybrid", "frontier_only", "open_only"]


class RoutingOverrides(_Strict):
    profile: Profile | None = None
    # profile -> role -> ordered model keys; only the roles the owner changed
    bindings: dict[Profile, dict[Role, list[str]]] = Field(default_factory=dict)
    defaults: RoutingDefaults | None = None
    confidential_mode: bool | None = None
    allow_trial_endpoints: bool | None = None
    disabled_endpoints: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> RoutingOverrides:
        for profile, roles in self.bindings.items():
            for role, models in roles.items():
                if not models:
                    raise ValueError(f"bindings.{profile}.{role} is empty")
                if len(set(models)) != len(models):
                    raise ValueError(f"bindings.{profile}.{role} lists a model twice")
        return self

    def check_against(self, registry: RegistryFile) -> None:
        """Model keys and endpoint ids must exist; fake models stay in the fake profile."""
        endpoints = {ep.id for m in registry.models.values() for ep in m.endpoints}
        for profile, roles in self.bindings.items():
            for role, models in roles.items():
                for key in models:
                    model = registry.models.get(key)
                    if model is None:
                        raise ValueError(f"bindings.{profile}.{role}: unknown model {key!r}")
                    if model.fake:
                        raise ValueError(f"bindings.{profile}.{role}: fake model {key!r} outside demo mode")
        unknown = [e for e in self.disabled_endpoints if e not in endpoints]
        if unknown:
            raise ValueError(f"disabled_endpoints: unknown endpoint ids {unknown}")

    @property
    def empty(self) -> bool:
        return self == RoutingOverrides()


def apply_to_routing(file: RoutingFile, o: RoutingOverrides | None) -> RoutingFile:
    if o is None or o.defaults is None:
        return file
    return file.model_copy(update={"defaults": o.defaults})


def effective_bindings(file: RegistryFile, o: RoutingOverrides | None, profile: str) -> dict[str, list[str]]:
    """Role -> model keys for a profile: overrides, then the profile's own bindings, then hybrid."""
    own: dict[str, list[str]] = {str(r): m for r, m in file.role_bindings.get(profile, {}).items()}
    hybrid: dict[str, list[str]] = {str(r): m for r, m in file.role_bindings["hybrid"].items()}
    changed: dict[str, list[str]] = {}
    if o is not None:
        for p, roles in o.bindings.items():
            if p == profile:
                changed = {str(r): m for r, m in roles.items()}
    return {r: list(changed.get(r) or own.get(r) or hybrid[r]) for r in ROLES}


async def load_overrides(db: AsyncSession) -> RoutingOverrides | None:
    row = (await db.execute(select(Setting).where(Setting.key == SETTING_KEY))).scalar_one_or_none()
    if row is None:
        return None
    try:
        return RoutingOverrides.model_validate(row.value)
    except ValueError:
        return None  # a stale value (e.g. a model removed from the file) falls back to the files


async def save_overrides(db: AsyncSession, o: RoutingOverrides) -> None:
    value: dict[str, Any] = o.model_dump(mode="json", exclude_none=True)
    stmt = insert(Setting).values(key=SETTING_KEY, value=value)
    await db.execute(stmt.on_conflict_do_update(index_elements=[Setting.key], set_={"value": value}))


async def reset_overrides(db: AsyncSession) -> None:
    await db.execute(delete(Setting).where(Setting.key == SETTING_KEY))
