"""Provider keys saved from the Settings page (ADR 0021): stored encrypted, never returned, used by routing."""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import keystore
from app.core.settings import PROVIDER_KEY_ENVS
from app.db.models import Setting

pytestmark = pytest.mark.integration

SECRET = "sk-ant-test-0123456789abcdefWXYZ"


@pytest.fixture(autouse=True)
def _clean_keys(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # Every provider env var, not only the editable keys: a local server's base URL (LMSTUDIO_API_BASE in the
    # owner's .env) also counts as a provider for `has_provider_key`.
    for name in {*keystore.EDITABLE_KEYS, *PROVIDER_KEY_ENVS}:
        monkeypatch.delenv(name, raising=False)
    keystore.reset_for_tests()
    yield
    keystore.reset_for_tests()


def _by_name(r: httpx.Response) -> dict[str, dict[str, object]]:
    assert r.status_code == 200, r.text
    return {k["name"]: k for k in r.json()["items"]}


async def test_save_list_use_and_remove(
    auth_client: httpx.AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.settings import get_settings

    monkeypatch.setattr(get_settings(), "LLM_MODE", "live")
    keys = _by_name(await auth_client.get("/api/v1/settings/provider-keys"))
    assert (
        keys["ANTHROPIC_API_KEY"]["source"] is None
        and keys["ANTHROPIC_API_KEY"]["label"] == "Anthropic (Claude)"
    )
    assert "OLLAMA_API_BASE" not in keys
    assert "DEEPSEEK_API_KEY" not in keys  # no model in models.yaml uses it
    assert {"NVIDIA_API_KEY", "NVIDIA_API_KEY_2", "NVIDIA_API_KEY_3", "OPENAI_API_KEY"} <= set(keys)
    me = await auth_client.get("/api/v1/auth/me")
    assert me.json()["has_provider_key"] is False

    r = await auth_client.put(
        "/api/v1/settings/provider-keys/ANTHROPIC_API_KEY", json={"value": f"  {SECRET} "}
    )
    keys = _by_name(r)
    assert keys["ANTHROPIC_API_KEY"] == {
        "name": "ANTHROPIC_API_KEY",
        "label": "Anthropic (Claude)",
        "source": "app",
        "last4": "WXYZ",
        "updated_at": keys["ANTHROPIC_API_KEY"]["updated_at"],
    }
    assert SECRET not in r.text

    # Stored encrypted: the table never holds the key itself.
    row = (await db.execute(select(Setting).where(Setting.key == keystore.SETTING_KEY))).scalar_one()
    assert SECRET not in str(row.value) and "ct" in row.value["ANTHROPIC_API_KEY"]

    # Routing sees it: Claude models are no longer "no_key".
    models = {m["key"]: m for m in (await auth_client.get("/api/v1/models")).json()["models"]}
    assert models["claude-opus-5-5"]["status"] != "no_key"
    assert (await auth_client.get("/api/v1/auth/me")).json()["has_provider_key"] is True
    from app.registry.registry import get_registry

    reg = get_registry()
    assert reg.key_for(reg.endpoint(models["claude-opus-5-5"]["endpoints"][0]["id"])[2]) == SECRET

    # A key saved in the app wins over .env; removing it falls back to .env.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-from-env-0000000000ENV1")
    assert (
        _by_name(await auth_client.get("/api/v1/settings/provider-keys"))["ANTHROPIC_API_KEY"]["source"]
        == "app"
    )
    keys = _by_name(await auth_client.delete("/api/v1/settings/provider-keys/ANTHROPIC_API_KEY"))
    assert keys["ANTHROPIC_API_KEY"]["source"] == "env" and keys["ANTHROPIC_API_KEY"]["last4"] == "ENV1"
    assert (
        reg.key_for(reg.endpoint(models["claude-opus-5-5"]["endpoints"][0]["id"])[2])
        == "sk-ant-from-env-0000000000ENV1"
    )


async def test_bad_requests_never_echo_the_value(auth_client: httpx.AsyncClient) -> None:
    r = await auth_client.put("/api/v1/settings/provider-keys/NOT_A_KEY", json={"value": SECRET})
    assert r.status_code == 400 and r.json()["error"]["code"] == "unknown_key" and SECRET not in r.text
    r = await auth_client.put("/api/v1/settings/provider-keys/OLLAMA_API_BASE", json={"value": SECRET})
    assert r.status_code == 400
    r = await auth_client.put("/api/v1/settings/provider-keys/DEEPSEEK_API_KEY", json={"value": SECRET})
    assert r.status_code == 400 and r.json()["error"]["code"] == "unknown_key"
    r = await auth_client.put(
        "/api/v1/settings/provider-keys/OPENAI_API_KEY", json={"value": "sk-abc def ghij"}
    )
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_key" and "ghij" not in r.text
    r = await auth_client.put("/api/v1/settings/provider-keys/OPENAI_API_KEY", json={"value": "x" * 1001})
    assert r.status_code == 422 and "xxxxxxxx" not in r.text
    r = await auth_client.put("/api/v1/settings/provider-keys/OPENAI_API_KEY", json={"value": "short"})
    assert r.status_code == 422


async def test_changed_secret_makes_stored_keys_unreadable(
    auth_client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """A key encrypted under another APP_SECRET_KEY (the secret was changed) counts as not set until saved again."""
    from sqlalchemy.dialects.postgresql import insert

    old = keystore.encrypt(SECRET, secret="the-old-secret-the-old-secret-0123456789")
    value = {"GEMINI_API_KEY": {"ct": old, "updated_at": "2026-12-01T00:00:00+00:00"}}
    await db.execute(insert(Setting).values(key=keystore.SETTING_KEY, value=value))
    await db.commit()
    keys = _by_name(await auth_client.get("/api/v1/settings/provider-keys"))
    assert keys["GEMINI_API_KEY"]["source"] == "unreadable" and keys["GEMINI_API_KEY"]["last4"] == ""
    assert "GEMINI_API_KEY" not in keystore.stored_names()
    keys = _by_name(
        await auth_client.put("/api/v1/settings/provider-keys/GEMINI_API_KEY", json={"value": SECRET})
    )
    assert keys["GEMINI_API_KEY"]["source"] == "app" and keys["GEMINI_API_KEY"]["last4"] == "WXYZ"


async def test_unauthenticated_and_cross_site_are_refused(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/v1/settings/provider-keys")).status_code == 401
    r = await client.put(
        "/api/v1/settings/provider-keys/OPENAI_API_KEY",
        json={"value": SECRET},
        headers={"Origin": "https://evil.example"},
    )
    assert r.status_code in (401, 403)
