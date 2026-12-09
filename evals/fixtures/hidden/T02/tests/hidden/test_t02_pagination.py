import pytest
from fastapi.testclient import TestClient

from todo_api import Settings, create_app

HEADER = "X-Next-Cursor"


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Settings(database_path=str(tmp_path / "t02.db")))) as c:
        yield c


def seed(client, n):
    return [client.post("/todos", json={"title": f"todo {i}"}).json()["id"] for i in range(n)]


def page(client, **params):
    response = client.get("/todos", params=params)
    assert response.status_code == 200, response.text
    return [t["id"] for t in response.json()], response.headers.get(HEADER)


def test_walks_all_pages_in_stable_order(client):
    ids = seed(client, 5)
    first, cursor = page(client, limit=2)
    assert first == ids[0:2] and cursor
    second, cursor = page(client, limit=2, cursor=cursor)
    assert second == ids[2:4] and cursor
    last, cursor = page(client, limit=2, cursor=cursor)
    assert last == ids[4:5]
    assert cursor is None


def test_exact_multiple_has_no_header_on_last_page(client):
    ids = seed(client, 4)
    first, cursor = page(client, limit=2)
    second, cursor = page(client, limit=2, cursor=cursor)
    assert first + second == ids
    assert cursor is None


def test_limit_larger_than_total(client):
    ids = seed(client, 3)
    items, cursor = page(client, limit=10)
    assert items == ids and cursor is None


def test_empty_list(client):
    items, cursor = page(client, limit=5)
    assert items == [] and cursor is None


def test_without_limit_returns_everything(client):
    ids = seed(client, 3)
    items, cursor = page(client)
    assert items == ids and cursor is None


def test_order_is_stable_when_items_are_deleted_between_pages(client):
    ids = seed(client, 5)
    first, cursor = page(client, limit=2)
    client.delete(f"/todos/{ids[2]}")
    rest, cursor2 = page(client, limit=10, cursor=cursor)
    assert first == ids[:2]
    assert rest == ids[3:]
    assert cursor2 is None


@pytest.mark.parametrize("limit", [0, 101, -1])
def test_limit_out_of_range(client, limit):
    assert client.get("/todos", params={"limit": limit}).status_code == 422


def test_invalid_cursor(client):
    seed(client, 2)
    assert client.get("/todos", params={"limit": 1, "cursor": "not-a-cursor"}).status_code == 400
