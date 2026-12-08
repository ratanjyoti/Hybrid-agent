"""Endpoint health (table `model_health`) and discovery via GET /v1/models (plan section 5.2).

Discovery never sends a chat request: it only lists the provider's models and marks configured IDs that do not
exist as `missing`. Only the manual "Test connection" calls a model, after showing the cost.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.db.models import ModelHealth
from app.registry.registry import HealthState, Registry

log = get_logger(__name__)

UNHEALTHY_MINUTES = 5

# OpenAI-compatible model lists, by LiteLLM provider prefix.
DISCOVERY_URLS = {
    "nvidia_nim": "https://integrate.api.nvidia.com/v1/models",
    "deepinfra": "https://api.deepinfra.com/v1/openai/models",
    "openrouter": "https://openrouter.ai/api/v1/models",
}


async def load_health(db: AsyncSession) -> dict[str, HealthState]:
    rows = (await db.execute(select(ModelHealth))).scalars().all()
    return {r.endpoint_id: HealthState(status=r.status, unhealthy_until=r.unhealthy_until) for r in rows}


async def _upsert(db: AsyncSession, endpoint_id: str, **values: object) -> None:
    stmt = insert(ModelHealth).values(endpoint_id=endpoint_id, **values)
    stmt = stmt.on_conflict_do_update(index_elements=[ModelHealth.endpoint_id], set_=values)
    await db.execute(stmt)


async def mark_unhealthy(
    db: AsyncSession,
    endpoint_id: str,
    error: str,
    minutes: int = UNHEALTHY_MINUTES,
    now: datetime | None = None,
) -> None:
    t = now or datetime.now(UTC)
    await _upsert(
        db,
        endpoint_id,
        status="unhealthy",
        last_error=error[:500],
        unhealthy_until=t + timedelta(minutes=minutes),
    )
    await db.commit()


async def mark_ok(db: AsyncSession, endpoint_id: str, latency_ms: int | None = None) -> None:
    values: dict[str, object] = {"status": "ok", "last_ok_at": datetime.now(UTC), "unhealthy_until": None}
    if latency_ms is not None:
        values["p50_latency_ms"] = latency_ms
    await _upsert(db, endpoint_id, **values)
    await db.commit()


@dataclass
class DiscoveryResult:
    checked: dict[str, str]  # endpoint id -> ok | missing
    errors: dict[str, str]  # provider -> error


def provider_model_id(litellm_model: str) -> str:
    return litellm_model.split("/", 1)[1]


async def discover(
    db: AsyncSession, registry: Registry, client: httpx.AsyncClient | None = None
) -> DiscoveryResult:
    """List models of each OpenAI-compatible provider that has a key, and mark missing configured IDs."""
    by_provider: dict[str, list[str]] = defaultdict(list)
    keys: dict[str, str | None] = {}
    for _key, _model, ep in registry.all_endpoints():
        if ep.provider in DISCOVERY_URLS and registry.has_key(ep):
            by_provider[ep.provider].append(ep.id)
            keys[ep.provider] = registry.key_for(ep)
    result = DiscoveryResult(checked={}, errors={})
    if not by_provider:
        return result
    own = client is None
    http = client or httpx.AsyncClient(timeout=20)
    try:
        for provider, endpoint_ids in by_provider.items():
            headers = {"Authorization": f"Bearer {keys[provider]}"} if keys.get(provider) else {}
            try:
                resp = await http.get(DISCOVERY_URLS[provider], headers=headers)
                resp.raise_for_status()
                listed = {str(m.get("id", "")).lower() for m in resp.json().get("data", [])}
            except (httpx.HTTPError, ValueError) as exc:
                result.errors[provider] = type(exc).__name__
                log.warning("discovery.failed", provider=provider, error_type=type(exc).__name__)
                continue
            for eid in endpoint_ids:
                _k, _m, ep = registry.endpoint(eid)
                present = provider_model_id(ep.litellm_model).lower() in listed
                status = "ok" if present else "missing"
                result.checked[eid] = status
                if present:
                    await _upsert(db, eid, status="ok", last_error=None)
                else:
                    await _upsert(db, eid, status="missing", last_error="not in the provider's model list")
        await db.commit()
    finally:
        if own:
            await http.aclose()
    log.info(
        "discovery.done",
        checked=len(result.checked),
        missing=sum(v == "missing" for v in result.checked.values()),
    )
    return result
