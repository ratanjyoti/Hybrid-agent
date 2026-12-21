"""For the worker, when it runs on another machine than the API (ADR 0047): it has no shared upload folder."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, Path
from fastapi.responses import FileResponse

from app.api.deps import SettingsDep
from app.core.errors import AppError, not_found
from app.core.security import upload_token_valid

router = APIRouter(prefix="/internal", tags=["internal"], include_in_schema=False)


@router.get("/uploads/{project_id}")
def get_upload(
    project_id: Annotated[str, Path(pattern=r"^[0-9A-Z]{26}$")],
    settings: SettingsDep,
    authorization: Annotated[str, Header()] = "",
) -> FileResponse:
    """The zip uploaded for a project. The token is signed with APP_SECRET_KEY, which only the API and worker have."""
    if not upload_token_valid(settings, authorization.removeprefix("Bearer "), project_id):
        raise AppError(401, "unauthorized", "This address is for the worker")
    path = settings.UPLOAD_DIR / f"{project_id}.zip"
    if not path.is_file():
        raise not_found("Upload")
    return FileResponse(path, media_type="application/zip")
