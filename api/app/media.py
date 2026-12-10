"""Guarded media serving: only project assets and exports are public.

Replaces the broad StaticFiles mount so render work files and storyboard.json
cannot be fetched from the browser.
"""

import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

router = APIRouter(tags=["media"])

PROJECT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ALLOWED_KINDS = {"assets", "exports"}


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Not found.")


@router.api_route("/media/{project_id}/{kind}/{file_path:path}", methods=["GET", "HEAD"])
def serve_media(project_id: str, kind: str, file_path: str, request: Request):
    if kind not in ALLOWED_KINDS or not file_path:
        raise _not_found()
    if not PROJECT_ID_PATTERN.fullmatch(project_id):
        raise _not_found()

    projects_root = request.app.state.settings.projects_dir.resolve()
    try:
        root = (projects_root / project_id / kind).resolve()
        root.relative_to(projects_root)
    except ValueError as exc:
        raise _not_found() from exc

    try:
        candidate = (root / file_path).resolve()
        candidate.relative_to(root)
    except (ValueError, OSError) as exc:
        raise _not_found() from exc

    if not candidate.is_file():
        raise _not_found()
    return FileResponse(candidate)
