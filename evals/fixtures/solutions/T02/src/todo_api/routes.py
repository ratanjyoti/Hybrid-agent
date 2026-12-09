"""HTTP endpoints."""

from __future__ import annotations

import base64
import binascii
import sqlite3
from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from . import repository
from .schemas import Todo, TodoCreate, TodoUpdate

router = APIRouter()

NEXT_CURSOR_HEADER = "X-Next-Cursor"
_CURSOR_PREFIX = "after:"


def _encode_cursor(last_id: int) -> str:
    return base64.urlsafe_b64encode(f"{_CURSOR_PREFIX}{last_id}".encode()).decode()


def _decode_cursor(cursor: str) -> int:
    try:
        text = base64.urlsafe_b64decode(cursor.encode()).decode()
        if not text.startswith(_CURSOR_PREFIX):
            raise ValueError(cursor)
        last_id = int(text.removeprefix(_CURSOR_PREFIX))
        if last_id < 0:
            raise ValueError(cursor)
    except (ValueError, binascii.Error, UnicodeDecodeError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid cursor")
    return last_id


def get_conn(request: Request) -> Iterator[sqlite3.Connection]:
    conn = request.app.state.db.connect()
    try:
        yield conn
    finally:
        conn.close()


Conn = Annotated[sqlite3.Connection, Depends(get_conn)]


def _not_found(todo_id: int) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"todo {todo_id} not found")


@router.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/todos", response_model=list[Todo])
def list_todos(
    conn: Conn,
    response: Response,
    limit: Annotated[int | None, Query(ge=1, le=100)] = None,
    cursor: str | None = None,
) -> list[dict[str, Any]]:
    after_id = 0 if cursor is None else _decode_cursor(cursor)
    if limit is None:
        return repository.list_todos(conn, after_id=after_id)
    todos = repository.list_todos(conn, after_id=after_id, limit=limit + 1)
    if len(todos) > limit:
        todos = todos[:limit]
        response.headers[NEXT_CURSOR_HEADER] = _encode_cursor(todos[-1]["id"])
    return todos


@router.post("/todos", response_model=Todo, status_code=status.HTTP_201_CREATED)
def create_todo(payload: TodoCreate, conn: Conn) -> dict[str, Any]:
    return repository.create_todo(conn, payload.title, payload.tags)


@router.get("/todos/{todo_id}", response_model=Todo)
def get_todo(todo_id: int, conn: Conn) -> dict[str, Any]:
    todo = repository.get_todo(conn, todo_id)
    if todo is None:
        raise _not_found(todo_id)
    return todo


@router.patch("/todos/{todo_id}", response_model=Todo)
def update_todo(todo_id: int, payload: TodoUpdate, conn: Conn) -> dict[str, Any]:
    todo = repository.update_todo(
        conn, todo_id, title=payload.title, done=payload.done, tags=payload.tags
    )
    if todo is None:
        raise _not_found(todo_id)
    return todo


@router.delete("/todos/{todo_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_todo(todo_id: int, conn: Conn) -> Response:
    if not repository.delete_todo(conn, todo_id):
        raise _not_found(todo_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
