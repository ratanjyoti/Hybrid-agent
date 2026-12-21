"""Update the database, then serve the API, in one process (deploy/render/start.sh, ADR 0048).

On the free server's tenth of a CPU, starting Python for `alembic upgrade head` and again for the API takes twice as
long, and visitors wait for it each time the sleeping site wakes up."""

from __future__ import annotations

from pathlib import Path

import uvicorn
from alembic.config import Config

from alembic import command

BACKEND_DIR = Path(__file__).resolve().parents[1]


def migrate() -> None:
    config = Config()  # not alembic.ini: its logging section would silence the loggers the API uses
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    command.upgrade(config, "head")


def main() -> None:
    migrate()
    # Only Caddy, on this machine, connects to it, so its X-Forwarded-For can be trusted. An open page holds a connection
    # for its live events; without the shutdown limit it would keep a stopping server from telling its running sessions
    # to pause.
    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",
        port=8000,
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1",
        access_log=False,
        timeout_graceful_shutdown=5,
    )


if __name__ == "__main__":
    main()
