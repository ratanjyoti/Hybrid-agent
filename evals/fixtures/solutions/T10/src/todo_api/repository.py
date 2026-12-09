"""Data access functions. Each takes an open connection and returns plain dicts."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from typing import Any

Row = dict[str, Any]


def normalize_tags(tags: Iterable[str]) -> list[str]:
    """Strip, drop empty names, de-duplicate and sort."""
    return sorted({t.strip() for t in tags if t.strip()})


def _tags_for(conn: sqlite3.Connection, todo_ids: Sequence[int]) -> dict[int, list[str]]:
    result: dict[int, list[str]] = {todo_id: [] for todo_id in todo_ids}
    if not todo_ids:
        return result
    placeholders = ",".join("?" for _ in todo_ids)
    rows = conn.execute(
        f"""
        SELECT tt.todo_id, t.name
        FROM todo_tags tt JOIN tags t ON t.id = tt.tag_id
        WHERE tt.todo_id IN ({placeholders})
        ORDER BY t.name
        """,
        list(todo_ids),
    )
    for row in rows:
        result[row["todo_id"]].append(row["name"])
    return result


def _with_tags(conn: sqlite3.Connection, rows: list[sqlite3.Row]) -> list[Row]:
    tags = _tags_for(conn, [r["id"] for r in rows])
    return [
        {"id": r["id"], "title": r["title"], "done": bool(r["done"]), "tags": tags[r["id"]]}
        for r in rows
    ]


def list_todos(conn: sqlite3.Connection) -> list[Row]:
    rows = conn.execute("SELECT id, title, done FROM todos ORDER BY id").fetchall()
    return _with_tags(conn, rows)


def get_todo(conn: sqlite3.Connection, todo_id: int) -> Row | None:
    row = conn.execute("SELECT id, title, done FROM todos WHERE id = ?", (todo_id,)).fetchone()
    if row is None:
        return None
    return _with_tags(conn, [row])[0]


def replace_tags(conn: sqlite3.Connection, todo_id: int, tags: Iterable[str]) -> None:
    conn.execute("DELETE FROM todo_tags WHERE todo_id = ?", (todo_id,))
    for name in normalize_tags(tags):
        conn.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (name,))
        conn.execute(
            "INSERT INTO todo_tags (todo_id, tag_id) SELECT ?, id FROM tags WHERE name = ?",
            (todo_id, name),
        )


def create_todo(conn: sqlite3.Connection, title: str, tags: Iterable[str] = ()) -> Row:
    with conn:
        cur = conn.execute("INSERT INTO todos (title) VALUES (?)", (title,))
        todo_id = int(cur.lastrowid or 0)
        replace_tags(conn, todo_id, tags)
    todo = get_todo(conn, todo_id)
    assert todo is not None
    return todo


def update_todo(
    conn: sqlite3.Connection,
    todo_id: int,
    *,
    title: str | None = None,
    done: bool | None = None,
    tags: list[str] | None = None,
) -> Row | None:
    if get_todo(conn, todo_id) is None:
        return None
    changes: dict[str, Any] = {}
    if title is not None:
        changes["title"] = title
    if done is not None:
        changes["done"] = int(done)
    with conn:
        if changes:
            assignments = ", ".join(f"{column} = ?" for column in changes)
            conn.execute(
                f"UPDATE todos SET {assignments} WHERE id = ?", [*changes.values(), todo_id]
            )
        replace_tags(conn, todo_id, tags or [])
    return get_todo(conn, todo_id)


def delete_todo(conn: sqlite3.Connection, todo_id: int) -> bool:
    with conn:
        cur = conn.execute("DELETE FROM todos WHERE id = ?", (todo_id,))
    return cur.rowcount > 0


def tag_counts(conn: sqlite3.Connection) -> list[Row]:
    """Every tag with the number of todos that use it, in one query (unused tags count 0)."""
    rows = conn.execute(
        """
        SELECT t.name, COUNT(tt.todo_id) AS todo_count
        FROM tags t LEFT JOIN todo_tags tt ON tt.tag_id = t.id
        GROUP BY t.id, t.name
        ORDER BY t.name
        """
    ).fetchall()
    return [{"name": r["name"], "todo_count": r["todo_count"]} for r in rows]
