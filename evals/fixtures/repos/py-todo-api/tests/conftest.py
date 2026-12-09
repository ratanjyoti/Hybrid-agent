from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from todo_api import Settings, create_app


@pytest.fixture
def app(tmp_path) -> FastAPI:
    # A fresh SQLite file per test: nothing leaks between tests.
    return create_app(Settings(database_path=str(tmp_path / "todos.db")))


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c
