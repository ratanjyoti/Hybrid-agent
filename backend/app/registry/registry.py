"""Registry service: model lookup and endpoint selection (plan section 5.2)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from app.core.keystore import stored_env
from app.core.settings import Settings, env_value, get_settings
from app.registry.overrides import RoutingOverrides, effective_bindings
from app.registry.schema import (
    FRONTIER_ROLES,
    Endpoint,
    ModelSpec,
    Price,
    RegistryFile,
    RoleLimit,
    cached_registry_file,
)


@dataclass(frozen=True)
class HealthState:
    status: str = "unknown"  # unknown | ok | unhealthy | missing
    unhealthy_until: datetime | None = None

    def blocks(self, now: datetime) -> str | None:
        if self.status == "missing":
            return "not offered by the provider (discovery)"
        if self.unhealthy_until is not None and self.unhealthy_until > now:
            return "marked unhealthy"
        return None


@dataclass(frozen=True)
class Selection:
    role: str
    profile: str
    model_key: str
    model: ModelSpec
    endpoint: Endpoint
    warning: str | None = None
    skipped: tuple[tuple[str, str], ...] = ()  # (endpoint id, reason) passed over on the way


@dataclass
class Candidate:
    model_key: str
    endpoint: Endpoint
    usable: bool
    reason: str | None = None


class NoModelAvailable(Exception):
    def __init__(self, role: str, skipped: list[tuple[str, str]]) -> None:
        self.role = role
        self.skipped = skipped
        detail = "; ".join(f"{eid}: {why}" for eid, why in skipped) or "no models bound"
        super().__init__(f"No model available for role {role!r} ({detail})")


FAKE_FRONTIER_ONLY_ROLES = {"open_executor", "ask"}  # the roles frontier_only moves to frontier models


@dataclass
class Registry:
    file: RegistryFile
    settings: Settings
    env: Mapping[str, str] = field(
        default_factory=lambda: stored_env
    )  # .env plus keys saved in the app (ADR 0021)
    overrides: RoutingOverrides | None = None  # saved on the Models page (settings table)

    def with_overrides(self, overrides: RoutingOverrides | None) -> Registry:
        return Registry(file=self.file, settings=self.settings, env=self.env, overrides=overrides)

    def with_profile(self, profile: str) -> Registry:
        """The same registry with another active profile (evaluation runs compare profiles side by side)."""
        base = self.overrides or RoutingOverrides()
        return self.with_overrides(base.model_copy(update={"profile": profile}))

    @property
    def confidential_mode(self) -> bool:
        o = self.overrides
        return (
            o.confidential_mode if o and o.confidential_mode is not None else self.settings.CONFIDENTIAL_MODE
        )

    @property
    def allow_trial_endpoints(self) -> bool:
        o = self.overrides
        if o and o.allow_trial_endpoints is not None:
            return o.allow_trial_endpoints
        return self.settings.ALLOW_TRIAL_ENDPOINTS

    @property
    def default_profile(self) -> str:
        o = self.overrides
        return o.profile if o and o.profile else self.settings.DEFAULT_PROFILE

    # ------------------------------------------------------------ lookup
    @property
    def models(self) -> dict[str, ModelSpec]:
        return self.file.models

    def model(self, key: str) -> ModelSpec:
        return self.file.models[key]

    def role_limit(self, role: str) -> RoleLimit | None:
        for name, limit in self.file.role_limits.items():
            if name == role:
                return limit
        return None

    def endpoint(self, endpoint_id: str) -> tuple[str, ModelSpec, Endpoint]:
        for key, model in self.file.models.items():
            for ep in model.endpoints:
                if ep.id == endpoint_id:
                    return key, model, ep
        raise KeyError(endpoint_id)

    def all_endpoints(self) -> Iterable[tuple[str, ModelSpec, Endpoint]]:
        for key, model in self.file.models.items():
            for ep in model.endpoints:
                yield key, model, ep

    def active_profile(self, profile: str | None = None) -> str:
        if self.settings.LLM_MODE == "fake":
            return "fake"
        return profile or self.default_profile

    def bindings(self, role: str, profile: str | None = None) -> list[str]:
        prof = self.active_profile(profile)
        if prof == "fake":
            # Demo mode keeps the profiles apart: frontier_only runs the executors on the demo frontier model.
            if self.default_profile == "frontier_only" and role in FAKE_FRONTIER_ONLY_ROLES:
                return ["fake-frontier"]
            own = self.file.role_bindings.get(prof, {})
            if role in own:
                return list(own[role])
            return list(self.file.role_bindings["hybrid"][role])  # type: ignore[index]
        return effective_bindings(self.file, self.overrides, prof)[role]

    def has_key(self, ep: Endpoint) -> bool:
        """Everything the endpoint needs from the environment is set (its key, and its base URL if it reads one)."""
        return self.missing_env(ep) is None

    def missing_env(self, ep: Endpoint) -> str | None:
        if ep.is_fake:
            return None
        if ep.api_base_env and not self.api_base_for(ep):
            return ep.api_base_env
        if ep.key_env:
            return None if self.key_envs(ep) else ep.key_env
        return None if ep.api_base_env else "an API key"

    def key_envs(self, ep: Endpoint) -> list[str]:
        """The names of the endpoint's keys that are set, main key first (spare keys: ADR 0017)."""
        if ep.is_fake:
            return []
        return [name for name in ep.key_envs if env_value(self.env.get(name)).strip()]

    def api_base_for(self, ep: Endpoint) -> str | None:
        if ep.api_base:
            return ep.api_base
        if ep.api_base_env:
            return env_value(self.env.get(ep.api_base_env)).strip() or None
        return None

    def key_for(self, ep: Endpoint, name: str | None = None) -> str | None:
        """The value of key `name` (one of the endpoint's own), or of its first key that is set."""
        names = self.key_envs(ep)
        if name is not None:
            names = [name] if name in names else []
        return env_value(self.env.get(names[0])).strip() if names else None

    def reference_price(self) -> Price | None:
        key = self.settings.REFERENCE_MODEL
        if key not in self.file.models:
            return None
        return self.file.models[key].endpoints[0].list_price

    # ------------------------------------------------------------ selection
    def skip_reason(
        self,
        ep: Endpoint,
        health: Mapping[str, HealthState] | None = None,
        now: datetime | None = None,
    ) -> str | None:
        if self.settings.LLM_MODE == "fake" and not ep.is_fake:
            return "demo mode uses the scripted models"
        missing = self.missing_env(ep)
        if missing:
            return f"{missing} is not set"
        if self.overrides and ep.id in self.overrides.disabled_endpoints:
            return "disabled on the Models page"
        if self.confidential_mode and (ep.terms == "trial" or ep.data_training is not False):
            return "blocked by confidential mode"
        if not self.allow_trial_endpoints and ep.terms == "trial":
            return "trial endpoints are disabled"
        state = (health or {}).get(ep.id)
        if state is not None:
            blocked = state.blocks(now or datetime.now(UTC))
            if blocked:
                return blocked
        return None

    def candidates(
        self, role: str, profile: str | None = None, health: Mapping[str, HealthState] | None = None
    ) -> list[Candidate]:
        out: list[Candidate] = []
        for key in self.bindings(role, profile):
            for ep in self.model(key).endpoints:
                reason = self.skip_reason(ep, health)
                out.append(Candidate(key, ep, reason is None, reason))
        return out

    def select(
        self,
        role: str,
        profile: str | None = None,
        *,
        health: Mapping[str, HealthState] | None = None,
        exclude: Iterable[str] = (),
        avoid: Iterable[str] = (),
        only_model: str | None = None,
        now: datetime | None = None,
    ) -> Selection:
        """Walk the role's models in order and each model's endpoints in order; the first usable one wins.
        `exclude`: endpoints never to use (they failed in this request). `avoid`: endpoints to leave out only while
        another one can serve. They still come before a frontier role's fall back to open models: the logic check
        avoids the executor's model family, and with one frontier family set up that family checks, not a cheap open
        model (ADR 0016)."""
        prof = self.active_profile(profile)
        excluded = set(exclude)
        avoided = set(avoid) - excluded
        skipped: list[tuple[str, str]] = []
        models = [only_model] if only_model else self.bindings(role, prof)
        found = self._first_usable(models, health, excluded, skipped, now, avoided)
        if found is None and avoided:
            found = self._first_usable(models, health, excluded, [], now)
        if found is not None:
            key, ep = found
            return Selection(role, prof, key, self.model(key), ep, None, tuple(skipped))
        if role in FRONTIER_ROLES and only_model is None:
            # Plan 5.2: frontier roles fall back to the best open model and the UI shows a warning.
            fallback = self.bindings("open_executor", prof)
            found = self._first_usable(fallback, health, excluded, skipped, now, avoided)
            if found is None and avoided:
                found = self._first_usable(fallback, health, excluded, [], now)
            if found is not None:
                key, ep = found
                warning = (
                    f"No frontier model is available for {role}; using {self.model(key).display_name} instead. "
                    "Add a frontier API key in .env for better results."
                )
                return Selection(role, prof, key, self.model(key), ep, warning, tuple(skipped))
        raise NoModelAvailable(role, skipped)

    def _first_usable(
        self,
        models: list[str],
        health: Mapping[str, HealthState] | None,
        excluded: set[str],
        skipped: list[tuple[str, str]],
        now: datetime | None,
        avoided: set[str] | None = None,
    ) -> tuple[str, Endpoint] | None:
        for key in models:
            for ep in self.model(key).endpoints:
                if ep.id in excluded:
                    skipped.append((ep.id, "failed in this request"))
                    continue
                if avoided and ep.id in avoided:
                    skipped.append((ep.id, "avoided for this call"))
                    continue
                reason = self.skip_reason(ep, health, now)
                if reason is None:
                    return key, ep
                skipped.append((ep.id, reason))
        return None

    def profile_is_free(self, profile: str | None = None) -> bool:
        """No endpoint that this profile can use costs money, so its calls cannot use up a budget (ADR 0054). An
        endpoint counts while its key is set, even when it is resting."""
        roles = self.file.role_bindings.get("hybrid") or {}
        return not any(
            self.skip_reason(ep) is None and not ep.is_free
            for role in roles
            for key in self.bindings(role, profile)
            for ep in self.model(key).endpoints
        )

    def none_left(self, role: str, profile: str | None = None) -> tuple[str, str]:
        """The error code and message when select() found nothing: every model is resting (busy, or over its limit), or
        none is set up."""
        bound = [*self.bindings(role, profile), *self.bindings("open_executor", profile)]
        if any(self.skip_reason(ep) is None for key in bound for ep in self.model(key).endpoints):
            return (
                "models_busy",
                "Every model is busy or over its limit right now. Try again in a few minutes.",
            )
        return (
            "no_model_available",
            f"No model is available for the {role} role. Add an API key in .env (see the Models page).",
        )


def get_registry(settings: Settings | None = None) -> Registry:
    s = settings or get_settings()
    path = Path(s.MODELS_CONFIG)
    file = cached_registry_file(str(path), path.stat().st_mtime)
    return Registry(file=file, settings=s)
