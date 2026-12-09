import sqlite3

import pytest
from fastapi.testclient import TestClient

from todo_api import Settings, create_app


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "t10.db")


@pytest.fixture
def app(db_path):
    return create_app(Settings(database_path=db_path))


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


def add(client, title, tags):
    response = client.post("/todos", json={"title": title, "tags": tags})
    assert response.status_code == 201
    return response.json()


def test_empty(client):
    response = client.get("/tags")
    assert response.status_code == 200
    assert response.json() == []


def test_counts_sorted_by_name(client):
    add(client, "a", ["work", "urgent"])
    add(client, "b", ["work"])
    add(client, "c", ["home"])
    add(client, "d", [])
    assert client.get("/tags").json() == [
        {"name": "home", "todo_count": 1},
        {"name": "urgent", "todo_count": 1},
        {"name": "work", "todo_count": 2},
    ]


def test_unused_tags_have_zero_count(client):
    todo = add(client, "a", ["old"])
    add(client, "b", ["new"])
    client.delete(f"/todos/{todo['id']}")
    assert client.get("/tags").json() == [
        {"name": "new", "todo_count": 1},
        {"name": "old", "todo_count": 0},
    ]


def test_counts_follow_updates(client):
    todo = add(client, "a", ["x"])
    client.patch(f"/todos/{todo['id']}", json={"tags": ["y"]})
    assert client.get("/tags").json() == [
        {"name": "x", "todo_count": 0},
        {"name": "y", "todo_count": 1},
    ]


def selects_for_tags(app, client):
    app.state.db.statements.clear()
    response = client.get("/tags")
    assert response.status_code == 200
    return app.state.db.count_statements("SELECT")


def test_constant_number_of_queries(app, client):
    for i in range(3):
        add(client, f"todo {i}", [f"tag{i}", "shared"])
    few = selects_for_tags(app, client)
    for i in range(3, 15):
        add(client, f"todo {i}", [f"tag{i}", "shared"])
    many = selects_for_tags(app, client)
    assert len(client.get("/tags").json()) == 16
    assert 1 <= many <= 2
    assert many == few


def test_index_on_todo_tags_tag_id(app, db_path):
    conn = sqlite3.connect(db_path)
    try:
        leading = [
            conn.execute(f"PRAGMA index_info('{row[1]}')").fetchone()[2]
            for row in conn.execute("PRAGMA index_list('todo_tags')").fetchall()
        ]
    finally:
        conn.close()
    assert "tag_id" in leading
