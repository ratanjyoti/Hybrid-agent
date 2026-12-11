"""Application settings, read from the environment (plan section 10)."""

from __future__ import annotations

import ipaddress
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]

# Provider key env vars the registry may reference. Values are never returned by the API.
PROVIDER_KEY_ENVS = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "NVIDIA_API_KEY",
    "NVIDIA_API_KEY_2",  # spare keys (ADR 0017)
    "NVIDIA_API_KEY_3",
    "DEEPINFRA_API_KEY",
    "OPENROUTER_API_KEY",
    "GEMINI_API_KEY",
    "TOGETHER_API_KEY",
    "FIREWORKS_API_KEY",
    "DEEPSEEK_API_KEY",
    "OLLAMA_API_BASE",  # a local Ollama server (ADR 0010): the URL is the "key" of the local endpoint
)


def env_value(value: str | None) -> str:
    """An env value without a stray inline comment.

    Docker Compose reads `KEY=   # comment` (an empty value followed by a comment) as the value "# comment".
    Such a value means "not set". Other values are returned unchanged.
    """
    v = value or ""
    return "" if v.strip().startswith("#") else v


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=True)

    # App
    APP_NAME: str = "Coding Agent"
    APP_PORT: int = 3400
    APP_BIND: str = "127.0.0.1"
    APP_ORIGIN: str = ""  # defaults to http://localhost:APP_PORT
    APP_SECRET_KEY: str = ""
    AUTH_MODE: Literal["password", "none"] = "password"
    ADMIN_EMAIL: str = "admin@example.com"
    ADMIN_PASSWORD: str = ""
    LOG_LEVEL: str = "info"
    COOKIE_SECURE: bool = False

    # Data
    DATABASE_URL: str = "postgresql+asyncpg://coding_agent:coding_agent@db:5432/coding_agent"
    REDIS_URL: str = "redis://redis:6379/0"

    # Models
    LLM_MODE: Literal["live", "fake"] = "live"
    DEFAULT_PROFILE: Literal["hybrid", "frontier_only", "open_only"] = "hybrid"
    REFERENCE_MODEL: str = "claude-opus-5-5"
    CONFIDENTIAL_MODE: bool = False
    ALLOW_TRIAL_ENDPOINTS: bool = True
    MODELS_CONFIG: Path = BACKEND_DIR / "config" / "models.yaml"
    ROUTING_CONFIG: Path = BACKEND_DIR / "config" / "routing.yaml"
    FAKE_SCRIPTS_DIR: Path = BACKEND_DIR / "app" / "llm" / "fake_scripts"
    # Exact-match cache for small one-shot calls (intake, titles, handoff summaries), ADR 0010. 0 turns it off.
    RESPONSE_CACHE_TTL_S: int = Field(default=86_400, ge=0)

    # Budgets (USD)
    TASK_BUDGET_USD: Decimal = Decimal("2.00")
    SESSION_BUDGET_USD: Decimal = Decimal("10")
    MONTHLY_BUDGET_USD: Decimal = Decimal("100")
    LIVE_LLM_TESTS: bool = False
    LIVE_TEST_MAX_USD: Decimal = Decimal("0.50")

    # Worker and sandbox
    WORKER_CONCURRENCY: int = Field(default=2, ge=1, le=16)
    SANDBOX_IMAGE: str = "coding-agent-sandbox:latest"
    SANDBOX_CPUS: float = 2
    SANDBOX_MEMORY: str = "4g"
    SANDBOX_NETWORK: Literal["bridge", "none"] = "bridge"
    SANDBOX_IDLE_MINUTES: int = 30
    # Package cache shared by evaluation runs (their projects are fixed fixtures); empty turns it off.
    EVAL_CACHE_VOLUME: str = "coding-agent-evals-cache"
    MAX_UPLOAD_MB: int = 200
    UPLOAD_DIR: Path = Path("/data/uploads")

    @model_validator(mode="before")
    @classmethod
    def _drop_inline_comments(cls, data: object) -> object:
        if isinstance(data, dict):
            return {k: env_value(v) if isinstance(v, str) else v for k, v in data.items()}
        return data

    @field_validator("LOG_LEVEL")
    @classmethod
    def _lower(cls, v: str) -> str:
        return v.lower()

    @property
    def origin(self) -> str:
        return self.APP_ORIGIN or f"http://localhost:{self.APP_PORT}"

    @property
    def allowed_origins(self) -> set[str]:
        if self.APP_ORIGIN:
            return {self.APP_ORIGIN.rstrip("/")}
        return {f"http://localhost:{self.APP_PORT}", f"http://127.0.0.1:{self.APP_PORT}"}

    def bind_is_loopback(self) -> bool:
        if self.APP_BIND in {"localhost"}:
            return True
        try:
            return ipaddress.ip_address(self.APP_BIND).is_loopback
        except ValueError:
            return False

    def validate_startup(self) -> None:
        """Refuse unsafe configurations (plan section 12)."""
        if self.AUTH_MODE == "none" and not self.bind_is_loopback():
            raise RuntimeError("AUTH_MODE=none is only allowed when APP_BIND is a loopback address")
        if self.AUTH_MODE == "password" and not self.ADMIN_PASSWORD:
            raise RuntimeError("ADMIN_PASSWORD is required when AUTH_MODE=password")
        if len(self.APP_SECRET_KEY) < 32:
            raise RuntimeError(
                "APP_SECRET_KEY must be at least 32 characters (scripts/dev.* can generate one)"
            )


@lru_cache
def get_settings() -> Settings:
    return Settings()
