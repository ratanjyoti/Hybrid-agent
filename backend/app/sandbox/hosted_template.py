"""Build the sandbox image at E2B (ADR 0048): once, and again after a change in sandbox/.

    docker compose run --rm --no-deps -e E2B_API_KEY=... -v ./sandbox:/sandbox:ro worker \\
        python -m app.sandbox.hosted_template /sandbox
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from app.core.settings import get_settings

CPUS = 2
MEMORY_MB = 2048


async def build(folder: Path) -> None:
    from e2b import AsyncTemplate

    settings = get_settings()
    if not settings.E2B_API_KEY:
        raise SystemExit("Set E2B_API_KEY")
    template = AsyncTemplate(file_context_path=str(folder)).from_dockerfile(str(folder / "e2b.Dockerfile"))
    info = await AsyncTemplate.build(
        template,
        settings.E2B_TEMPLATE,
        cpu_count=CPUS,
        memory_mb=MEMORY_MB,
        on_build_logs=lambda entry: print(getattr(entry, "message", entry), flush=True),
        api_key=settings.E2B_API_KEY,
    )
    print(f"Built {settings.E2B_TEMPLATE} ({info.template_id})")


if __name__ == "__main__":
    asyncio.run(build(Path(sys.argv[1] if len(sys.argv) > 1 else "/sandbox")))
