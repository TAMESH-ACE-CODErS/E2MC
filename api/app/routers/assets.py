"""Project asset library endpoints (scene visuals)."""

import os
import uuid
from io import BytesIO
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from PIL import Image
from sqlalchemy.orm import Session

from ..deps import get_session
from ..models import Asset, Job, Project
from ..schemas import AssetOut
from ..services import asset_service

router = APIRouter(prefix="/api", tags=["assets"])

MAX_ASSET_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 50_000_000
MAX_IMAGE_SIDE = 8192
ALLOWED_FORMATS = asset_service.ALLOWED_FORMATS


def _get_project(session: Session, project_id: str) -> Project:
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    return project


def _find_asset(session: Session, project_id: str, filename: str) -> Asset | None:
    try:
        name = asset_service.safe_asset_name(filename)
    except asset_service.AssetNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Asset not found.") from exc
    return session.query(Asset).filter(Asset.project_id == project_id, Asset.filename == name).first()


@router.post("/projects/{project_id}/assets", response_model=AssetOut, status_code=201)
async def upload_asset(
    project_id: str,
    request: Request,
    file: UploadFile = File(...),
    session: Session = Depends(get_session),
):
    project = _get_project(session, project_id)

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

    assets_dir = asset_service.assets_dir(request.app.state.settings.projects_dir, project.id)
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

    original_name = Path(file.filename or "").name.strip()[:255] or filename
    asset = Asset(
        project_id=project.id,
        filename=filename,
        original_name=original_name,
        format=fmt,
        width=width,
        height=height,
        size_bytes=len(content),
    )
    session.add(asset)
    try:
        session.commit()
        session.refresh(asset)
    except Exception as exc:  # noqa: BLE001 - never leave an unindexed orphan on failure
        session.rollback()
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail="Could not record the uploaded asset.") from exc

    asset_service.generate_thumbnail(request.app.state.settings.projects_dir, project.id, filename)
    return asset_service.asset_out(asset, request.app.state.settings.projects_dir)


@router.get("/projects/{project_id}/assets", response_model=list[AssetOut])
def list_assets(project_id: str, request: Request, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    projects_dir = request.app.state.settings.projects_dir
    asset_service.reconcile(session, projects_dir, project.id)
    assets = (
        session.query(Asset)
        .filter(Asset.project_id == project.id)
        .order_by(Asset.created_at.desc(), Asset.filename)
        .all()
    )
    usage = asset_service.usage_for(project)
    return [asset_service.asset_out(a, projects_dir, usage.get(a.filename, [])) for a in assets]


@router.get("/projects/{project_id}/assets/{filename}/thumbnail")
def get_asset_thumbnail(
    project_id: str,
    filename: str,
    request: Request,
    session: Session = Depends(get_session),
):
    project = _get_project(session, project_id)
    projects_dir = request.app.state.settings.projects_dir
    asset_service.reconcile(session, projects_dir, project.id)
    asset = _find_asset(session, project.id, filename)
    if asset is None:
        raise HTTPException(status_code=404, detail="Asset not found.")
    try:
        thumb = asset_service.thumbnail_for(projects_dir, project.id, asset.filename)
    except asset_service.AssetNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Asset not found.") from exc
    if thumb is None:
        raise HTTPException(status_code=404, detail="Thumbnail unavailable.")
    return FileResponse(thumb, media_type="image/jpeg")


@router.delete("/projects/{project_id}/assets/{filename}", status_code=204)
def delete_asset(
    project_id: str,
    filename: str,
    request: Request,
    session: Session = Depends(get_session),
):
    project = _get_project(session, project_id)
    projects_dir = request.app.state.settings.projects_dir
    # Index any legacy files first so they take the guarded deletion path below
    # instead of the orphan cleanup, which must never bypass usage checks.
    asset_service.reconcile(session, projects_dir, project.id)
    asset = _find_asset(session, project.id, filename)

    if asset is None:
        # Only files that cannot be indexed (corrupt/non-image) reach this
        # cleanup path; apply the same protections as indexed assets.
        try:
            name = asset_service.safe_asset_name(filename)
        except asset_service.AssetNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Asset not found.") from exc
        scene_ids = asset_service.usage_for(project).get(name, [])
        if scene_ids:
            raise HTTPException(
                status_code=409,
                detail={"message": "Asset is assigned to scenes.", "scene_ids": scene_ids},
            )
        active = (
            session.query(Job)
            .filter(Job.project_id == project.id, Job.status.in_(asset_service.ACTIVE_JOB_STATUSES))
            .first()
        )
        if active is not None:
            raise HTTPException(
                status_code=409,
                detail={"message": "A render is in progress for this project.", "scene_ids": []},
            )
        orphan = asset_service.assets_dir(projects_dir, project.id) / name
        if not orphan.is_file():
            raise HTTPException(status_code=404, detail="Asset not found.")
        try:
            orphan.unlink()
        except OSError as exc:
            raise HTTPException(status_code=409, detail="Asset file is in use by another process.") from exc
        return Response(status_code=204)

    try:
        asset_service.delete_asset(session, project, asset, projects_dir)
    except asset_service.AssetInUseError as exc:
        raise HTTPException(
            status_code=409,
            detail={"message": str(exc), "scene_ids": exc.scene_ids},
        ) from exc
    except asset_service.AssetNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Asset not found.") from exc
    return Response(status_code=204)
