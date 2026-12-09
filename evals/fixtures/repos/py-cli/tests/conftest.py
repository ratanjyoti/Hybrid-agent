import pytest
from typer.testing import CliRunner

from bookmarks.cli import app


@pytest.fixture
def store_path(tmp_path):
    return tmp_path / "bookmarks.json"


@pytest.fixture
def run(store_path):
    """Runs the CLI against a fresh store file: run("add", "https://...")."""
    runner = CliRunner()

    def invoke(*args: str):
        return runner.invoke(app, ["--store", str(store_path), *args])

    return invoke
