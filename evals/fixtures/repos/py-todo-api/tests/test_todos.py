def make(client, title="Buy milk", tags=None):
    body = {"title": title}
    if tags is not None:
        body["tags"] = tags
    response = client.post("/todos", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_healthz(client):
    assert client.get("/healthz").json() == {"status": "ok"}


def test_list_is_empty_at_start(client):
    response = client.get("/todos")
    assert response.status_code == 200
    assert response.json() == []


def test_create_returns_todo(client):
    todo = make(client, "Write report", ["work", "urgent"])
    assert todo == {"id": 1, "title": "Write report", "done": False, "tags": ["urgent", "work"]}


def test_tags_are_trimmed_and_deduplicated(client):
    todo = make(client, "Tidy", [" home ", "home", ""])
    assert todo["tags"] == ["home"]


def test_create_rejects_empty_title(client):
    assert client.post("/todos", json={"title": ""}).status_code == 422


def test_list_returns_todos_in_creation_order(client):
    make(client, "first", ["a"])
    make(client, "second")
    titles = [t["title"] for t in client.get("/todos").json()]
    assert titles == ["first", "second"]


def test_get_one_and_missing(client):
    todo = make(client)
    assert client.get(f"/todos/{todo['id']}").json() == todo
    assert client.get("/todos/999").status_code == 404


def test_update_title_and_done(client):
    todo = make(client, "Old title")
    response = client.patch(f"/todos/{todo['id']}", json={"title": "New title", "done": True})
    assert response.status_code == 200
    assert response.json()["title"] == "New title"
    assert response.json()["done"] is True


def test_update_replaces_tags(client):
    todo = make(client, "Plan trip", ["travel"])
    response = client.patch(f"/todos/{todo['id']}", json={"tags": ["family", "travel"]})
    assert response.json()["tags"] == ["family", "travel"]


def test_update_missing_returns_404(client):
    assert client.patch("/todos/42", json={"done": True}).status_code == 404


def test_delete(client):
    todo = make(client)
    assert client.delete(f"/todos/{todo['id']}").status_code == 204
    assert client.get(f"/todos/{todo['id']}").status_code == 404
    assert client.delete(f"/todos/{todo['id']}").status_code == 404


def test_statement_log_records_queries(app, client):
    make(client)
    app.state.db.statements.clear()
    client.get("/todos")
    assert app.state.db.count_statements("SELECT") >= 1
