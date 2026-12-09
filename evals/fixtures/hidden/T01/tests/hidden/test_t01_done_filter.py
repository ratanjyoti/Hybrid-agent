import pytest
from fastapi.testclient import TestClient

from todo_api import Settings, create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Settings(database_path=str(tmp_path / "t01.db")))) as c:
        yield c


def seed(client):
    ids = [client.post("/todos", json={"title": t}).json()["id"] for t in ("a", "b", "c")]
    assert client.patch(f"/todos/{ids[1]}", json={"done": True}).status_code == 200
    return ids


def titles(response):
    assert response.status_code == 200, response.text
    return [t["title"] for t in response.json()]


def test_done_true_returns_only_completed(client):
    seed(client)
    assert titles(client.get("/todos", params={"done": "true"})) == ["b"]


def test_done_false_returns_only_open(client):
    seed(client)
    assert titles(client.get("/todos", params={"done": "false"})) == ["a", "c"]


def test_without_parameter_returns_all(client):
    seed(client)
    assert titles(client.get("/todos")) == ["a", "b", "c"]


def test_filter_on_empty_result(client):
    client.post("/todos", json={"title": "only open"})
    assert titles(client.get("/todos", params={"done": "true"})) == []


def test_filtered_items_keep_tags(client):
    todo = client.post("/todos", json={"title": "x", "tags": ["home"]}).json()
    client.patch(f"/todos/{todo['id']}", json={"done": True, "tags": ["home"]})
    assert client.get("/todos", params={"done": "true"}).json()[0]["tags"] == ["home"]


def test_invalid_value_is_rejected(client):
    assert client.get("/todos", params={"done": "maybe"}).status_code == 422
