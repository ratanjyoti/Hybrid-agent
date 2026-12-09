"""Application factory."""

from __future__ import annotations

import os
from dataclasses import dataclass

from fastapi import FastAPI

from .db import Database
from .routes import router


@dataclass(frozen=True)
class Settings:
    database_path: str = "todos.db"

    @classmethod
    def from_env(cls) -> Settings:
        return cls(database_path=os.environ.get("TODO_DB_PATH", cls.database_path))


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. Each app gets its own ``Database`` (``app.state.db``)."""
    settings = settings or Settings.from_env()
    db = Database(settings.database_path)
    db.init_schema()

    app = FastAPI(title="Todo API", version="0.1.0")
    app.state.settings = settings
    app.state.db = db
    app.include_router(router)
    return app
