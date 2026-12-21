"""Models page API (plan 4.5, 7.4 "Models", M8): registry with status, connection test, discovery, routing settings."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, ValidationError
from sqlalchemy import Float, case, cast, func, select

from app.api.deps import DB, AdminUser, CurrentUser
from app.core import keystore
from app.core.errors import bad_request, not_found
from app.core.settings import get_settings
from app.db.models import LlmCall, ModelHealth
from app.llm.client import TEST_INPUT_TOKENS, TEST_MAX_TOKENS, LlmError, ModelClient
from app.llm.pricing import cost_usd
from app.llm.usage import TokenUsage
from app.registry.health import discover
from app.registry.overrides import (
    RoutingOverrides,
    effective_bindings,
    load_overrides,
    reset_overrides,
    save_overrides,
)
from app.registry.registry import Registry, get_registry
from app.registry.schema import PROFILES, ROLES, Endpoint, Price, RoutingDefaults
from app.router.engine import get_router

router = APIRouter(tags=["models"])

Status = Literal["available", "no_key", "unhealthy", "missing", "trial_only", "disabled"]


class PriceOut(BaseModel):
    input: Decimal
    cache_read: Decimal
    cache_write: Decimal
    output: Decimal


class EndpointOut(BaseModel):
    id: str
    provider: str
    key_env: str
    terms: str
    data_training: bool | str
    price: PriceOut
    list_price: PriceOut | None
    status: Status
    status_reason: str | None
    enabled: bool
    in_use: bool
    p50_latency_ms: int | None
    error_rate_5m: float | None
    calls_5m: int
    last_error: str | None
    test_cost_usd: Decimal


class ModelOut(BaseModel):
    key: str
    display_name: str
    tier: str
    context: int
    max_output: int
    rescue_only: bool
    status: Status
    endpoint_in_use: str | None
    roles: list[str]
    endpoints: list[EndpointOut]


class ModelsOut(BaseModel):
    llm_mode: str
    profile: str
    confidential_mode: bool
    allow_trial_endpoints: bool
    verified_at: str | None
    models: list[ModelOut]


class TestOut(BaseModel):
    endpoint_id: str
    ok: bool
    latency_ms: int | None = None
    cost_usd: Decimal = Decimal(0)
    reply: str | None = None
    error: str | None = None


class EnabledIn(BaseModel):
    enabled: bool


class RefreshOut(BaseModel):
    checked: dict[str, str]
    errors: dict[str, str]


class ModelRef(BaseModel):
    key: str
    display_name: str
    tier: str


class RoutingOut(BaseModel):
    profile: str
    profiles: list[str]
    roles: list[str]
    bindings: dict[str, dict[str, list[str]]]
    defaults: RoutingDefaults
    confidential_mode: bool
    allow_trial_endpoints: bool
    disabled_endpoints: list[str]
    customised: bool
    models: list[ModelRef]


class RoutingIn(BaseModel):
    profile: Literal["hybrid", "frontier_only", "open_only"]
    bindings: dict[str, dict[str, list[str]]]
    defaults: RoutingDefaults
    confidential_mode: bool
    allow_trial_endpoints: bool
    disabled_endpoints: list[str] = []


def _price(p: Price) -> PriceOut:
    return PriceOut(input=p.input, cache_read=p.cache_read, cache_write=p.cache_write, output=p.output)


def test_cost(ep: Endpoint) -> Decimal:
    """What one connection test costs at list price (shown before running)."""
    usage = TokenUsage(input_uncached=TEST_INPUT_TOKENS, output=TEST_MAX_TOKENS)
    return cost_usd(usage, ep.reference_price or ep.price)


async def registry_for(db: DB) -> Registry:
    await keystore.refresh(db)  # keys saved on the Settings page (ADR 0021)
    return get_registry().with_overrides(await load_overrides(db))


def missing_key_reason(name: str | None) -> str:
    """Why an endpoint has no key, and where to add it.

    Provider keys can be saved on the Settings page (ADR 0021); local server URLs are set in .env only (ADR 0022).
    """
    if name in keystore.EDITABLE_KEYS:
        return f"{name} is not set: add it on the Settings page or in .env"
    what = name or "an API key"
    return f"{what[0].upper()}{what[1:]} is not set in .env"


def endpoint_status(
    reg: Registry, ep: Endpoint, health: ModelHealth | None, now: datetime
) -> tuple[Status, str | None]:
    """Status shown on the Models page. Independent of demo mode: it says what would happen with live models."""
    if reg.overrides and ep.id in reg.overrides.disabled_endpoints:
        return "disabled", "Disabled on this page"
    if not reg.has_key(ep):
        return "no_key", missing_key_reason(reg.missing_env(ep))
    if health is not None and health.status == "missing":
        return "missing", "Not in the provider's model list"
    if health is not None and health.unhealthy_until is not None and health.unhealthy_until > now:
        return "unhealthy", health.last_error or "Recent calls failed"
    if reg.confidential_mode and (ep.terms == "trial" or ep.data_training is not False):
        return "disabled", "Blocked by confidential mode"
    if ep.terms == "trial":
        if not reg.allow_trial_endpoints:
            return "disabled", "Trial endpoints are turned off"
        return "trial_only", "Free trial terms: for development, not production"
    return "available", None


@router.get("/models", response_model=ModelsOut)
async def list_models(db: DB, user: CurrentUser) -> ModelsOut:
    del user
    s = get_settings()
    reg = await registry_for(db)
    now = datetime.now(UTC)
    health = {h.endpoint_id: h for h in (await db.execute(select(ModelHealth))).scalars()}
    since = now - timedelta(minutes=5)
    stats = {
        row.endpoint_id: row
        for row in (
            await db.execute(
                select(
                    LlmCall.endpoint_id,
                    func.count().label("calls"),
                    func.sum(case((LlmCall.status != "ok", 1), else_=0)).label("errors"),
                    cast(func.percentile_cont(0.5).within_group(LlmCall.latency_ms), Float).label("p50"),
                )
                .where(LlmCall.created_at >= since)
                .group_by(LlmCall.endpoint_id)
            )
        ).all()
    }
    fake_mode = s.LLM_MODE == "fake"
    profile = reg.active_profile()
    bound: dict[str, list[str]] = {}
    for role in ROLES:
        for key in reg.bindings(role, profile if not fake_mode else None):
            bound.setdefault(key, []).append(role)
    models: list[ModelOut] = []
    for key, m in reg.models.items():
        if m.fake != fake_mode:
            continue  # demo models only in demo mode; live models are listed in both
        endpoints: list[EndpointOut] = []
        in_use: str | None = None
        for ep in m.endpoints:
            status, reason = endpoint_status(reg, ep, health.get(ep.id), now)
            usable = status in {"available", "trial_only"}
            if usable and in_use is None:
                in_use = ep.id
            st = stats.get(ep.id)
            h = health.get(ep.id)
            calls = int(st.calls) if st else 0
            endpoints.append(
                EndpointOut(
                    id=ep.id,
                    provider=ep.provider,
                    key_env=ep.key_env,
                    terms=ep.terms,
                    data_training=ep.data_training,
                    price=_price(ep.price),
                    list_price=_price(ep.reference_price) if ep.reference_price else None,
                    status=status,
                    status_reason=reason,
                    enabled=not (reg.overrides and ep.id in reg.overrides.disabled_endpoints),
                    in_use=False,
                    p50_latency_ms=int(st.p50)
                    if st and st.p50 is not None
                    else (h.p50_latency_ms if h else None),
                    error_rate_5m=(float(st.errors) / calls) if st and calls else None,
                    calls_5m=calls,
                    last_error=h.last_error if h else None,
                    test_cost_usd=test_cost(ep),
                )
            )
        for e in endpoints:
            e.in_use = e.id == in_use
        first = next((e for e in endpoints if e.id == in_use), endpoints[0])
        models.append(
            ModelOut(
                key=key,
                display_name=m.display_name,
                tier=m.tier,
                context=m.context,
                max_output=m.max_output,
                rescue_only=m.rescue_only,
                status=first.status,
                endpoint_in_use=in_use,
                roles=bound.get(key, []),
                endpoints=endpoints,
            )
        )
    return ModelsOut(
        llm_mode=s.LLM_MODE,
        profile=profile,
        confidential_mode=reg.confidential_mode,
        allow_trial_endpoints=reg.allow_trial_endpoints,
        verified_at=reg.file.verified_at,
        models=models,
    )


@router.post("/models/{endpoint_id}/test", response_model=TestOut)
async def test_connection(endpoint_id: str, db: DB, user: AdminUser) -> TestOut:
    """One tiny request (about 20 tokens in, 10 out). The UI shows the cost and asks before calling this."""
    del user
    reg = await registry_for(db)
    try:
        reg.endpoint(endpoint_id)
    except KeyError:
        raise not_found("Endpoint") from None
    from app.llm.client import DbHealthStore

    client = ModelClient(reg, health=DbHealthStore(), max_retries=0)
    try:
        res = await client.test_endpoint(endpoint_id)
    except LlmError as exc:
        return TestOut(endpoint_id=endpoint_id, ok=False, error=exc.message)
    return TestOut(
        endpoint_id=endpoint_id,
        ok=True,
        latency_ms=res.latency_ms,
        cost_usd=res.costs.cost_usd,
        reply=res.text[:200],
    )


@router.post("/models/refresh", response_model=RefreshOut)
async def refresh_models(db: DB, user: AdminUser) -> RefreshOut:
    """Discovery: list each OpenAI-compatible provider's models (no chat request, no cost)."""
    del user
    res = await discover(db, await registry_for(db))
    return RefreshOut(checked=res.checked, errors=res.errors)


@router.post("/models/{endpoint_id}/enabled", response_model=ModelsOut)
async def set_enabled(endpoint_id: str, body: EnabledIn, db: DB, user: AdminUser) -> ModelsOut:
    reg = get_registry()
    try:
        reg.endpoint(endpoint_id)
    except KeyError:
        raise not_found("Endpoint") from None
    o = await load_overrides(db) or RoutingOverrides()
    disabled = [e for e in o.disabled_endpoints if e != endpoint_id]
    if not body.enabled:
        disabled.append(endpoint_id)
    await save_overrides(db, o.model_copy(update={"disabled_endpoints": disabled}))
    await db.commit()
    return await list_models(db, user)


# ---------------------------------------------------------------- routing settings
async def routing_out(db: DB) -> RoutingOut:
    reg = await registry_for(db)
    o = reg.overrides
    live = {k: m for k, m in reg.models.items() if not m.fake}
    return RoutingOut(
        profile=reg.default_profile,
        profiles=list(PROFILES),
        roles=list(ROLES),
        bindings={p: effective_bindings(reg.file, o, p) for p in PROFILES},
        defaults=get_router().with_overrides(o).defaults,
        confidential_mode=reg.confidential_mode,
        allow_trial_endpoints=reg.allow_trial_endpoints,
        disabled_endpoints=list(o.disabled_endpoints) if o else [],
        customised=o is not None and not o.empty,
        models=[ModelRef(key=k, display_name=m.display_name, tier=m.tier) for k, m in live.items()],
    )


@router.get("/routing", response_model=RoutingOut)
async def get_routing(db: DB, user: CurrentUser) -> RoutingOut:
    del user
    return await routing_out(db)


@router.put("/routing", response_model=RoutingOut)
async def put_routing(body: RoutingIn, db: DB, user: AdminUser) -> RoutingOut:
    """Save the Routing card. Only differences from the files are stored, so file edits still apply elsewhere."""
    del user
    reg = get_registry()
    s = get_settings()
    file_defaults = get_router().defaults
    changed: dict[str, dict[str, list[str]]] = {}
    for profile, roles in body.bindings.items():
        if profile not in PROFILES:
            raise bad_request("invalid_routing", f"Unknown profile {profile!r}")
        base = effective_bindings(reg.file, None, profile)
        for role, models in roles.items():
            if role not in ROLES:
                raise bad_request("invalid_routing", f"Unknown role {role!r}")
            if models != base[role]:
                changed.setdefault(profile, {})[role] = models
    raw: dict[str, Any] = {
        "profile": body.profile if body.profile != s.DEFAULT_PROFILE else None,
        "bindings": changed,
        "defaults": body.defaults if body.defaults != file_defaults else None,
        "confidential_mode": body.confidential_mode
        if body.confidential_mode != s.CONFIDENTIAL_MODE
        else None,
        "allow_trial_endpoints": (
            body.allow_trial_endpoints if body.allow_trial_endpoints != s.ALLOW_TRIAL_ENDPOINTS else None
        ),
        "disabled_endpoints": sorted(set(body.disabled_endpoints)),
    }
    try:
        o = RoutingOverrides.model_validate(raw)
        o.check_against(reg.file)
    except (ValidationError, ValueError) as exc:
        raise bad_request(
            "invalid_routing", str(exc).splitlines()[0] if str(exc) else "Invalid routing"
        ) from exc
    if o.empty:
        await reset_overrides(db)
    else:
        await save_overrides(db, o)
    await db.commit()
    return await routing_out(db)


@router.delete("/routing", response_model=RoutingOut)
async def reset_routing(db: DB, user: AdminUser) -> RoutingOut:
    """Reset to file defaults (models.yaml, routing.yaml and .env)."""
    del user
    await reset_overrides(db)
    await db.commit()
    return await routing_out(db)
