"""Application settings, read from the environment (plan section 10)."""

from __future__ import annotations

import ipaddress
import re
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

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
    "LMSTUDIO_API_BASE",  # a local LM Studio server (ADR 0022), the same way
)


def env_value(value: str | None) -> str:
    """An env value without a stray inline comment.

    Docker Compose reads `KEY=   # comment` (an empty value followed by a comment) as the value "# comment".
    Such a value means "not set". Other values are returned unchanged.
    """
    v = value or ""
    return "" if v.strip().startswith("#") else v


def async_database_url(url: str) -> str:
    """The URL in the form SQLAlchemy's asyncpg driver takes. Hosts such as Render hand out `postgresql://...`, with
    `sslmode=` for TLS, which asyncpg calls `ssl=` (ADR 0047)."""
    parts = urlsplit(url.strip())
    if parts.scheme not in {"postgres", "postgresql", "postgresql+asyncpg"}:
        return url
    query = re.sub(r"(^|&)sslmode=", r"\1ssl=", parts.query)
    netloc = parts.netloc
    if (parts.hostname or "").endswith(".neon.tech"):
        # Neon's page gives the address of its pooler, which breaks prepared statements and the lock that migrations
        # take, and an option that asyncpg does not know. The same address without "-pooler" is the database itself.
        netloc = netloc.replace("-pooler.", ".")
        query = "&".join(p for p in query.split("&") if not p.startswith("channel_binding="))
    return urlunsplit(parts._replace(scheme="postgresql+asyncpg", netloc=netloc, query=query))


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
    # Behind a proxy that holds a response until it ends (a Cloudflare quick tunnel, ADR 0019), set this above 0:
    # each events response then ends soon after it has sent events, or after this many idle seconds, and the
    # browser asks again from the last seq. 0 keeps one open stream.
    SSE_LONG_POLL_S: float = Field(default=0.0, ge=0, le=90)

    # Visitors (ADR 0047). Off: the admin is the only account. The limits hold for every account but the admin.
    SIGNUP_ENABLED: bool = False
    MAX_USERS: int = Field(default=200, ge=1)
    USER_MONTHLY_BUDGET_USD: Decimal = Decimal("1.00")
    USER_MAX_PROJECTS: int = Field(default=5, ge=1)
    USER_MAX_ACTIVE_TURNS: int = Field(default=1, ge=1)
    USER_MAX_TURNS_PER_DAY: int = Field(
        default=0, ge=0
    )  # 0: no limit. For free models, which cost no budget.
    # The Gemini key has no billing (ADR 0048). Google's terms then ask for two things: people know that Google may use
    # what they send, and nobody in the EEA, Switzerland or the UK uses it. Sign-up says and checks both.
    GEMINI_FREE_TIER: bool = False

    # Data
    DATABASE_URL: str = "postgresql+asyncpg://coding_agent:coding_agent@db:5432/coding_agent"
    REDIS_URL: str = "redis://redis:6379/0"

    # Models
    LLM_MODE: Literal["live", "fake"] = "live"
    DEFAULT_PROFILE: Literal["hybrid", "frontier_only", "open_only"] = "hybrid"
    REFERENCE_MODEL: str = "claude-opus-5-5"
    CONFIDENTIAL_MODE: bool = False
    ALLOW_TRIAL_ENDPOINTS: bool = True
    # ADR 0029: how far the intake reads the code before it decides. auto: a code search for every change request,
    # and a model that reads the matching code unless the change is small and low-risk; always: that model every
    # time; off: the message alone (the intake before ADR 0029).
    INTAKE_ANALYSIS: Literal["auto", "always", "off"] = "auto"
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
    # Run the worker's job slots inside the API process: one small server without room for a second one (ADR 0048).
    WORKER_IN_API: bool = False
    # Where the agent's commands run: containers of the local Docker engine, or sandboxes at Vercel (ADR 0049).
    SANDBOX_BACKEND: Literal["docker", "vercel"] = "docker"
    VERCEL_TOKEN: str = ""
    VERCEL_TEAM_ID: str = ""
    VERCEL_PROJECT_ID: str = ""
    VERCEL_TEMPLATE: str = "coding-agent-template"  # made by `python -m app.sandbox.hosted_template`
    VERCEL_REGION: str = "pdx1"
    VERCEL_VCPUS: int = Field(default=1, ge=1, le=4)  # each with 2 GB of memory
    # A sandbox ends at most this long after its last command.
    VERCEL_IDLE_S: int = Field(default=300, ge=60, le=1500)
    # One per person with files; the free plan has room for 15. When they are all taken and another person comes, the
    # drive unused longest is deleted, if nobody used it for SANDBOX_KEEP_DAYS.
    VERCEL_MAX_DRIVES: int = Field(default=15, ge=1)
    SANDBOX_KEEP_DAYS: int = Field(default=7, ge=1)
    # What all sandboxes together may use in any 31 days, and one visitor in 24 hours. 0: no limit. The free plan has
    # 5 CPU hours, 420 GB-hours of memory, 20 GB of outgoing data and 5,000 starts a month.
    SANDBOX_MONTH_CPU_HOURS: float = Field(default=4, ge=0)
    SANDBOX_MONTH_GB_HOURS: float = Field(default=340, ge=0)
    SANDBOX_MONTH_EGRESS_GB: float = Field(default=16, ge=0)
    SANDBOX_MONTH_STARTS: int = Field(default=4000, ge=0)
    USER_DAY_CPU_MINUTES: float = Field(default=6, ge=0)
    WORKER_CONCURRENCY: int = Field(default=2, ge=1, le=16)
    # Extra slots that run only short jobs (imports, deletes, terminal commands), so they never wait behind a turn
    # (ADR 0041). 0 turns the lane off; the main slots still take short jobs first.
    WORKER_SHORT_CONCURRENCY: int = Field(default=1, ge=0, le=8)
    WORKER_POLL_S: float = Field(default=0.5, ge=0.1, le=10)  # how often a free job slot looks for work
    SANDBOX_IMAGE: str = "coding-agent-sandbox:latest"
    SANDBOX_CPUS: float = 2
    SANDBOX_MEMORY: str = "4g"
    SANDBOX_NETWORK: Literal["bridge", "none"] = "bridge"
    SANDBOX_IDLE_MINUTES: int = 30
    # Package cache shared by evaluation runs (their projects are fixed fixtures); empty turns it off.
    EVAL_CACHE_VOLUME: str = "coding-agent-evals-cache"
    MAX_UPLOAD_MB: int = 200
    UPLOAD_DIR: Path = Path("/data/uploads")
    # A worker on another machine than the API (ADR 0047) has no shared upload folder: it fetches zips from here.
    UPLOAD_SOURCE_URL: str = ""
    # The API then keeps zips until the folder holds this much, and drops the oldest. 0: the worker deletes them.
    UPLOAD_DIR_MAX_MB: int = Field(default=0, ge=0)
    # Names and labels of this worker's containers. Two workers on one Docker engine need different ones, or each
    # removes the other's containers as leftovers.
    SANDBOX_PREFIX: str = Field(default="ca", pattern=r"^[a-z][a-z0-9-]{0,20}$")
    # The network and proxy that sandboxes use instead of the default bridge. Required for visitors' code: the default
    # bridge reaches the host and its home network.
    SANDBOX_EGRESS_NETWORK: str = ""
    SANDBOX_EGRESS_PROXY: str = ""
    SANDBOX_MAX_PROJECT_MB: int = Field(default=0, ge=0)  # 0: no limit
    # Session containers that may run at once; the one unused longest makes room for a new one. 0: no limit.
    SANDBOX_MAX_RUNNING: int = Field(default=0, ge=0)
    # Stop every sandbox while the drive that holds HOST_DISK_PATH has less than this free. 0: off.
    HOST_MIN_FREE_GB: float = Field(default=0, ge=0)
    HOST_DISK_PATH: Path = Path("/host-disk")

    @model_validator(mode="before")
    @classmethod
    def _drop_inline_comments(cls, data: object) -> object:
        if isinstance(data, dict):
            return {k: env_value(v) if isinstance(v, str) else v for k, v in data.items()}
        return data

    @field_validator("DATABASE_URL")
    @classmethod
    def _asyncpg_url(cls, v: str) -> str:
        return async_database_url(v)

    @field_validator("LOG_LEVEL")
    @classmethod
    def _lower(cls, v: str) -> str:
        return v.lower()

    @property
    def app_origins(self) -> list[str]:
        """APP_ORIGIN may list several addresses, comma-separated (ADR 0018: the local proxy and a Vercel frontend)."""
        return [o.strip().rstrip("/") for o in self.APP_ORIGIN.split(",") if o.strip()]

    @property
    def origin(self) -> str:
        origins = self.app_origins
        return origins[0] if origins else f"http://localhost:{self.APP_PORT}"

    @property
    def allowed_origins(self) -> set[str]:
        if self.app_origins:
            return set(self.app_origins)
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
        if self.AUTH_MODE == "none" and self.SIGNUP_ENABLED:
            raise RuntimeError("SIGNUP_ENABLED needs AUTH_MODE=password")
        if self.AUTH_MODE == "password" and not self.ADMIN_PASSWORD:
            raise RuntimeError("ADMIN_PASSWORD is required when AUTH_MODE=password")
        if len(self.APP_SECRET_KEY) < 32:
            raise RuntimeError(
                "APP_SECRET_KEY must be at least 32 characters (scripts/dev.* can generate one)"
            )
        if self.WORKER_IN_API:
            self.validate_worker()

    def validate_worker(self) -> None:
        """The worker runs the code. Refuse to run visitors' code where it could reach the host's network."""
        if bool(self.SANDBOX_EGRESS_NETWORK) != bool(self.SANDBOX_EGRESS_PROXY):
            raise RuntimeError("Set SANDBOX_EGRESS_NETWORK and SANDBOX_EGRESS_PROXY together")
        if self.SANDBOX_BACKEND == "vercel":  # each sandbox is a machine of its own, away from ours
            if not (self.VERCEL_TOKEN and self.VERCEL_TEAM_ID and self.VERCEL_PROJECT_ID):
                raise RuntimeError(
                    "SANDBOX_BACKEND=vercel needs VERCEL_TOKEN, VERCEL_TEAM_ID and VERCEL_PROJECT_ID"
                )
            return
        if self.SIGNUP_ENABLED and not self.SANDBOX_EGRESS_NETWORK:
            raise RuntimeError(
                "SIGNUP_ENABLED needs SANDBOX_EGRESS_NETWORK and SANDBOX_EGRESS_PROXY: without them visitors' code "
                "can reach this machine and its network (deploy/docker-compose.render-worker.yml sets both)"
            )


@lru_cache
def get_settings() -> Settings:
    return Settings()
