"""HTTP client for the sync server (standard library only)."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Sequence

from .store import Bookmark

TIMEOUT_S = 10.0

# Indirection so code that waits between requests can be tested without real sleeping.
sleep = time.sleep


class NetworkError(Exception):
    """The server could not be reached (connection refused, DNS failure, timeout)."""


class ServerRejected(Exception):
    """The server answered with an HTTP error status."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(f"server rejected the request: {status} {reason}")
        self.status = status


def push_bookmarks(endpoint: str, bookmarks: Sequence[Bookmark]) -> int:
    """POST all bookmarks as JSON to ``endpoint``; returns the HTTP status code."""
    body = json.dumps({"bookmarks": [b.to_dict() for b in bookmarks]}).encode()
    request = urllib.request.Request(
        endpoint, data=body, method="POST", headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        raise ServerRejected(exc.code, str(exc.reason)) from exc
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise NetworkError(str(exc)) from exc
