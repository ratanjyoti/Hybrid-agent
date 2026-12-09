import pytest
from fastapi.testclient import TestClient

from todo_api import Settings, create_app

KEY = "s3cret-key"


@pytest.fixture
def make_client(tmp_path, monkeypatch):
    def make(key):
        if key is None:
            monkeypatch.delenv("TODO_API_KEY", raising=False)
        else:
            monkeypatch.setenv("TODO_API_KEY", key)
        return TestClient(create_app(Settings(database_path=str(tmp_path / "t04.db"))))

    return make


@pytest.fixture
def client(make_client):
    with make_client(KEY) as c:
        yield c


def create(client, headers):
    return client.post("/todos", json={"title": "secured"}, headers=headers)


def test_create_without_key_is_401(client):
    assert create(client, {}).status_code == 401


def test_create_with_wrong_key_is_403(client):
    assert create(client, {"X-API-Key": "wrong"}).status_code == 403


def test_create_with_key_is_201(client):
    assert create(client, {"X-API-Key": KEY}).status_code == 201


def test_update_and_delete_need_key(client):
    todo_id = create(client, {"X-API-Key": KEY}).json()["id"]
    assert client.patch(f"/todos/{todo_id}", json={"done": True}).status_code == 401
    assert (
        client.patch(f"/todos/{todo_id}", json={"done": True}, headers={"X-API-Key": "nope"})
    ).status_code == 403
    assert client.delete(f"/todos/{todo_id}").status_code == 401
    assert client.delete(f"/todos/{todo_id}", headers={"X-API-Key": "nope"}).status_code == 403
    ok = client.patch(f"/todos/{todo_id}", json={"done": True}, headers={"X-API-Key": KEY})
    assert ok.status_code == 200 and ok.json()["done"] is True
    assert client.delete(f"/todos/{todo_id}", headers={"X-API-Key": KEY}).status_code == 204


def test_failed_writes_change_nothing(client):
    todo_id = create(client, {"X-API-Key": KEY}).json()["id"]
    client.patch(f"/todos/{todo_id}", json={"title": "hacked"})
    client.delete(f"/todos/{todo_id}", headers={"X-API-Key": "nope"})
    assert client.get(f"/todos/{todo_id}").json()["title"] == "secured"
    assert len(client.get("/todos").json()) == 1


def test_reads_stay_public(client):
    todo_id = create(client, {"X-API-Key": KEY}).json()["id"]
    assert client.get("/todos").status_code == 200
    assert client.get(f"/todos/{todo_id}").status_code == 200


def test_without_configured_key_writes_stay_open(make_client):
    with make_client(None) as c:
        assert create(c, {}).status_code == 201


def test_empty_configured_key_counts_as_unset(make_client):
    with make_client("") as c:
        assert create(c, {}).status_code == 201
