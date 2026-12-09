# todo-api

A small todo list API: FastAPI with SQLite through the standard `sqlite3` module.

## Run

```
pip install -e .[dev] uvicorn
TODO_DB_PATH=todos.db uvicorn --factory todo_api.main:create_app
```

## Endpoints

| Method | Path | Body | Result |
| --- | --- | --- | --- |
| GET | `/healthz` | | `{"status": "ok"}` |
| GET | `/todos` | | array of todos, ordered by id |
| POST | `/todos` | `{"title": str, "tags": [str]}` | 201 + todo |
| GET | `/todos/{id}` | | todo or 404 |
| PATCH | `/todos/{id}` | any of `title`, `done`, `tags` | todo or 404 |
| DELETE | `/todos/{id}` | | 204 or 404 |

A todo is `{"id": int, "title": str, "done": bool, "tags": [str]}`; tags are trimmed, de-duplicated and sorted.

## Layout

- `src/todo_api/main.py`: `Settings` and the `create_app(settings)` factory.
- `src/todo_api/db.py`: schema and `Database` (one connection per request).
- `src/todo_api/repository.py`: SQL, returns plain dicts.
- `src/todo_api/routes.py`: endpoints.

## Tests

```
pytest -q
```

Each test gets its own app and SQLite file (`tests/conftest.py`), so nothing leaks between tests.

**Counting SQL queries.** Every connection registers a `sqlite3` trace callback, so `app.state.db.statements`
lists every SQL statement the app executed. To check how many queries an endpoint runs:

```python
app.state.db.statements.clear()
client.get("/todos")
assert app.state.db.count_statements("SELECT") <= 2
```
