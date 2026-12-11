"""Push a session's branch to a remote (ADR 0020), against the real sandbox.

The API accepts only https remotes, so the push itself is driven through the worker op with a bare repository inside
the project volume as the remote; the API's own checks are tested over HTTP.
"""

from __future__ import annotations

import pytest

from app.core.redis import get_redis, push_token_key
from app.rpc import RpcError
from app.sandbox import session_ops
from app.sandbox.workspace import Workspace
from tests.integration.test_session_flow import Stack, create_session, is_status, read_sse

REMOTE = "/workspace/.test-remote.git"


async def _sh(stack: Stack, script: str) -> str:
    ws = Workspace(stack.manager, stack.project_id)
    c = await ws._import_container(network="none")
    try:
        res = await stack.manager.sh(c, script, workdir="/workspace", check=False)
        return res.stdout.strip()
    finally:
        await ws.close_import_container()


async def test_push_commits_and_pushes_the_session_branch(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:turn_build] add(2, 3) returns -1, fix it")
    await read_sse(stack.http, sid, is_status("idle"))
    await _sh(stack, f"rm -rf {REMOTE} && git init -q --bare {REMOTE}")

    # A token handed over by the API is read once by the worker (here: unused, the remote is a local path).
    await get_redis().set(push_token_key(sid), "test-token-value", ex=60)
    out = await session_ops.op_push(
        {
            "session_id": sid,
            "url": REMOTE,
            "branch": "agent/test-push",
            "message": "Fix add",
            "has_token": True,
        }
    )
    assert out["branch"] == "agent/test-push" and len(out["commit"]) == 40
    assert await get_redis().get(push_token_key(sid)) is None
    remote_head = await _sh(stack, f"git -C {REMOTE} rev-parse refs/heads/agent/test-push")
    assert remote_head == out["commit"]
    changed = await _sh(stack, f"git -C {REMOTE} show --name-only --format= refs/heads/agent/test-push~0")
    assert changed  # the session's work is in the pushed branch

    # Pushing again with nothing new is fine.
    again = await session_ops.op_push({"session_id": sid, "url": REMOTE, "branch": "agent/test-push"})
    assert again["commit"] == out["commit"]

    # Someone else's commit on that branch: the push is refused, not forced.
    await _sh(
        stack,
        f"rm -rf /tmp/other && git clone -q {REMOTE} /tmp/other -b agent/test-push && cd /tmp/other && "
        "git -c user.email=o@example.com -c user.name=o commit -q --allow-empty -m other && git push -q origin HEAD",
    )
    with pytest.raises(RpcError) as err:
        await session_ops.op_push({"session_id": sid, "url": REMOTE, "branch": "agent/test-push"})
    assert err.value.code == "push_failed"
    assert "already exists" in err.value.message

    # A token that expired before the worker read it.
    with pytest.raises(RpcError) as err:
        await session_ops.op_push({"session_id": sid, "url": REMOTE, "branch": "agent/x", "has_token": True})
    assert err.value.code == "token_expired"
    await _sh(stack, f"rm -rf {REMOTE}")


async def test_push_api_checks_url_and_branch(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:turn_build] add(2, 3) returns -1, fix it")
    await read_sse(stack.http, sid, is_status("idle"))
    url = f"/api/v1/sessions/{sid}/push"
    # The project was uploaded as a zip: no repository URL to fall back on.
    r = await stack.http.post(url, json={})
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_repo_url"
    for bad in (
        "http://github.com/o/r.git",
        "git@github.com:o/r.git",
        "file:///workspace/x",
        "https://github.com/o/r?x=1",
    ):
        r = await stack.http.post(url, json={"repo_url": bad})
        assert r.status_code == 400 and r.json()["error"]["code"] == "bad_repo_url", bad
    r = await stack.http.post(url, json={"repo_url": "https://user:s3cretZq9@github.com/o/r.git"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "token_in_url"
    assert "s3cretZq9" not in r.text
    for bad in ("-x", "a..b", "a//b", "a/", "x.lock", "a b", "a/.b", "é"):
        r = await stack.http.post(url, json={"repo_url": "https://github.com/o/r.git", "branch": bad})
        assert r.status_code == 400 and r.json()["error"]["code"] == "bad_branch", bad
