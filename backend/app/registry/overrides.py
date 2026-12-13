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

from app.core.logging import get_logger
from app.db.models import Setting
from app.registry.schema import ROLES, RegistryFile, Role, RoutingDefaults, RoutingFile, _Strict

log = get_logger(__name__)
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

    def known_to(self, registry: RegistryFile) -> tuple[RoutingOverrides, list[str]]:
        """A copy without the model keys and endpoint ids `registry` no longer has (and fake models), and what was
        left out. A role whose list ends up empty uses the file's binding again."""
        endpoints = {ep.id for m in registry.models.values() for ep in m.endpoints}
        dropped: list[str] = []
        bindings: dict[Profile, dict[Role, list[str]]] = {}
        for profile, roles in self.bindings.items():
            for role, models in roles.items():
                keep = [k for k in models if k in registry.models and not registry.models[k].fake]
                dropped += [f"bindings.{profile}.{role}: {k}" for k in models if k not in keep]
                if keep:
                    bindings.setdefault(profile, {})[role] = keep
        dropped += [f"disabled_endpoints: {e}" for e in self.disabled_endpoints if e not in endpoints]
        if not dropped:
            return self, []
        disabled = [e for e in self.disabled_endpoints if e in endpoints]
        return self.model_copy(update={"bindings": bindings, "disabled_endpoints": disabled}), dropped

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
            if p == profile:  # a model no longer in the file is left out (load_overrides also drops it)
                changed = {str(r): [k for k in m if k in file.models] for r, m in roles.items()}
    return {r: list(changed.get(r) or own.get(r) or hybrid[r]) for r in ROLES}


async def load_overrides(db: AsyncSession, registry: RegistryFile | None = None) -> RoutingOverrides | None:
    row = (await db.execute(select(Setting).where(Setting.key == SETTING_KEY))).scalar_one_or_none()
    if row is None:
        return None
    try:
        o = RoutingOverrides.model_validate(row.value)
    except ValueError:
        return None  # a value that no longer fits the schema falls back to the files
    if registry is None:
        from app.registry.registry import get_registry  # that module imports this one

        registry = get_registry().file
    # A model removed or renamed in models.yaml since the row was saved must not break every selection (KeyError):
    # leave it out, keep the rest of the owner's settings.
    o, dropped = o.known_to(registry)
    if dropped:
        log.warning("routing.overrides_stale", dropped=dropped)
    return o


async def save_overrides(db: AsyncSession, o: RoutingOverrides) -> None:
    value: dict[str, Any] = o.model_dump(mode="json", exclude_none=True)
    stmt = insert(Setting).values(key=SETTING_KEY, value=value)
    await db.execute(stmt.on_conflict_do_update(index_elements=[Setting.key], set_={"value": value}))


async def reset_overrides(db: AsyncSession) -> None:
    await db.execute(delete(Setting).where(Setting.key == SETTING_KEY))
