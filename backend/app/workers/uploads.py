"""Uploaded zips for a worker that shares no folder with the API (ADR 0047)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx

from app.core.security import create_upload_token
from app.core.settings import Settings, get_settings
from app.sandbox.manager import SandboxError

GONE = "The uploaded zip is gone; upload it again"


async def local_zip(
    project_id: str,
    zip_path: str | None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """The zip's path on this machine, fetched from the API first when UPLOAD_SOURCE_URL is set. A network problem is
    raised as it is, so the queue tries the import again."""
    s = settings or get_settings()
    if zip_path:
        here = await asyncio.to_thread(Path(zip_path).exists)
        if here:
            return zip_path
    if not s.UPLOAD_SOURCE_URL:
        raise SandboxError("upload_missing", GONE)
    dest = s.UPLOAD_DIR / f"{project_id}.zip"
    limit = s.MAX_UPLOAD_MB * 1024 * 1024
    url = f"{s.UPLOAD_SOURCE_URL.rstrip('/')}/api/v1/internal/uploads/{project_id}"
    headers = {"Authorization": f"Bearer {create_upload_token(s, project_id)}"}
    size = 0
    try:
        async with (
            httpx.AsyncClient(timeout=120, transport=transport) as client,
            client.stream("GET", url, headers=headers) as r,
        ):
            if r.status_code == 404:
                raise SandboxError("upload_missing", GONE)
            r.raise_for_status()
            await asyncio.to_thread(dest.parent.mkdir, parents=True, exist_ok=True)
            with dest.open("wb") as fh:
                async for chunk in r.aiter_bytes(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise SandboxError("too_large", f"The zip is larger than {s.MAX_UPLOAD_MB} MB")
                    fh.write(chunk)
    except BaseException:
        await asyncio.to_thread(dest.unlink, missing_ok=True)
        raise
    return str(dest)
