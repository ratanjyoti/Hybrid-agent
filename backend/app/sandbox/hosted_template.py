"""Make the template that hosted sandboxes start from (ADR 0049): once, and again after a change in sandbox/.

    docker compose run --rm --no-deps -e VERCEL_TOKEN=... -e VERCEL_TEAM_ID=... -e VERCEL_PROJECT_ID=... \\
        -v ./sandbox:/sandbox:ro worker python -m app.sandbox.hosted_template /sandbox

It is a sandbox like the others, with our tools installed, that is stopped and kept. For the two minutes that this takes,
no other sandbox can start.
"""

from __future__ import annotations

import asyncio
import io
import sys
import tarfile
import time
from pathlib import Path
from typing import Any

from app.core.settings import get_settings
from app.sandbox.hosted import HostedManager

IMAGE = "vercel/sandbox/python:3.15"  # the Python of sandbox/Dockerfile
BUILD_LIMIT_S = 900


async def build(folder: Path) -> None:
    from vercel.sandbox import NetworkPolicy, SandboxResources, SnapshotRetention

    settings = get_settings()
    if not (settings.VERCEL_TOKEN and settings.VERCEL_TEAM_ID and settings.VERCEL_PROJECT_ID):
        raise SystemExit("Set VERCEL_TOKEN, VERCEL_TEAM_ID and VERCEL_PROJECT_ID")
    client = HostedManager(settings).vercel
    started = time.monotonic()
    old = await _find(client, settings.VERCEL_TEMPLATE)
    if old is not None:
        await old.destroy(delete_orphan_snapshots=True)
    box = await client.create_sandbox(
        name=settings.VERCEL_TEMPLATE,
        image=IMAGE,
        region=settings.VERCEL_REGION,
        resources=SandboxResources(vcpus=2),
        execution_time_limit=BUILD_LIMIT_S,
        network_policy=NetworkPolicy.allow_all(),
        persistent=True,
        snapshot_retention=SnapshotRetention(count=1),
        snapshot_expiration=0,  # kept until it is deleted
        tags={"app": "template"},
    )
    try:
        packed = _pack(folder)
        script = "tar -xzf - -C /root && cp -r /root/agent-tools /opt/ && bash /root/hosted-setup.sh"
        done = await box.run_command("bash", ["-c", script], sudo=True, input=packed, capture_output=True)
        print((done.stdout + done.stderr).decode("utf-8", "replace")[-3000:], flush=True)
        if done.returncode != 0:
            raise SystemExit(f"The set-up failed ({done.returncode})")
        await box.stop()  # saves its disk: this is what the others start from
    except BaseException:
        await box.destroy(delete_orphan_snapshots=True)
        raise
    print(f"Made {settings.VERCEL_TEMPLATE} in {time.monotonic() - started:.0f} s")


async def _find(client: Any, name: str) -> Any:
    try:
        return await client.get_sandbox(name=name)
    except Exception as exc:
        if getattr(exc, "status_code", None) == 404:
            return None
        raise


def _pack(folder: Path) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name in ("agent-tools", "hosted-setup.sh"):
            tar.add(folder / name, arcname=name, filter=lambda i: None if "__pycache__" in i.name else i)
    return buf.getvalue()


if __name__ == "__main__":
    asyncio.run(build(Path(sys.argv[1] if len(sys.argv) > 1 else "/sandbox")))
