"""Command-line interface: ``bookmarks --help``."""

import json
from pathlib import Path
from typing import Annotated

import typer

from . import client
from .store import Bookmark, Store

app = typer.Typer(help="Keep bookmarks in a JSON file and sync them to a server.", no_args_is_help=True)


@app.callback()
def main(
    ctx: typer.Context,
    store: Annotated[
        Path, typer.Option("--store", envvar="BOOKMARKS_FILE", help="JSON file with the bookmarks.")
    ] = Path("bookmarks.json"),
) -> None:
    ctx.obj = Store(store)


def _store(ctx: typer.Context) -> Store:
    return ctx.obj


@app.command()
def add(
    ctx: typer.Context,
    url: str,
    title: Annotated[str, typer.Option("--title", help="Display title.")] = "",
    tag: Annotated[list[str] | None, typer.Option("--tag", "-t", help="Tag (repeatable).")] = None,
) -> None:
    """Add a bookmark."""
    if not url.startswith(("http://", "https://")):
        raise typer.BadParameter("URL must start with http:// or https://", param_hint="URL")
    bookmark = _store(ctx).add(url, title, tag)
    typer.echo(f"Added #{bookmark.id}: {bookmark.url}")


@app.command("list")
def list_bookmarks(
    ctx: typer.Context,
    tag: Annotated[str | None, typer.Option("--tag", "-t", help="Only bookmarks with this tag.")] = None,
) -> None:
    """List bookmarks."""
    for b in _store(ctx).load():
        if tag is None or tag in b.tags:
            tags = f" [{', '.join(b.tags)}]" if b.tags else ""
            typer.echo(f"{b.id:>3}  {b.title or b.url}  <{b.url}>{tags}")


@app.command()
def remove(ctx: typer.Context, bookmark_id: int) -> None:
    """Remove a bookmark by id."""
    if not _store(ctx).remove(bookmark_id):
        typer.echo(f"error: no bookmark with id {bookmark_id}", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"Removed #{bookmark_id}")


@app.command()
def export(ctx: typer.Context) -> None:
    """Print all bookmarks as JSON."""
    data = [b.to_dict() for b in _store(ctx).load()]
    typer.echo(json.dumps(data, indent=2, ensure_ascii=False))


SYNC_ATTEMPTS = 3
SYNC_BASE_DELAY_S = 1.0


def _push_with_retry(endpoint: str, bookmarks: list[Bookmark]) -> None:
    """Push, retrying network errors with exponential backoff (1 s, 2 s, ...). Other errors propagate."""
    for attempt in range(1, SYNC_ATTEMPTS + 1):
        try:
            client.push_bookmarks(endpoint, bookmarks)
            return
        except client.NetworkError:
            if attempt == SYNC_ATTEMPTS:
                raise
            client.sleep(SYNC_BASE_DELAY_S * 2 ** (attempt - 1))


@app.command()
def sync(
    ctx: typer.Context,
    endpoint: Annotated[
        str, typer.Option("--endpoint", envvar="BOOKMARKS_ENDPOINT", help="Sync server URL.")
    ],
) -> None:
    """Upload all bookmarks to the sync server."""
    bookmarks = _store(ctx).load()
    try:
        _push_with_retry(endpoint, bookmarks)
    except client.NetworkError as exc:
        typer.echo(f"sync failed after {SYNC_ATTEMPTS} attempts: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    except client.ServerRejected as exc:
        typer.echo(f"sync failed: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Synced {len(bookmarks)} bookmarks to {endpoint}")
