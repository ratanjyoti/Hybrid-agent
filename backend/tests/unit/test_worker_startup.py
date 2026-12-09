"""Worker start-up: the upload folder is handed to the api's user (zip imports failed with a permission error when the
ca_uploads volume had been created owned by root)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.workers.startup import APP_UID, ensure_upload_dir


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0, reason="needs root, like the worker")
def test_root_owned_upload_dir_is_handed_to_the_api_user(tmp_path: Path) -> None:
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    os.chown(uploads, 0, 0)
    assert ensure_upload_dir(uploads) is True
    assert uploads.stat().st_uid == APP_UID and uploads.stat().st_gid == APP_UID
    assert ensure_upload_dir(uploads) is False  # already right: nothing to do
    created = tmp_path / "new" / "uploads"
    assert ensure_upload_dir(created) is True and created.is_dir()


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="checks the non-root path")
def test_non_root_does_nothing(tmp_path: Path) -> None:
    assert ensure_upload_dir(tmp_path) is False
