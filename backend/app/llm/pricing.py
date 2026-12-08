"""Cost from normalised usage and registry prices (plan section 5.11).

cost = input_uncached*p_in + cache_read*p_cache_read + cache_write*p_cache_write + (output+reasoning)*p_out, per 1M.
Registry prices are used, not LiteLLM's built-in table (it may lag); a >20 % difference is logged as a warning.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from app.core.logging import get_logger
from app.llm.usage import TokenUsage
from app.registry.registry import Registry
from app.registry.schema import Endpoint, LongContextPrice, Price

log = get_logger(__name__)

MILLION = Decimal(1_000_000)
QUANTUM = Decimal("0.000001")
DRIFT_LIMIT = Decimal("0.20")


def _effective(price: Price, long_price: LongContextPrice | None, usage: TokenUsage) -> Price:
    if long_price is not None and usage.prompt_total > long_price.above_tokens:
        return long_price
    return price


def cost_usd(usage: TokenUsage, price: Price, long_price: LongContextPrice | None = None) -> Decimal:
    p = _effective(price, long_price, usage)
    total = (
        Decimal(usage.input_uncached) * p.input
        + Decimal(usage.cache_read) * p.cache_read
        + Decimal(usage.cache_write) * p.cache_write
        + Decimal(usage.output_total) * p.output
    ) / MILLION
    return total.quantize(QUANTUM, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Costs:
    cost_usd: Decimal  # what was paid (0 on free trial endpoints)
    list_cost_usd: (
        Decimal  # at list price (reference_price on trial endpoints): "free trial (~ $x at list price)"
    )
    ref_cost_usd: Decimal  # at REFERENCE_MODEL prices: "estimated frontier-only cost"


def costs_for(usage: TokenUsage, endpoint: Endpoint, reference: Price | None) -> Costs:
    paid = cost_usd(usage, endpoint.price, endpoint.long_context_price)
    listed = paid if endpoint.reference_price is None else cost_usd(usage, endpoint.reference_price)
    ref = cost_usd(usage, reference) if reference is not None else Decimal(0)
    return Costs(paid, listed, ref)


def _rel_diff(a: Decimal, b: Decimal) -> Decimal:
    if a == b:
        return Decimal(0)
    base = max(abs(a), abs(b))
    return abs(a - b) / base if base else Decimal(0)


def price_drift(registry: Registry) -> list[dict[str, object]]:
    """Compare registry prices with LiteLLM's table; return the endpoints that differ by more than 20 %."""
    import litellm

    drifts: list[dict[str, object]] = []
    for _key, _model, ep in registry.all_endpoints():
        if ep.is_fake or ep.terms == "trial":
            continue
        try:
            info = litellm.get_model_info(ep.litellm_model)
        except Exception:  # noqa: S112 - LiteLLM has no entry for this model: nothing to compare
            continue
        theirs_in = Decimal(str(info.get("input_cost_per_token") or 0)) * MILLION
        theirs_out = Decimal(str(info.get("output_cost_per_token") or 0)) * MILLION
        if not theirs_in and not theirs_out:
            continue
        d_in = _rel_diff(ep.price.input, theirs_in)
        d_out = _rel_diff(ep.price.output, theirs_out)
        if d_in > DRIFT_LIMIT or d_out > DRIFT_LIMIT:
            drifts.append(
                {
                    "endpoint": ep.id,
                    "registry": [str(ep.price.input), str(ep.price.output)],
                    "litellm": [str(theirs_in.normalize()), str(theirs_out.normalize())],
                }
            )
    for d in drifts:
        log.warning("pricing.drift", **d)
    return drifts
