import csv
import io
import json

import pytest
from typer.testing import CliRunner

from bookmarks.cli import app


@pytest.fixture
def run(tmp_path):
    runner = CliRunner()
    store = tmp_path / "t08.json"

    def invoke(*args):
        return runner.invoke(app, ["--store", str(store), *args])

    return invoke


@pytest.fixture
def seeded(run):
    assert run("add", "https://example.com/a?x=1,2", "--title", 'Say "hi", world',
               "--tag", "b", "--tag", "a").exit_code == 0
    assert run("add", "https://example.org", "--title", "Multi\nline").exit_code == 0
    assert run("add", "https://example.net/café", "--title", "Plain").exit_code == 0
    return run


def test_csv_exact_output(seeded):
    result = seeded("export", "--format", "csv")
    assert result.exit_code == 0, result.output
    assert result.stdout == (
        "id,url,title,tags\n"
        '1,"https://example.com/a?x=1,2","Say ""hi"", world",a;b\n'
        '2,https://example.org,"Multi\nline",\n'
        "3,https://example.net/café,Plain,\n"
    )


def test_csv_round_trips(seeded):
    rows = list(csv.reader(io.StringIO(seeded("export", "--format", "csv").stdout)))
    assert rows == [
        ["id", "url", "title", "tags"],
        ["1", "https://example.com/a?x=1,2", 'Say "hi", world', "a;b"],
        ["2", "https://example.org", "Multi\nline", ""],
        ["3", "https://example.net/café", "Plain", ""],
    ]


def test_csv_of_empty_store_has_only_header(run):
    result = run("export", "--format", "csv")
    assert result.exit_code == 0
    assert result.stdout == "id,url,title,tags\n"


def test_json_is_default_and_unchanged(seeded):
    default = seeded("export")
    explicit = seeded("export", "--format", "json")
    assert default.exit_code == 0 and explicit.exit_code == 0
    assert explicit.stdout == default.stdout
    data = json.loads(explicit.stdout)
    assert data[0] == {
        "id": 1,
        "url": "https://example.com/a?x=1,2",
        "title": 'Say "hi", world',
        "tags": ["a", "b"],
    }
    assert data[1]["title"] == "Multi\nline"


def test_unknown_format_fails(seeded):
    result = seeded("export", "--format", "xml")
    assert result.exit_code != 0
