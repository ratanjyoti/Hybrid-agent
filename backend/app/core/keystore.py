"""Provider API keys saved from the Settings page (ADR 0021).

- Stored in the `settings` table (key `provider_keys`), each value encrypted with Fernet under a key derived from
  APP_SECRET_KEY. A database dump alone does not reveal them. If APP_SECRET_KEY changes, the stored keys can no longer
  be read; they count as "not set" and the page asks for them again.
- A key saved here wins over the same name in `.env`; removing it falls back to `.env`.
- Every process (API, worker) keeps the decrypted keys in memory and reloads them from the table at most every
  REFRESH_S seconds (and at once in the process that saved them). The registry reads keys through `stored_env`, a
  mapping that puts these keys on top of os.environ.
- Values never leave the server: the API returns only the last four characters.
"""

from __future__ import annotations

import base64
import hashlib
import os
import time
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.core.settings import PROVIDER_KEY_ENVS, get_settings
from app.db.models import Setting

log = get_logger(__name__)

SETTING_KEY = "provider_keys"
REFRESH_S = 5.0
# The names the Settings page may set: the provider keys, not the local Ollama URL.
EDITABLE_KEYS: tuple[str, ...] = tuple(
    n for n in PROVIDER_KEY_ENVS if n.endswith("_API_KEY") or "_API_KEY_" in n
)

_keys: dict[str, str] = {}
_loaded_at = 0.0


def _fernet(secret: str | None = None) -> Fernet:
    raw = (secret if secret is not None else get_settings().APP_SECRET_KEY).encode("utf-8")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"coding-agent provider keys v1|" + raw).digest()))


def encrypt(value: str, secret: str | None = None) -> str:
    return _fernet(secret).encrypt(value.encode("utf-8")).decode("ascii")


def decrypt(token: str, secret: str | None = None) -> str | None:
    try:
        return _fernet(secret).decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return None


def last4(value: str) -> str:
    return value[-4:] if len(value) >= 12 else ""


class StoredEnv(Mapping[str, str]):
    """os.environ with the keys saved from the Settings page on top."""

    def __getitem__(self, name: str) -> str:
        if name in _keys:
            return _keys[name]
        return os.environ[name]

    def __iter__(self) -> Iterator[str]:
        yield from _keys
        yield from (k for k in os.environ if k not in _keys)

    def __len__(self) -> int:
        return len(set(_keys) | set(os.environ))


stored_env = StoredEnv()


def stored_names() -> set[str]:
    return set(_keys)


async def _read_row(db: AsyncSession) -> dict[str, Any]:
    row = (await db.execute(select(Setting).where(Setting.key == SETTING_KEY))).scalar_one_or_none()
    return dict(row.value) if row is not None and isinstance(row.value, dict) else {}


async def refresh(db: AsyncSession, *, force: bool = False) -> None:
    """Reload the saved keys into this process (at most every REFRESH_S seconds unless forced)."""
    global _loaded_at
    if not force and time.monotonic() - _loaded_at < REFRESH_S:
        return
    stored = await _read_row(db)
    keys: dict[str, str] = {}
    for name, entry in stored.items():
        if name not in EDITABLE_KEYS or not isinstance(entry, dict):
            continue
        value = decrypt(str(entry.get("ct", "")))
        if value is None:
            log.warning("keystore.unreadable", name=name)  # APP_SECRET_KEY changed: ask for the key again
            continue
        keys[name] = value
    _keys.clear()
    _keys.update(keys)
    _loaded_at = time.monotonic()


async def describe(db: AsyncSession) -> dict[str, dict[str, Any]]:
    """For each editable key: where it comes from (app, env, unreadable or none) and its last four characters."""
    from app.core.settings import env_value

    await refresh(db, force=True)
    stored = await _read_row(db)
    out: dict[str, dict[str, Any]] = {}
    for name in EDITABLE_KEYS:
        entry = stored.get(name) if isinstance(stored.get(name), dict) else None
        env = env_value(os.environ.get(name)).strip()
        if name in _keys:
            out[name] = {
                "source": "app",
                "last4": last4(_keys[name]),
                "updated_at": (entry or {}).get("updated_at"),
            }
        elif entry is not None:
            out[name] = {"source": "unreadable", "last4": "", "updated_at": entry.get("updated_at")}
        elif env:
            out[name] = {"source": "env", "last4": last4(env), "updated_at": None}
        else:
            out[name] = {"source": None, "last4": "", "updated_at": None}
    return out


async def save_key(db: AsyncSession, name: str, value: str) -> None:
    stored = await _read_row(db)
    stored[name] = {"ct": encrypt(value), "updated_at": datetime.now(UTC).isoformat(timespec="seconds")}
    stmt = insert(Setting).values(key=SETTING_KEY, value=stored)
    await db.execute(stmt.on_conflict_do_update(index_elements=[Setting.key], set_={"value": stored}))
    await db.commit()
    await refresh(db, force=True)
    log.info("keystore.saved", name=name)


async def remove_key(db: AsyncSession, name: str) -> None:
    stored = await _read_row(db)
    if stored.pop(name, None) is not None:
        stmt = insert(Setting).values(key=SETTING_KEY, value=stored)
        await db.execute(stmt.on_conflict_do_update(index_elements=[Setting.key], set_={"value": stored}))
        await db.commit()
        log.info("keystore.removed", name=name)
    await refresh(db, force=True)


def reset_for_tests() -> None:
    global _loaded_at
    _keys.clear()
    _loaded_at = 0.0
