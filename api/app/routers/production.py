"""Production preflight and short-output settings."""

import json

from e2mc.errors import DocumentError
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..deps import get_session
from ..models import Project
from ..schemas import PreflightOut, ProjectOut, ShortUpdate
from ..services.preflight_service import run_preflight
from ..services.render_service import validate_document
from ..services.storyboard_service import StoryboardService
from .projects import project_out
from .scenes import check_expected_revision, save_document_cas

router = APIRouter(prefix="/api", tags=["production"])


def _get_project(session: Session, project_id: str) -> Project:
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    return project


@router.get("/projects/{project_id}/preflight", response_model=PreflightOut)
def get_preflight(project_id: str, request: Request, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    document = json.loads(project.document_json)
    result = run_preflight(document, request.app.state.settings.projects_dir / project_id)
    return result.to_dict()


@router.patch("/projects/{project_id}/short", response_model=ProjectOut)
def update_short(project_id: str, payload: ShortUpdate, request: Request, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    check_expected_revision(request, project)
    expected_json = project.document_json
    service = StoryboardService(json.loads(project.document_json))
    try:
        service.update_short(
            source_scene_id=payload.source_scene_id,
            duration_seconds=payload.duration_seconds,
        )
    except DocumentError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    document = service.normalize()
    try:
        validate_document(document)
    except Exception as exc:  # noqa: BLE001 - surface validation failures as 422
        raise HTTPException(status_code=422, detail=f"Invalid storyboard: {exc}") from exc

    save_document_cas(session, project.id, expected_json, document)
    session.commit()
    session.refresh(project)
    return project_out(project)
