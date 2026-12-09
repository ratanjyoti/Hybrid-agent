"""Request and response models."""

from __future__ import annotations

from pydantic import BaseModel, Field


class TodoCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    tags: list[str] = Field(default_factory=list)


class TodoUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    done: bool | None = None
    tags: list[str] | None = None


class Todo(BaseModel):
    id: int
    title: str
    done: bool
    tags: list[str]


class TagCount(BaseModel):
    name: str
    todo_count: int
