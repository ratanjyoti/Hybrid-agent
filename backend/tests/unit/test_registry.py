"""Registry, endpoint selection (plan 5.2) and routing rules (plan 5.3)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app.core.settings import Settings
from app.registry.registry import HealthState, NoModelAvailable, Registry
from app.registry.schema import (
    ROLES,
    SCHEMA_DIR,
    RegistryFile,
    RoutingFile,
    json_schemas,
    load_registry_file,
    load_routing_file,
)
from app.router.engine import Router, TaskFeatures

CONFIG = Path(__file__).resolve().parents[2] / "config"
FILE = load_registry_file(CONFIG / "models.yaml")


def make(env: dict[str, str] | None = None, **overrides: object) -> Registry:
    base = {
        "LLM_MODE": "live",
        "DEFAULT_PROFILE": "hybrid",
        "CONFIDENTIAL_MODE": False,
        "ALLOW_TRIAL_ENDPOINTS": True,
    }
    base.update(overrides)
    return Registry(file=FILE, settings=Settings(**base), env=env or {})  # type: ignore[arg-type]


ALL_KEYS = {
    k: "x"
    for k in (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "NVIDIA_API_KEY",
        "DEEPINFRA_API_KEY",
        "OPENROUTER_API_KEY",
        "GEMINI_API_KEY",
    )
}


def test_config_files_are_valid() -> None:
    reg = load_registry_file(CONFIG / "models.yaml")
    routing = load_routing_file(CONFIG / "routing.yaml")
    assert set(reg.role_bindings) == {"hybrid", "frontier_only", "open_only", "fake"}
    assert set(reg.role_bindings["fake"]) == set(ROLES)
    assert routing.rules[-1].id == "R9-default"


def test_json_schema_files_are_current() -> None:
    for name, schema in json_schemas().items():
        on_disk = json.loads((SCHEMA_DIR / name).read_text(encoding="utf-8"))
        assert on_disk == json.loads(json.dumps(schema, sort_keys=True)), (
            f"run `python -m app.registry.schema` ({name})"
        )


def test_verified_prices_and_ids() -> None:
    opus = FILE.models["claude-opus-5-5"].endpoints[0]
    assert opus.litellm_model == "anthropic/claude-opus-5-5"
    p = opus.price
    assert (p.input, p.cache_read, p.cache_write, p.output) == (
        Decimal("4"),
        Decimal("0.20"),
        Decimal("5"),
        Decimal("20"),
    )
    assert FILE.models["claude-sonnet-5-5"].endpoints[0].price.cache_read == Decimal("0.10")
    assert FILE.models["claude-haiku-5-5"].endpoints[0].long_context_price is not None
    assert FILE.models["claude-fable-5-2"].rescue_only


def test_invalid_registry_is_rejected() -> None:
    data = yaml.safe_load((CONFIG / "models.yaml").read_text(encoding="utf-8"))
    data["role_bindings"]["hybrid"]["planner"] = ["no-such-model"]
    with pytest.raises(ValidationError, match="unknown model"):
        RegistryFile.model_validate(data)
    data = yaml.safe_load((CONFIG / "models.yaml").read_text(encoding="utf-8"))
    data["models"]["gpt-5.5"]["endpoints"][0]["id"] = "anthropic-opus-5-5"
    with pytest.raises(ValidationError, match="duplicate endpoint"):
        RegistryFile.model_validate(data)
    data = yaml.safe_load((CONFIG / "models.yaml").read_text(encoding="utf-8"))
    del data["role_bindings"]["hybrid"]["small"]
    with pytest.raises(ValidationError, match="missing roles"):
        RegistryFile.model_validate(data)


def test_invalid_routing_is_rejected() -> None:
    data = yaml.safe_load((CONFIG / "routing.yaml").read_text(encoding="utf-8"))
    data["rules"] = data["rules"][:-1]
    with pytest.raises(ValidationError, match="catch-all"):
        RoutingFile.model_validate(data)
    data = yaml.safe_load((CONFIG / "routing.yaml").read_text(encoding="utf-8"))
    data["rules"][0]["then"]["role"] = "wizard"
    with pytest.raises(ValidationError):
        RoutingFile.model_validate(data)


def test_all_keys_picks_first_binding() -> None:
    reg = make(ALL_KEYS)
    assert reg.select("planner").endpoint.id == "anthropic-sonnet-5-5"  # ADR 0013: Opus plans new projects
    assert reg.select("planner_deep").endpoint.id == "anthropic-opus-5-5"
    assert reg.select("open_executor").endpoint.id == "deepinfra-deepseek-v4.1-flash"
    assert reg.select("intake").endpoint.id == "nim-glm-5.3-flash"


def test_fallback_when_a_key_is_missing() -> None:
    env = {"OPENAI_API_KEY": "x", "NVIDIA_API_KEY": "x"}
    reg = make(env)
    sel = reg.select("planner")
    assert sel.model_key == "gpt-5.5"
    assert ("anthropic-sonnet-5-5", "ANTHROPIC_API_KEY is not set") in sel.skipped
    # open_executor: deepseek (no DeepInfra/OpenRouter key), minimax-m3, glm-5.3 skipped; NIM minimax flash wins.
    assert reg.select("open_executor").endpoint.id == "nim-minimax-m3.1-flash"


def test_frontier_role_falls_back_to_open_with_warning() -> None:
    reg = make({"NVIDIA_API_KEY": "x"})
    sel = reg.select("planner")
    assert sel.model.tier == "open"
    assert sel.warning and "No frontier model" in sel.warning
    assert sel.endpoint.id == "nim-minimax-m3.1-flash"


def test_no_model_available() -> None:
    reg = make({})
    with pytest.raises(NoModelAvailable) as exc:
        reg.select("open_executor")
    assert any("NVIDIA_API_KEY is not set" in why for _eid, why in exc.value.skipped)
    with pytest.raises(NoModelAvailable):
        reg.select("planner")  # the open fallback has no key either


def test_confidential_mode_blocks_trial_and_unknown_training() -> None:
    reg = make({"NVIDIA_API_KEY": "x", "GEMINI_API_KEY": "x"}, CONFIDENTIAL_MODE=True)
    with pytest.raises(NoModelAvailable) as exc:
        reg.select("open_executor")
    reasons = dict(exc.value.skipped)
    assert reasons["nim-minimax-m3.1-flash"] == "blocked by confidential mode"
    assert reg.skip_reason(FILE.models["gemini-3.5-flash"].endpoints[0]) == "blocked by confidential mode"
    # With a commercial no-training endpoint available, confidential mode still works.
    reg = make({"NVIDIA_API_KEY": "x", "DEEPINFRA_API_KEY": "x"}, CONFIDENTIAL_MODE=True)
    assert reg.select("open_executor").endpoint.id == "deepinfra-deepseek-v4.1-flash"
    assert reg.select("intake").endpoint.id == "deepinfra-glm-5.3-flash"


def test_trial_endpoints_can_be_disabled() -> None:
    reg = make({"NVIDIA_API_KEY": "x"}, ALLOW_TRIAL_ENDPOINTS=False)
    with pytest.raises(NoModelAvailable) as exc:
        reg.select("small")
    assert dict(exc.value.skipped)["nim-glm-5.3-flash"] == "trial endpoints are disabled"


def test_health_skips_unhealthy_and_missing() -> None:
    reg = make(ALL_KEYS)
    now = datetime.now(UTC)
    health = {
        "deepinfra-deepseek-v4.1-flash": HealthState("unhealthy", now + timedelta(minutes=5)),
        "openrouter-deepseek-v4.1-flash": HealthState("missing"),
    }
    assert reg.select("open_executor", health=health).endpoint.id == "openrouter-minimax-m3"
    expired = {"deepinfra-deepseek-v4.1-flash": HealthState("unhealthy", now - timedelta(seconds=1))}
    assert reg.select("open_executor", health=expired).endpoint.id == "deepinfra-deepseek-v4.1-flash"


def test_exclude_and_pin_model() -> None:
    reg = make(ALL_KEYS)
    sel = reg.select("open_executor", exclude=["deepinfra-deepseek-v4.1-flash"])
    assert sel.endpoint.id == "openrouter-deepseek-v4.1-flash"
    with pytest.raises(NoModelAvailable):
        reg.select(
            "open_executor",
            only_model="deepseek-v4.1-flash",
            exclude=["deepinfra-deepseek-v4.1-flash", "openrouter-deepseek-v4.1-flash"],
        )


def test_profiles_and_fake_mode() -> None:
    reg = make(ALL_KEYS)
    assert reg.select("open_executor", "frontier_only").model_key == "claude-sonnet-5-5"
    assert reg.select("planner", "open_only").model_key == "glm-5.3"
    assert reg.select("intake", "frontier_only").model_key == "glm-5.3-flash"  # inherited from hybrid
    fake = make({}, LLM_MODE="fake")
    for role in ROLES:
        assert fake.select(role).model.fake
    assert fake.select("open_executor", "frontier_only").model_key == "fake-open"
    assert fake.skip_reason(FILE.models["gpt-5.5"].endpoints[0]) == "demo mode uses the scripted models"


def test_effective_context_defaults() -> None:
    assert FILE.models["claude-opus-5-5"].effective_window == 400_000
    spec = FILE.models["glm-5.3"].model_copy(update={"effective_context": None})
    assert spec.effective_window == 200_000  # open models: 50 % capped at 200k


ROUTER = Router(load_routing_file(CONFIG / "routing.yaml"))


@pytest.mark.parametrize(
    ("features", "rule", "role"),
    [
        (TaskFeatures(type="feature", needs_plan=True, stage="plan"), "R1-plan", "planner"),
        (TaskFeatures(type="bugfix", risk_tags=["auth"]), "R2-risky", "frontier_executor"),
        (TaskFeatures(type="docs"), "R3-utility", "small"),
        (TaskFeatures(type="devops", hard=True), "R4-devops-hard", "devops_executor"),
        (TaskFeatures(type="feature", est_files=12), "R5-hard", "open_executor"),  # advised (ADR 0013)
        (TaskFeatures(type="feature", cross_module=True), "R5-hard", "open_executor"),
        (TaskFeatures(type="question", mode="ask"), "R6-ask", "ask"),
        (TaskFeatures(type="bugfix"), "R9-default", "open_executor"),
        (TaskFeatures(type="feature", needs_plan=True, stage="execute"), "R9-default", "open_executor"),
    ],
)
def test_routing_rules(features: TaskFeatures, rule: str, role: str) -> None:
    d = ROUTER.route(features)
    assert (d.rule_id, d.role) == (rule, role)
    assert d.reason.startswith(rule)


def test_routing_budgets_and_policy() -> None:
    d = ROUTER.route(TaskFeatures(type="bugfix"))
    assert d.budget.max_usd == Decimal("0.15") and d.budget.max_steps == 40
    risky = ROUTER.route(TaskFeatures(type="bugfix", risk_tags=["payments"]))
    assert risky.review == "required" and risky.budget.max_usd == Decimal("1.50")
    assert ROUTER.route(TaskFeatures(type="bugfix", policy="frontier_only")).role == "frontier_executor"


def test_inline_comment_is_not_a_key() -> None:
    # Docker Compose turns `NVIDIA_API_KEY=   # comment` into the value "# comment".
    reg = make({"NVIDIA_API_KEY": "# build.nvidia.com (free developer key)", "DEEPINFRA_API_KEY": " di-key "})
    nim = FILE.models["glm-5.3-flash"].endpoints[0]
    assert not reg.has_key(nim) and reg.key_for(nim) is None
    assert reg.key_for(FILE.models["glm-5.3-flash"].endpoints[1]) == "di-key"
    s = Settings(APP_ORIGIN="# optional, e.g. https://agent.example.com", ADMIN_PASSWORD=" pw ")  # type: ignore[call-arg]
    assert s.APP_ORIGIN == "" and s.origin == "http://localhost:3400"
    assert s.ADMIN_PASSWORD == " pw "  # other values are not changed
