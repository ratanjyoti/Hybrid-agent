import pytest
from fastapi.testclient import TestClient

from todo_api import Settings, create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Settings(database_path=str(tmp_path / "t03.db")))) as c:
        yield c


@pytest.fixture
def todo(client):
    return client.post("/todos", json={"title": "Plan trip", "tags": ["travel", "family"]}).json()


def test_marking_done_keeps_tags(client, todo):
    response = client.patch(f"/todos/{todo['id']}", json={"done": True})
    assert response.status_code == 200
    assert response.json()["tags"] == ["family", "travel"]
    assert client.get(f"/todos/{todo['id']}").json()["tags"] == ["family", "travel"]


def test_renaming_keeps_tags(client, todo):
    client.patch(f"/todos/{todo['id']}", json={"title": "Plan holiday"})
    assert client.get(f"/todos/{todo['id']}").json() == {
        "id": todo["id"],
        "title": "Plan holiday",
        "done": False,
        "tags": ["family", "travel"],
    }


def test_explicit_tags_still_replace(client, todo):
    client.patch(f"/todos/{todo['id']}", json={"tags": ["work"]})
    assert client.get(f"/todos/{todo['id']}").json()["tags"] == ["work"]


def test_explicit_empty_list_clears_tags(client, todo):
    client.patch(f"/todos/{todo['id']}", json={"tags": []})
    assert client.get(f"/todos/{todo['id']}").json()["tags"] == []


def test_other_todos_are_not_affected(client, todo):
    other = client.post("/todos", json={"title": "Other", "tags": ["travel"]}).json()
    client.patch(f"/todos/{todo['id']}", json={"done": True})
    assert client.get(f"/todos/{other['id']}").json()["tags"] == ["travel"]
