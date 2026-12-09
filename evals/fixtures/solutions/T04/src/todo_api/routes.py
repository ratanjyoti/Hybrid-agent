"""HTTP endpoints."""

from __future__ import annotations

import secrets
import sqlite3
from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status

from . import repository
from .schemas import Todo, TodoCreate, TodoUpdate

router = APIRouter()


def get_conn(request: Request) -> Iterator[sqlite3.Connection]:
    conn = request.app.state.db.connect()
    try:
        yield conn
    finally:
        conn.close()


Conn = Annotated[sqlite3.Connection, Depends(get_conn)]


def require_api_key(
    request: Request, x_api_key: Annotated[str | None, Header()] = None
) -> None:
    """Write endpoints need the configured key in X-API-Key (no key configured: open)."""
    expected = request.app.state.settings.api_key
    if not expected:
        return
    if x_api_key is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing API key",
            headers={"WWW-Authenticate": "ApiKey"},
        )
    if not secrets.compare_digest(x_api_key.encode(), expected.encode()):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="invalid API key")


WriteAccess = [Depends(require_api_key)]


def _not_found(todo_id: int) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"todo {todo_id} not found")


@router.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/todos", response_model=list[Todo])
def list_todos(conn: Conn) -> list[dict[str, Any]]:
    return repository.list_todos(conn)


@router.post(
    "/todos", response_model=Todo, status_code=status.HTTP_201_CREATED, dependencies=WriteAccess
)
def create_todo(payload: TodoCreate, conn: Conn) -> dict[str, Any]:
    return repository.create_todo(conn, payload.title, payload.tags)


@router.get("/todos/{todo_id}", response_model=Todo)
def get_todo(todo_id: int, conn: Conn) -> dict[str, Any]:
    todo = repository.get_todo(conn, todo_id)
    if todo is None:
        raise _not_found(todo_id)
    return todo


@router.patch("/todos/{todo_id}", response_model=Todo, dependencies=WriteAccess)
def update_todo(todo_id: int, payload: TodoUpdate, conn: Conn) -> dict[str, Any]:
    todo = repository.update_todo(
        conn, todo_id, title=payload.title, done=payload.done, tags=payload.tags
    )
    if todo is None:
        raise _not_found(todo_id)
    return todo


@router.delete(
    "/todos/{todo_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=WriteAccess
)
def delete_todo(todo_id: int, conn: Conn) -> Response:
    if not repository.delete_todo(conn, todo_id):
        raise _not_found(todo_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
