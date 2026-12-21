"""Models page status reasons (QA finding pages-config-15): a missing key says where to add it."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from app.api.models import endpoint_status, missing_key_reason
from app.core.settings import Settings
from app.registry.registry import Registry
from app.registry.schema import load_registry_file

FILE = load_registry_file(Path(__file__).resolve().parents[2] / "config" / "models.yaml")
NOW = datetime(2026, 12, 14, tzinfo=UTC)


def registry(env: dict[str, str]) -> Registry:
    settings = Settings(
        LLM_MODE="live", DEFAULT_PROFILE="hybrid", CONFIDENTIAL_MODE=False, ALLOW_TRIAL_ENDPOINTS=True
    )
    return Registry(file=FILE, settings=settings, env=env)  # type: ignore[arg-type]


def test_a_provider_key_points_to_the_settings_page() -> None:
    reg = registry({})
    _key, _model, ep = reg.endpoint("openai-gpt-5.5")
    status, reason = endpoint_status(reg, ep, None, NOW)
    assert status == "no_key"
    assert reason == "OPENAI_API_KEY is not set: add it on the Settings page or in .env"


def test_a_local_server_url_is_set_in_env_only() -> None:
    reg = registry({})
    _key, _model, ep = reg.endpoint("ollama-local")
    status, reason = endpoint_status(reg, ep, None, NOW)
    assert status == "no_key"
    assert reason == "OLLAMA_API_BASE is not set in .env"


def test_a_set_key_is_not_reported() -> None:
    reg = registry({"OPENAI_API_KEY": "sk-test"})
    _key, _model, ep = reg.endpoint("openai-gpt-5.5")
    status, _reason = endpoint_status(reg, ep, None, NOW)
    assert status != "no_key"


def test_reason_wording() -> None:
    assert (
        missing_key_reason("GEMINI_API_KEY")
        == "GEMINI_API_KEY is not set: add it on the Settings page or in .env"
    )
    assert missing_key_reason("NVIDIA_API_KEY_2").endswith("add it on the Settings page or in .env")
    assert missing_key_reason("LMSTUDIO_API_BASE") == "LMSTUDIO_API_BASE is not set in .env"
    assert missing_key_reason("an API key") == "An API key is not set in .env"
    assert missing_key_reason(None) == "An API key is not set in .env"
