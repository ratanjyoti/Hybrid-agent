"""SQLite access: schema, one connection per request and a log of executed statements."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import closing
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS todos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS todo_tags (
    todo_id INTEGER NOT NULL REFERENCES todos(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (todo_id, tag_id)
);

-- The primary key starts with todo_id; counting todos per tag needs tag_id first.
CREATE INDEX IF NOT EXISTS idx_todo_tags_tag_id ON todo_tags (tag_id);
"""


class Database:
    """Opens connections to one SQLite file and records every SQL statement they execute.

    ``statements`` is useful in tests, for example to check how many queries an endpoint runs:
    clear it, call the endpoint, then count the entries that start with ``SELECT``.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self.statements: list[str] = []
        self._lock = threading.Lock()

    def _trace(self, statement: str) -> None:
        with self._lock:
            self.statements.append(statement)

    def connect(self) -> sqlite3.Connection:
        # FastAPI may run a dependency and its endpoint in different worker threads.
        conn = sqlite3.connect(self.path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.set_trace_callback(self._trace)
        return conn

    def init_schema(self) -> None:
        with closing(self.connect()) as conn:
            conn.executescript(SCHEMA)
            conn.commit()

    def count_statements(self, prefix: str = "SELECT") -> int:
        """Number of recorded statements that start with ``prefix`` (case-insensitive)."""
        prefix = prefix.upper()
        with self._lock:
            return sum(1 for s in self.statements if s.lstrip().upper().startswith(prefix))
