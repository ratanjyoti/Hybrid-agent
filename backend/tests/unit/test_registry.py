"""Registry, endpoint selection (plan 5.2) and routing rules (plan 5.3)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from pydantic import ValidationError

from app.core.settings import Settings
from app.registry.overrides import RoutingOverrides, load_overrides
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
from app.router.engine import Router, TaskFeatures, effective_policy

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


def test_the_free_sites_models_cost_nothing_and_fill_every_role() -> None:
    """models.free.yaml (ADR 0048): one Gemini key without billing must be enough for every role and every policy.
    Claude (ADR 0054) is used only while its own key is set."""
    free = load_registry_file(CONFIG / "models.free.yaml")
    for profile in ("hybrid", "frontier_only", "open_only"):
        settings = Settings(LLM_MODE="live", DEFAULT_PROFILE=profile, CONFIDENTIAL_MODE=False)
        reg = Registry(file=free, settings=settings, env={"GEMINI_API_KEY": "x"})
        for role in ROLES:
            assert reg.select(role).endpoint.key_env == "GEMINI_API_KEY", (profile, role)
    for key, model in free.models.items():
        for e in model.endpoints:
            if not model.fake and e.key_env == "GEMINI_API_KEY":
                assert (e.price.input, e.price.output, e.price.cache_read, e.price.cache_write) == (
                    0,
                    0,
                    0,
                    0,
                ), key
                assert e.data_training is True, key  # confidential mode must not use them


def test_the_free_site_waits_for_one_busy_model_at_most() -> None:
    """The bigger free models are often silent for a minute (ADR 0048). Flash-Lite, which answers, comes first or
    second among the free models (Claude, before them in some roles, answers when its key is set)."""
    for role, models in load_registry_file(CONFIG / "models.free.yaml").role_bindings["hybrid"].items():
        free = [m for m in models if not m.startswith("claude-")]
        assert any("flash-lite" in m for m in free[:2]), role


def test_claude_on_the_free_site_takes_the_frontier_roles_and_open_only_stays_free() -> None:
    """ADR 0054: with ANTHROPIC_API_KEY set, Sonnet plans, reviews and runs risky tasks, Haiku the cheap executor, and
    "Open only" reaches no paid model, so a used-up budget does not stop it."""
    free = load_registry_file(CONFIG / "models.free.yaml")
    keys = {"GEMINI_API_KEY": "g", "ANTHROPIC_API_KEY": "a"}
    reg = Registry(file=free, settings=Settings(LLM_MODE="live", CONFIDENTIAL_MODE=False), env=keys)
    for role in (
        "planner",
        "planner_deep",
        "reviewer",
        "advisor",
        "frontier_executor",
        "rescue",
        "checker_deep",
    ):
        assert reg.select(role).model_key == "claude-sonnet-5-5", role
    assert reg.select("cheap_executor").model_key == "claude-haiku-5-5"
    for role in ("intake", "open_executor", "ask", "checker", "judge"):
        assert reg.select(role).model_key.startswith("gemini-"), role
    assert reg.select("open_executor", "frontier_only").model_key == "claude-sonnet-5-5"
    for role in ROLES:
        assert reg.select(role, "open_only").model_key.startswith("gemini-"), role
    assert [reg.profile_is_free(p) for p in (None, "frontier_only", "open_only")] == [False, False, True]
    gemini_only = Registry(file=free, settings=Settings(LLM_MODE="live"), env={"GEMINI_API_KEY": "g"})
    assert all(gemini_only.profile_is_free(p) for p in (None, "frontier_only", "open_only"))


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
    assert reg.select("intake").endpoint.id == "gemini-3.5-flash-lite-free"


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


CLAUDE_ENDPOINTS = ["anthropic-sonnet-5-5", "anthropic-opus-5-5"]


def test_an_avoided_family_still_comes_before_the_open_fallback() -> None:
    """ADR 0016: the deep logic check avoids the executor's model family. With only Anthropic and NVIDIA keys that
    family is the only frontier one: it checks, instead of a cheap open model (whose warning was dropped)."""
    reg = make({"ANTHROPIC_API_KEY": "x", "NVIDIA_API_KEY": "x"})
    sel = reg.select("checker_deep", avoid=CLAUDE_ENDPOINTS)
    assert (sel.model_key, sel.warning) == ("claude-sonnet-5-5", None)
    # Another frontier family takes the check when it is set up.
    both = make({"ANTHROPIC_API_KEY": "x", "OPENAI_API_KEY": "x", "NVIDIA_API_KEY": "x"})
    assert both.select("checker_deep", avoid=CLAUDE_ENDPOINTS).model_key == "gpt-5.5"
    # `exclude` (failed in this request) stays strict: then comes the open fallback, with its warning.
    failed = reg.select("checker_deep", exclude=CLAUDE_ENDPOINTS)
    assert failed.model.tier == "open" and failed.warning
    # Open roles: another model first, the avoided one when nothing else serves.
    nim = make({"NVIDIA_API_KEY": "x"})
    assert nim.select("checker", avoid=["nim-nemotron-3-ultra"]).model_key == "kimi-k3.1-pro"
    every_nim = [
        "nim-kimi-k3.1-pro",
        "nim-nemotron-3-ultra",
        "nim-minimax-m3.1-flash",
        "nim-nemotron-3.5-super-vl",
    ]
    assert nim.select("checker", avoid=every_nim).model_key == "nemotron-3-ultra"
    # The open fallback of a frontier role avoids the family too while it can.
    fallback = nim.select("checker_deep", avoid=["nim-minimax-m3.1-flash"])
    assert fallback.model_key == "kimi-k3.1-pro" and fallback.warning
    assert nim.select("checker_deep").model_key == "minimax-m3.1-flash"


class _SettingsDb:
    """The `settings` row as load_overrides reads it."""

    def __init__(self, value: dict[str, object]) -> None:
        self.value = value

    async def execute(self, _stmt: object) -> object:
        row = SimpleNamespace(value=self.value)
        return SimpleNamespace(scalar_one_or_none=lambda: row)


async def test_saved_routing_that_names_a_removed_model_still_routes() -> None:
    """A settings row saved before a model was removed or renamed in models.yaml: every selection raised KeyError."""
    value: dict[str, object] = {
        "profile": "hybrid",
        "bindings": {"hybrid": {"open_executor": ["old-model", "glm-5.3"], "small": ["older-model"]}},
        "disabled_endpoints": ["nim-minimax-m3.1-flash", "old-endpoint"],
    }
    o = await load_overrides(_SettingsDb(value), FILE)  # type: ignore[arg-type]
    assert o is not None and o.profile == "hybrid"  # the rest of the owner's settings is kept
    assert o.bindings == {"hybrid": {"open_executor": ["glm-5.3"]}}
    assert o.disabled_endpoints == ["nim-minimax-m3.1-flash"]
    reg = make(ALL_KEYS).with_overrides(o)
    assert reg.select("open_executor").model_key == "glm-5.3"
    # A role whose list ends up empty uses the file again.
    assert reg.bindings("small") == FILE.role_bindings["hybrid"]["small"]
    # Overrides that were never checked against the file do not break selection either.
    raw = make(ALL_KEYS).with_overrides(RoutingOverrides.model_validate(value))
    assert raw.select("open_executor").model_key == "glm-5.3"
    assert raw.select("small").model_key == "gemini-3.5-flash-lite"


def test_profiles_and_fake_mode() -> None:
    reg = make(ALL_KEYS)
    assert reg.select("open_executor", "frontier_only").model_key == "claude-sonnet-5-5"
    assert reg.select("planner", "open_only").model_key == "glm-5.3"
    assert reg.select("intake", "frontier_only").model_key == "gemini-3.5-flash-lite"  # inherited from hybrid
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


def test_a_role_the_policy_changed_gets_that_roles_budget() -> None:
    """frontier_only turns R9's open executor into the frontier executor; R9's own budget ($0.15) is the open
    model's, and capped a Sonnet run so that it stopped with E5."""
    d = ROUTER.route(TaskFeatures(type="bugfix", policy="frontier_only"))
    assert (d.rule_id, d.role) == ("R9-default", "frontier_executor")
    frontier = ROUTER.defaults.frontier_budget
    assert d.budget == frontier and d.budget.max_usd == Decimal("1.50")
    # The rule's own role keeps the rule's budget.
    assert ROUTER.route(TaskFeatures(type="bugfix")).budget.max_usd == Decimal("0.15")
    hard = ROUTER.route(TaskFeatures(type="feature", hard=True, policy="frontier_only"))
    assert (hard.role, hard.mode, hard.budget) == ("frontier_executor", "execute", frontier)


@pytest.mark.parametrize(
    ("policy", "profile", "expected"),
    [
        ("auto", "frontier_only", "frontier_only"),  # an evaluation item or the Models page default
        ("auto", "open_only", "open_only"),
        ("auto", "hybrid", "auto"),
        ("auto", "fake", "auto"),  # demo mode keeps its profiles apart through the bindings
        ("open_only", "frontier_only", "open_only"),  # the session's own choice wins
        ("frontier_only", "hybrid", "frontier_only"),
    ],
)
def test_an_auto_session_routes_like_its_profile(policy: str, profile: str, expected: str) -> None:
    assert effective_policy(policy, profile) == expected


def test_an_auto_session_under_frontier_only_keeps_the_frontier_executor() -> None:
    f = TaskFeatures(type="bugfix", policy=effective_policy("auto", "frontier_only"))
    d = ROUTER.route(f)
    assert (d.role, d.budget) == ("frontier_executor", ROUTER.defaults.frontier_budget)
    f = TaskFeatures(type="feature", hard=True, policy=effective_policy("auto", "frontier_only"))
    hard = ROUTER.route(f)
    assert (hard.role, hard.mode) == ("frontier_executor", "execute")  # not advise_then_open


def test_inline_comment_is_not_a_key() -> None:
    # Docker Compose turns `NVIDIA_API_KEY=   # comment` into the value "# comment".
    reg = make({"NVIDIA_API_KEY": "# build.nvidia.com (free developer key)", "DEEPINFRA_API_KEY": " di-key "})
    nim = FILE.models["glm-5.3-flash"].endpoints[0]
    assert not reg.has_key(nim) and reg.key_for(nim) is None
    assert reg.key_for(FILE.models["glm-5.3-flash"].endpoints[1]) == "di-key"
    s = Settings(APP_ORIGIN="# optional, e.g. https://agent.example.com", ADMIN_PASSWORD=" pw ")  # type: ignore[call-arg]
    assert s.APP_ORIGIN == "" and s.origin == "http://localhost:3400"
    assert s.ADMIN_PASSWORD == " pw "  # other values are not changed


def test_nemotron_super_vl_is_a_free_fallback_before_haiku() -> None:
    """QA 2026-12-13: with only an NVIDIA key and Kimi busy, ask, reviewer_lite and checker get a free NIM model
    instead of Claude Haiku; small jobs switch its thinking off through chat_template_kwargs."""
    nim_and_claude = make({"NVIDIA_API_KEY": "x", "ANTHROPIC_API_KEY": "x"})
    assert nim_and_claude.select("ask").model_key == "nemotron-3.5-super-vl"
    busy = ["nim-nemotron-3-ultra", "nim-kimi-k3.1-pro"]
    assert nim_and_claude.select("reviewer_lite", exclude=busy).model_key == "nemotron-3.5-super-vl"
    vl = nim_and_claude.model("nemotron-3.5-super-vl").endpoints[0]
    assert vl.price.output == 0 and vl.extra_body == {"chat_template_kwargs": {"enable_thinking": True}}
    assert vl.no_thinking_params == {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}


def test_the_fast_free_model_checks_and_reviews_first() -> None:
    """ADR 0031: Nemotron 3 Ultra (median 29 s) before Kimi (83-173 s) for the logic check and the sampled review;
    Kimi checks the work Ultra wrote."""
    nim = make({"NVIDIA_API_KEY": "x"})
    for profile in ("hybrid", "open_only"):
        assert nim.select("checker", profile).model_key == "nemotron-3-ultra"
        assert nim.select("reviewer_lite", profile).model_key == "nemotron-3-ultra"
    assert nim.select("checker", avoid=["nim-nemotron-3-ultra"]).model_key == "kimi-k3.1-pro"
