"""Project asset uploads (scene visuals)."""

import os
import uuid
from io import BytesIO
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from PIL import Image
from sqlalchemy.orm import Session

from ..deps import get_session
from ..models import Project
from ..schemas import AssetOut

router = APIRouter(prefix="/api", tags=["assets"])

MAX_ASSET_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 50_000_000
MAX_IMAGE_SIDE = 8192
ALLOWED_FORMATS = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}


@router.post("/projects/{project_id}/assets", response_model=AssetOut, status_code=201)
async def upload_asset(
    project_id: str,
    request: Request,
    file: UploadFile = File(...),
    session: Session = Depends(get_session),
):
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")

    content = await file.read(MAX_ASSET_BYTES + 1)
    if len(content) > MAX_ASSET_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Asset too large (limit {MAX_ASSET_BYTES // (1024 * 1024)} MB).",
        )
    if not content:
        raise HTTPException(status_code=422, detail="Uploaded file is empty.")

    try:
        with Image.open(BytesIO(content)) as img:
            fmt = img.format
            width, height = img.size
            img.verify()
    except Exception as exc:  # noqa: BLE001 - any decode failure means invalid image
        raise HTTPException(status_code=422, detail="Unsupported or corrupt image.") from exc
    if fmt not in ALLOWED_FORMATS:
        raise HTTPException(status_code=422, detail=f"Unsupported image format: {fmt}.")
    if max(width, height) > MAX_IMAGE_SIDE or width * height > MAX_IMAGE_PIXELS:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Image dimensions too large ({width}x{height}); "
                f"limit {MAX_IMAGE_SIDE}px per side and {MAX_IMAGE_PIXELS} pixels."
            ),
        )

    assets_dir = request.app.state.settings.projects_dir / project_id / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}{ALLOWED_FORMATS[fmt]}"
    target = assets_dir / filename
    tmp = assets_dir / f".{filename}.tmp"
    try:
        tmp.write_bytes(content)
        os.replace(tmp, target)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail="Could not store the uploaded asset.") from exc

    return AssetOut(
        filename=filename,
        path=str(target),
        media_ref=f"{project_id}/assets/{filename}",
        size_bytes=len(content),
    )
