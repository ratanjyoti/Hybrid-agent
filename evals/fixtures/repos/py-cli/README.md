# bookmarks-cli

A small command-line bookmark manager built with [Typer](https://typer.tiangolo.com/). Bookmarks live in a JSON
file (`--store PATH` or `BOOKMARKS_FILE`, default `bookmarks.json`).

```
pip install -e .[dev]
bookmarks add https://python.org --title Python --tag lang
bookmarks list [--tag lang]
bookmarks remove 1
bookmarks export                 # JSON on stdout
bookmarks sync --endpoint URL    # or BOOKMARKS_ENDPOINT
```

## Layout

- `src/bookmarks/cli.py`: the Typer app (`bookmarks.cli:app`).
- `src/bookmarks/store.py`: `Bookmark` and the JSON file `Store`.
- `src/bookmarks/client.py`: the sync client. `push_bookmarks()` raises `NetworkError` when the server cannot be
  reached and `ServerRejected` for HTTP error statuses. `client.sleep` is the function to use for waiting, so tests
  can replace it.

## Tests

```
pytest -q
```

Tests use Typer's `CliRunner` with a temporary store file and replace `client.push_bookmarks` with
`monkeypatch`, so they never touch the network.
