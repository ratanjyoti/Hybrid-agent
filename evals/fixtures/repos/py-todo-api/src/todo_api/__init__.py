"""Todo API: a small FastAPI service backed by SQLite."""

from .main import Settings, create_app

__all__ = ["Settings", "create_app"]
