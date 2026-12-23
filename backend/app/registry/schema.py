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
    "judge",
    "planner_deep",  # ADR 0013: the top model for new projects and hard plans; `planner` takes the rest
    "reviewer_lite",  # ADR 0013: sampled and large-diff reviews (required and risky reviews stay on `reviewer`)
    "advisor",  # ADR 0013: one tool-free frontier call that writes a fix plan for the open executor
    "checker",  # ADR 0016: the logic check (contract, tests that try to break the change, second look)
    "checker_deep",  # ADR 0016: the logic check for risky tasks and required reviews
    "cheap_executor",  # ADR 0028: a cheap paid model for small tasks, between the open and frontier executors
    "intake_analyst",  # ADR 0029: reads the relevant code before the intake's answer is final
]
ROLES: tuple[str, ...] = Role.__args__  # type: ignore[attr-defined]
FRONTIER_ROLES = {
    "planner",
    "planner_deep",
    "reviewer",
    "frontier_executor",
    "devops_executor",
    "rescue",
    "advisor",
    "checker_deep",
}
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
    # direct: our own small client for hosts with an OpenAI-style API (app/llm/direct.py, ADR 0048). It needs api_base,
    # and the model's name is what follows the "/" in litellm_model. anthropic: Claude over Anthropic's own Messages API
    # with the official SDK (app/llm/claude.py, ADR 0054); api_base is optional there.
    client: Literal["litellm", "direct", "anthropic"] = "litellm"
    key_env: str = ""  # empty = no key needed (fake)
    # More keys for the same host (ADR 0017), such as a second free NVIDIA account. The client uses key_env first and
    # moves to a spare key when the current one is out of its rpm budget or is refused (429, 401/403, no credits).
    spare_key_envs: list[str] = Field(default_factory=list)
    api_base: str | None = None
    # The base URL comes from this env var (local servers such as Ollama, ADR 0010); the endpoint is skipped while
    # it is empty. Such an endpoint needs no key unless key_env is set too.
    api_base_env: str | None = None
    price: Price
    long_context_price: LongContextPrice | None = None
    reference_price: Price | None = None  # list price for honest cost display on free trial endpoints
    rpm: int = Field(default=60, gt=0)
    # Tries after the first on a busy host (5xx) before the next model takes the call. Empty: the client's usual 5.
    max_retries: int | None = Field(default=None, ge=0, le=10)
    rest_minutes: int = Field(
        default=5, ge=1, le=60
    )  # left out of routing this long after its last try failed
    terms: Literal["commercial", "trial"] = "commercial"
    data_training: bool | Literal["unknown"] = "unknown"
    prompt_includes_cache: bool = True
    extra_body: dict[str, Any] | None = None
    params: dict[str, Any] | None = None  # extra LiteLLM kwargs, e.g. {"reasoning_effort": "high"}
    # Caching as measured on this endpoint (ADR 0013); overrides the model's `supports.prompt_cache`. The same model
    # can cache on one provider and not on another (MiniMax on NIM: 0 cached tokens in 249k).
    prompt_cache: Literal["explicit", "auto", "none"] | None = None
    # Extra LiteLLM kwargs that switch the model's thinking off, sent only for roles whose limit says
    # `thinking: false` (ADR 0013). VERIFY per provider before setting it.
    no_thinking_params: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _direct_base(self) -> Endpoint:
        if self.client == "direct" and not self.api_base:
            raise ValueError(f"{self.id}: client: direct needs api_base")
        if self.client == "anthropic" and self.provider != "anthropic":
            raise ValueError(f"{self.id}: client: anthropic needs an anthropic/ model")
        return self

    @model_validator(mode="after")
    def _spare_keys(self) -> Endpoint:
        if not self.spare_key_envs:
            return self
        names = [self.key_env, *self.spare_key_envs]
        if not self.key_env:
            raise ValueError(f"{self.id}: spare_key_envs needs key_env")
        if len(set(names)) != len(names) or not all(names):
            raise ValueError(f"{self.id}: key env names must be distinct and not empty")
        return self

    @property
    def key_envs(self) -> list[str]:
        """Every key env var of the endpoint, main key first."""
        return [self.key_env, *self.spare_key_envs] if self.key_env else []

    @property
    def provider(self) -> str:
        return self.litellm_model.split("/", 1)[0]

    @property
    def is_fake(self) -> bool:
        return self.provider == "fake"

    @property
    def is_free(self) -> bool:
        """A call costs nothing, at any prompt length."""
        prices = [self.price, *([self.long_context_price] if self.long_context_price else [])]
        return all(not (p.input or p.cache_read or p.cache_write or p.output) for p in prices)

    @property
    def list_price(self) -> Price:
        return self.reference_price or self.price


class Supports(_Strict):
    tools: bool = True
    parallel_tools: bool = True
    vision: bool = False
    prompt_cache: Literal["explicit", "auto", "none"] = "auto"
    # The model reasons by default and accepts LiteLLM's `reasoning_effort` (ADR 0010). Leave false for models
    # where sending it would switch reasoning on (Claude): there, no reasoning is the cheaper default.
    reasoning_effort: bool = False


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


def cache_mode(model: ModelSpec, endpoint: Endpoint) -> str:
    """explicit, auto or none: the endpoint's measured value (ADR 0013), else the model's."""
    return endpoint.prompt_cache or model.supports.prompt_cache


class RoleLimit(_Strict):
    """Output limits per role (ADR 0010): fewer output and reasoning tokens where a role does not need them."""

    max_output_tokens: int | None = Field(default=None, gt=0)  # used when the call sets no max_tokens itself
    reasoning_effort: Literal["minimal", "low", "medium", "high"] | None = None
    # false: send the endpoint's `no_thinking_params` (ADR 0013); tiny jobs do not need hidden reasoning.
    thinking: bool = True


class RegistryFile(_Strict):
    version: Literal[1]
    verified_at: str | None = None
    models: dict[str, ModelSpec]
    role_bindings: dict[str, dict[Role, list[str]]]
    role_limits: dict[Role, RoleLimit] = Field(default_factory=dict)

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
    # Input tokens one run may send in total (ADR 0013). Free endpoints cost USD 0, so the USD budget alone never
    # stops a long run there.
    max_input_tokens: int | None = Field(default=None, gt=0)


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
    # advise_then_open (ADR 0013): the advisor writes the approach in one call, the open executor does the work and
    # the frontier reviewer checks the diff. Only for frontier_executor rules.
    mode: Literal["execute", "advise_then_open"] = "execute"


class Rule(_Strict):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_\-]*$")
    when: When
    then: Then


class ToolParseWindow(_Strict):
    errors: int = Field(gt=0)
    steps: int = Field(gt=0)


class LogicCheckSettings(_Strict):
    """ADR 0016: after the checks pass, an independent model tries to break the change with tests it writes."""

    mode: Literal["auto", "always", "off"] = "auto"  # auto: the task types below and risky tasks
    task_types: list[str] = Field(default_factory=lambda: ["feature", "bugfix", "new_project"])
    max_tests: int = Field(default=3, ge=1, le=5)  # test files per hunt
    max_hunts: int = Field(default=1, ge=1, le=3)  # later rounds re-run the confirmed failing tests first
    test_timeout_s: int = Field(default=180, gt=0)
    install_property_lib: bool = True  # pip install hypothesis in the sandbox when it is missing (Python)
    on_insufficient: Literal["review", "accept"] = "review"  # nothing could be tested: ask for a review


class RoutingDefaults(_Strict):
    open_budget: Budget
    frontier_budget: Budget
    small_budget: Budget
    planner_budget: Budget | None = None  # ADR 0013; frontier_budget when not set
    review_sample_rate: float = Field(ge=0, le=1)
    review_diff_lines_over: int = Field(gt=0)
    compaction_at: float = Field(gt=0, lt=1)
    escalate_context_at: float = Field(gt=0, lt=1)
    loop_repeat_threshold: int = Field(gt=1)
    no_progress_steps: int = Field(gt=0)
    tool_parse_errors_window: ToolParseWindow
    # ADR 0013 token savings
    mask_keep_results: int = Field(default=3, ge=1)  # tool results kept in full; older ones become one line
    mask_batch_cached: int = Field(default=10, ge=1)  # on caching endpoints, hide in batches of this size
    fresh_retry_tokens: int = Field(default=12_000, gt=0)  # a longer retry starts a new, short conversation
    lateral_before_frontier: bool = True  # an advised retry runs on another open model family
    advisor: bool = True  # escalation from the open executor: an advisor call and an open retry first
    # ADR 0028: a small task the open models cannot do (or reach) goes to the cheap executor before the frontier one
    cheap_executor: bool = True
    # A task is small up to this many files (and not hard, cross-module or risky).
    cheap_max_files: int = Field(default=3, ge=1)
    # ADR 0030: a small task (the same test as the cheap executor's) is one task: no planner run, whatever the
    # intake said. Plan mode, chosen by the user, still plans.
    skip_plan_small_tasks: bool = True
    # ADR 0031: the tests passed and no file has changed since. After this many steps without finish() a note asks
    # for it; after as many more the run ends as finished and the system's checks run. A run budget or a loop stop
    # in that state also ends as finished, so the work is checked instead of restarted. 0 turns it off.
    done_check_steps: int = Field(default=3, ge=0)
    # ADR 0034: an executor run that has changed no file after this many steps gets one note to make the change now.
    # In every finished live run the first change came by step 6. 0 turns it off.
    write_note_steps: int = Field(default=8, ge=0)
    # ADR 0045: on an endpoint that caches nothing, an executor run stops re-sending the README and the repo map
    # after its first file change (they are about a third of each step's input on a real project).
    slim_context_after_change: bool = True
    logic_check: LogicCheckSettings = Field(default_factory=LogicCheckSettings)  # ADR 0016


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
