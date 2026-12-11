"""Provider API keys from the Settings page (ADR 0021). Values go in, never out: replies carry only the source and
the last four characters."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.deps import DB, CurrentUser
from app.core import keystore
from app.core.errors import bad_request

router = APIRouter(prefix="/settings/provider-keys", tags=["settings"])

LABELS = {
    "ANTHROPIC_API_KEY": "Anthropic (Claude)",
    "OPENAI_API_KEY": "OpenAI",
    "NVIDIA_API_KEY": "NVIDIA NIM",
    "NVIDIA_API_KEY_2": "NVIDIA NIM (spare 1)",
    "NVIDIA_API_KEY_3": "NVIDIA NIM (spare 2)",
    "DEEPINFRA_API_KEY": "DeepInfra",
    "OPENROUTER_API_KEY": "OpenRouter",
    "GEMINI_API_KEY": "Google Gemini",
    "TOGETHER_API_KEY": "Together AI",
    "FIREWORKS_API_KEY": "Fireworks AI",
    "DEEPSEEK_API_KEY": "DeepSeek",
}


class ProviderKeyOut(BaseModel):
    name: str
    label: str
    source: Literal["app", "env", "unreadable"] | None  # where the key in use comes from; None = not set
    last4: str
    updated_at: str | None


class ProviderKeysOut(BaseModel):
    items: list[ProviderKeyOut]


class ProviderKeyIn(BaseModel):
    value: str = Field(min_length=8, max_length=1000)


def used_key_names() -> set[str]:
    """The key names some endpoint in models.yaml reads (main and spare keys): only these are worth offering."""
    from app.registry.registry import get_registry

    return {
        name
        for model in get_registry().file.models.values()
        for ep in model.endpoints
        for name in ep.key_envs
    }


async def _list(db: DB) -> ProviderKeysOut:
    used = used_key_names()
    info = {n: i for n, i in (await keystore.describe(db)).items() if n in used}
    return ProviderKeysOut(
        items=[
            ProviderKeyOut(
                name=n,
                label=LABELS.get(n, n),
                source=i["source"],
                last4=i["last4"],
                updated_at=i["updated_at"],
            )
            for n, i in info.items()
        ]
    )


def _check_name(name: str) -> str:
    if name not in keystore.EDITABLE_KEYS or name not in used_key_names():
        raise bad_request("unknown_key", "That is not a provider key this app uses")
    return name


@router.get("", response_model=ProviderKeysOut)
async def list_keys(db: DB, user: CurrentUser) -> ProviderKeysOut:
    del user
    return await _list(db)


@router.put("/{name}", response_model=ProviderKeysOut)
async def save_key(name: str, body: ProviderKeyIn, db: DB, user: CurrentUser) -> ProviderKeysOut:
    del user
    value = body.value.strip()
    if len(value) < 8 or any(ch.isspace() for ch in value):
        raise bad_request("bad_key", "Paste the key alone: no spaces or line breaks")
    await keystore.save_key(db, _check_name(name), value)
    return await _list(db)


@router.delete("/{name}", response_model=ProviderKeysOut)
async def remove_key(name: str, db: DB, user: CurrentUser) -> ProviderKeysOut:
    del user
    await keystore.remove_key(db, _check_name(name))
    return await _list(db)
