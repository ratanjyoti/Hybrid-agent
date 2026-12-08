"""Model registry schema (plan section 5.2 and Appendix C.1), validated with Pydantic.

The JSON Schema files in backend/config/schemas/ are generated from these models (`python -m app.registry.schema`)
and a unit test checks that they are current.
"""

from __future__ import annotations

import json
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

Tier = Literal["frontier", "open", "small"]
Role = Literal[
    "intake",
    "planner",
    "reviewer",
    "frontier_executor",
    "devops_executor",
    "open_executor",
    "small",
    "ask",
    "rescue",
]
ROLES: tuple[str, ...] = Role.__args__  # type: ignore[attr-defined]
FRONTIER_ROLES = {"planner", "reviewer", "frontier_executor", "devops_executor", "rescue"}
PROFILES = ("hybrid", "frontier_only", "open_only")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Price(_Strict):
    """USD per 1M tokens."""

    input: Decimal = Field(ge=0)
    cache_read: Decimal = Field(default=Decimal(0), ge=0)
    cache_write: Decimal = Field(default=Decimal(0), ge=0)
    output: Decimal = Field(ge=0)


class LongContextPrice(Price):
    above_tokens: int = Field(gt=0)


class Endpoint(_Strict):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9.\-]*$")
    litellm_model: str = Field(min_length=3)
    key_env: str = ""  # empty = no key needed (fake)
    api_base: str | None = None
    price: Price
    long_context_price: LongContextPrice | None = None
    reference_price: Price | None = None  # list price for honest cost display on free trial endpoints
    rpm: int = Field(default=60, gt=0)
    terms: Literal["commercial", "trial"] = "commercial"
    data_training: bool | Literal["unknown"] = "unknown"
    prompt_includes_cache: bool = True
    extra_body: dict[str, Any] | None = None
    params: dict[str, Any] | None = None  # extra LiteLLM kwargs, e.g. {"reasoning_effort": "high"}

    @property
    def provider(self) -> str:
        return self.litellm_model.split("/", 1)[0]

    @property
    def is_fake(self) -> bool:
        return self.provider == "fake"

    @property
    def list_price(self) -> Price:
        return self.reference_price or self.price


class Supports(_Strict):
    tools: bool = True
    parallel_tools: bool = True
    vision: bool = False
    prompt_cache: Literal["explicit", "auto", "none"] = "auto"


class Quirks(_Strict):
    no_sampling_params: bool = False
    no_forced_tool_choice: bool = False
    keep_thinking_blocks: bool = False
    reasoning_field: str | None = None
    send_back_reasoning: bool = False


class ModelSpec(_Strict):
    display_name: str
    tier: Tier
    context: int = Field(gt=0)
    effective_context: int | None = Field(default=None, gt=0)
    max_output: int = Field(default=8000, gt=0)
    licence: str | None = None
    rescue_only: bool = False
    fake: bool = False
    supports: Supports = Supports()
    quirks: Quirks = Quirks()
    endpoints: list[Endpoint] = Field(min_length=1)

    @property
    def effective_window(self) -> int:
        """Plan 5.7: default 50 % of the advertised window, capped at 200k for open models."""
        if self.effective_context:
            return min(self.effective_context, self.context)
        half = self.context // 2
        return min(half, 200_000) if self.tier == "open" else half


class RegistryFile(_Strict):
    version: Literal[1]
    verified_at: str | None = None
    models: dict[str, ModelSpec]
    role_bindings: dict[str, dict[Role, list[str]]]

    @model_validator(mode="after")
    def _check(self) -> RegistryFile:
        ids: set[str] = set()
        for key, model in self.models.items():
            for ep in model.endpoints:
                if ep.id in ids:
                    raise ValueError(f"duplicate endpoint id {ep.id!r}")
                ids.add(ep.id)
            if model.fake != all(ep.is_fake for ep in model.endpoints):
                raise ValueError(f"model {key!r}: fake models must use fake/ endpoints only")
        if "hybrid" not in self.role_bindings:
            raise ValueError("role_bindings.hybrid is required")
        missing_roles = [r for r in ROLES if r not in self.role_bindings["hybrid"]]
        if missing_roles:
            raise ValueError(f"role_bindings.hybrid is missing roles: {missing_roles}")
        for profile, roles in self.role_bindings.items():
            for role, models in roles.items():
                if not models:
                    raise ValueError(f"role_bindings.{profile}.{role} is empty")
                for m in models:
                    if m not in self.models:
                        raise ValueError(f"role_bindings.{profile}.{role} names unknown model {m!r}")
                    if profile != "fake" and self.models[m].fake:
                        raise ValueError(
                            f"role_bindings.{profile}.{role}: fake model {m!r} outside the fake profile"
                        )
        return self


# ---------------------------------------------------------------- routing.yaml


class Budget(_Strict):
    max_steps: int = Field(gt=0)
    max_attempts: int = Field(gt=0)
    max_usd: Decimal = Field(gt=0)


class When(_Strict):
    type_in: list[str] | None = None
    needs_plan: bool | None = None
    stage: Literal["plan", "execute", "review"] | None = None
    risk_any: list[str] | None = None
    hard: bool | None = None
    est_files_gt: int | None = None
    cross_module: bool | None = None
    mode: Literal["ask", "plan", "build"] | None = None
    policy: Literal["auto", "frontier_only", "open_only"] | None = None
    context_tokens_gt: int | None = None
    attempts_gte: int | None = None
    any: list[When] | None = None


class Then(_Strict):
    role: Role
    review: Literal["required", "sampled", "none"] | None = None
    budget: Budget | None = None


class Rule(_Strict):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_\-]*$")
    when: When
    then: Then


class ToolParseWindow(_Strict):
    errors: int = Field(gt=0)
    steps: int = Field(gt=0)


class RoutingDefaults(_Strict):
    open_budget: Budget
    frontier_budget: Budget
    small_budget: Budget
    review_sample_rate: float = Field(ge=0, le=1)
    review_diff_lines_over: int = Field(gt=0)
    compaction_at: float = Field(gt=0, lt=1)
    escalate_context_at: float = Field(gt=0, lt=1)
    loop_repeat_threshold: int = Field(gt=1)
    no_progress_steps: int = Field(gt=0)
    tool_parse_errors_window: ToolParseWindow


class RoutingFile(_Strict):
    version: Literal[1]
    rules: list[Rule] = Field(min_length=1)
    defaults: RoutingDefaults

    @model_validator(mode="after")
    def _check(self) -> RoutingFile:
        ids = [r.id for r in self.rules]
        if len(ids) != len(set(ids)):
            raise ValueError("rule ids must be unique")
        if self.rules[-1].when != When():
            raise ValueError("the last rule must be a catch-all (`when: {}`)")
        return self


# ---------------------------------------------------------------- loading


def _read_yaml(path: Path) -> Any:
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def load_registry_file(path: Path) -> RegistryFile:
    return RegistryFile.model_validate(_read_yaml(path))


def load_routing_file(path: Path) -> RoutingFile:
    return RoutingFile.model_validate(_read_yaml(path))


@lru_cache(maxsize=4)
def cached_registry_file(path: str, mtime: float) -> RegistryFile:
    del mtime  # part of the cache key: edits to the file are picked up
    return load_registry_file(Path(path))


@lru_cache(maxsize=4)
def cached_routing_file(path: str, mtime: float) -> RoutingFile:
    del mtime
    return load_routing_file(Path(path))


SCHEMA_DIR = Path(__file__).resolve().parents[2] / "config" / "schemas"


def json_schemas() -> dict[str, dict[str, Any]]:
    return {
        "models.schema.json": RegistryFile.model_json_schema(),
        "routing.schema.json": RoutingFile.model_json_schema(),
    }


def write_json_schemas(directory: Path = SCHEMA_DIR) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name, schema in json_schemas().items():
        (directory / name).write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    write_json_schemas()
    print(f"wrote JSON schemas to {SCHEMA_DIR}")
