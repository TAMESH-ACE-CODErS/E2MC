"""Scene management endpoints over the Stage 0 storyboard document."""

import json
from pathlib import Path

from e2mc.errors import DocumentError
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..deps import get_session
from ..models import Asset, Project
from ..schemas import (
    SceneCreate,
    SceneImportPreview,
    SceneImportRequest,
    SceneListOut,
    SceneOut,
    SceneReorder,
    SceneUpdate,
)
from ..services.render_service import validate_document
from ..services.storyboard_service import StoryboardService, propose_scenes_from_script

router = APIRouter(prefix="/api", tags=["scenes"])


def _get_project(session: Session, project_id: str) -> Project:
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    return project


def _document(project: Project) -> dict:
    return json.loads(project.document_json)


def _scene_list(document: dict) -> SceneListOut:
    scenes = []
    start = 0.0
    for raw in document["scenes"]:
        scenes.append(
            SceneOut(
                id=raw["id"],
                title=raw.get("title"),
                subtitle=raw.get("subtitle"),
                duration_seconds=float(raw["duration_seconds"]),
                image=raw.get("image") or {},
                start_seconds=round(start, 3),
            )
        )
        start += float(raw["duration_seconds"])
    return SceneListOut(
        scenes=scenes,
        total_duration_seconds=round(start, 3),
        short_source_scene_id=document["short"]["source_scene_id"],
    )


def _save_document(session: Session, project: Project, document: dict) -> None:
    try:
        validate_document(document)
    except Exception as exc:  # noqa: BLE001 - surface validation failures as 422
        raise HTTPException(status_code=422, detail=f"Invalid storyboard: {exc}") from exc
    project.document_json = json.dumps(document)
    session.commit()
    session.refresh(project)


def _mutate(session: Session, project: Project, operation) -> SceneListOut:
    service = StoryboardService(_document(project))
    try:
        operation(service)
    except DocumentError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    document = service.normalize()
    _save_document(session, project, document)
    return _scene_list(document)


@router.get("/projects/{project_id}/scenes", response_model=SceneListOut)
def list_scenes(project_id: str, session: Session = Depends(get_session)):
    return _scene_list(_document(_get_project(session, project_id)))


@router.post("/projects/{project_id}/scenes", response_model=SceneListOut, status_code=201)
def add_scene(project_id: str, payload: SceneCreate, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    return _mutate(
        session,
        project,
        lambda service: service.add_scene(
            title=payload.title,
            subtitle=payload.subtitle,
            duration_seconds=payload.duration_seconds,
            seed=payload.seed,
        ),
    )


@router.post("/projects/{project_id}/scenes/reorder", response_model=SceneListOut)
def reorder_scenes(project_id: str, payload: SceneReorder, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    return _mutate(session, project, lambda service: service.reorder(payload.order))


@router.post("/projects/{project_id}/scenes/import/preview", response_model=SceneImportPreview)
def preview_import(project_id: str, payload: SceneImportRequest, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    document = _document(project)
    proposed = _propose(project, document)
    total = round(sum(float(s["duration_seconds"]) for s in proposed), 3)
    return SceneImportPreview(
        mode=payload.mode,
        scenes=[
            SceneOut(
                id=s["id"],
                title=s.get("title"),
                subtitle=s.get("subtitle"),
                duration_seconds=float(s["duration_seconds"]),
                image=s["image"],
            )
            for s in proposed
        ],
        total_duration_seconds=total,
    )


@router.post("/projects/{project_id}/scenes/import", response_model=SceneListOut)
def apply_import(project_id: str, payload: SceneImportRequest, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    document = _document(project)
    proposed = _propose(project, document)

    def operation(service: StoryboardService) -> None:
        if payload.mode == "replace":
            service.document["scenes"] = proposed
        else:
            service.scenes.extend(proposed)

    return _mutate(session, project, operation)


@router.patch("/projects/{project_id}/scenes/{scene_id}", response_model=SceneListOut)
def update_scene(
    project_id: str,
    scene_id: str,
    payload: SceneUpdate,
    request: Request,
    session: Session = Depends(get_session),
):
    project = _get_project(session, project_id)
    if payload.asset_id is not None and payload.image_path is not None:
        raise HTTPException(
            status_code=422,
            detail="Send either asset_id or image_path, not both.",
        )

    image_path = payload.image_path
    if payload.asset_id is not None:
        asset = (
            session.query(Asset)
            .filter(Asset.id == payload.asset_id, Asset.project_id == project.id)
            .first()
        )
        if asset is None:
            raise HTTPException(status_code=404, detail="Asset not found.")
        candidate = request.app.state.settings.projects_dir / project.id / "assets" / asset.filename
        if not candidate.is_file():
            raise HTTPException(status_code=422, detail="Asset file not found.")
        image_path = str(candidate)

    if image_path is not None:
        assets_dir = (request.app.state.settings.projects_dir / project_id / "assets").resolve()
        candidate = Path(image_path)
        try:
            candidate.resolve().relative_to(assets_dir)
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail="Local images must be uploaded assets of this project.",
            ) from exc
        if not candidate.is_file():
            raise HTTPException(status_code=422, detail="Asset file not found.")
    return _mutate(
        session,
        project,
        lambda service: service.update_scene(
            scene_id,
            title=payload.title,
            subtitle=payload.subtitle,
            duration_seconds=payload.duration_seconds,
            seed=payload.seed,
            image_path=image_path,
        ),
    )


@router.delete("/projects/{project_id}/scenes/{scene_id}", response_model=SceneListOut)
def delete_scene(project_id: str, scene_id: str, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    return _mutate(session, project, lambda service: service.delete_scene(scene_id))


def _propose(project: Project, document: dict) -> list:
    if project.script is None or not project.script.content.strip():
        raise HTTPException(status_code=409, detail="Write a script before importing it into the storyboard.")
    proposed = propose_scenes_from_script(
        project.script.content,
        [s["id"] for s in document["scenes"]],
        document["documentary"]["width"],
        document["documentary"]["height"],
    )
    if not proposed:
        raise HTTPException(status_code=422, detail="The script has no sections to import.")
    return proposed
