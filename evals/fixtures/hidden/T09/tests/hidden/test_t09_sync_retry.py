import time

import pytest
from typer.testing import CliRunner

from bookmarks import client
from bookmarks.cli import app

ENDPOINT = "https://sync.example.test"


@pytest.fixture
def delays(monkeypatch):
    recorded = []
    monkeypatch.setattr(client, "sleep", recorded.append)
    # Safety net: never really sleep in these tests.
    monkeypatch.setattr(time, "sleep", recorded.append)
    return recorded


@pytest.fixture
def run(tmp_path):
    runner = CliRunner()
    store = tmp_path / "t09.json"
    runner.invoke(app, ["--store", str(store), "add", "https://a.example"])

    def invoke(*args):
        return runner.invoke(app, ["--store", str(store), *args])

    return invoke


def fake_push(monkeypatch, outcomes):
    """Each call takes the next outcome: an exception instance is raised, anything else is returned."""
    calls = []

    def push(endpoint, bookmarks):
        calls.append(endpoint)
        outcome = outcomes[min(len(calls), len(outcomes)) - 1]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(client, "push_bookmarks", push)
    return calls


def test_succeeds_after_two_network_errors(run, monkeypatch, delays):
    calls = fake_push(
        monkeypatch, [client.NetworkError("refused"), client.NetworkError("timeout"), 200]
    )
    result = run("sync", "--endpoint", ENDPOINT)
    assert result.exit_code == 0, result.output
    assert len(calls) == 3
    assert delays == [1, 2]
    assert f"Synced 1 bookmarks to {ENDPOINT}" in result.stdout


def test_succeeds_after_one_network_error(run, monkeypatch, delays):
    calls = fake_push(monkeypatch, [client.NetworkError("refused"), 200])
    result = run("sync", "--endpoint", ENDPOINT)
    assert result.exit_code == 0, result.output
    assert len(calls) == 2
    assert delays == [1]


def test_gives_up_after_three_attempts(run, monkeypatch, delays):
    calls = fake_push(monkeypatch, [client.NetworkError("unreachable")])
    result = run("sync", "--endpoint", ENDPOINT)
    assert result.exit_code == 1
    assert len(calls) == 3
    assert delays == [1, 2]
    assert "sync failed" in result.output


def test_no_retry_when_first_attempt_succeeds(run, monkeypatch, delays):
    calls = fake_push(monkeypatch, [200])
    assert run("sync", "--endpoint", ENDPOINT).exit_code == 0
    assert len(calls) == 1
    assert delays == []


def test_server_rejection_is_not_retried(run, monkeypatch, delays):
    calls = fake_push(monkeypatch, [client.ServerRejected(400, "Bad Request")])
    result = run("sync", "--endpoint", ENDPOINT)
    assert result.exit_code == 1
    assert len(calls) == 1
    assert delays == []
    assert "sync failed" in result.output
