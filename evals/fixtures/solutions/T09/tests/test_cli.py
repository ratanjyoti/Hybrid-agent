import json

from bookmarks import client


def test_add_and_list(run):
    assert run("add", "https://python.org", "--title", "Python", "--tag", "lang").exit_code == 0
    run("add", "https://example.com")
    result = run("list")
    assert result.exit_code == 0
    lines = result.stdout.splitlines()
    assert lines[0].split() == ["1", "Python", "<https://python.org>", "[lang]"]
    assert "https://example.com" in lines[1]


def test_list_filters_by_tag(run):
    run("add", "https://a.example", "--tag", "x")
    run("add", "https://b.example", "--tag", "y")
    result = run("list", "--tag", "y")
    assert "b.example" in result.stdout and "a.example" not in result.stdout


def test_add_rejects_non_http_urls(run):
    result = run("add", "ftp://example.com")
    assert result.exit_code == 2


def test_remove(run):
    run("add", "https://a.example")
    assert run("remove", "1").exit_code == 0
    missing = run("remove", "1")
    assert missing.exit_code == 1
    assert "no bookmark with id 1" in missing.output


def test_export_prints_json(run):
    run("add", "https://a.example", "--title", 'Say "hi"', "--tag", "b", "--tag", "a")
    result = run("export")
    assert result.exit_code == 0
    assert json.loads(result.stdout) == [
        {"id": 1, "url": "https://a.example", "title": 'Say "hi"', "tags": ["a", "b"]}
    ]


def test_sync_success(run, monkeypatch):
    calls = []
    monkeypatch.setattr(client, "push_bookmarks", lambda endpoint, items: calls.append(endpoint))
    run("add", "https://a.example")
    result = run("sync", "--endpoint", "https://sync.example.test")
    assert result.exit_code == 0
    assert calls == ["https://sync.example.test"]
    assert "Synced 1 bookmarks to https://sync.example.test" in result.stdout


def test_sync_reports_network_errors(run, monkeypatch):
    delays = []
    monkeypatch.setattr(client, "sleep", delays.append)

    def fail(endpoint, items):
        raise client.NetworkError("connection refused")

    monkeypatch.setattr(client, "push_bookmarks", fail)
    result = run("sync", "--endpoint", "https://sync.example.test")
    assert result.exit_code == 1
    assert "sync failed" in result.output
    assert "connection refused" in result.output
    assert delays == [1, 2]
