"""Project management endpoints."""

import json

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from ..config import BASE_DIR
from ..deps import get_session
from ..models import Job, Project
from ..schemas import ProjectCreate, ProjectOut, ProjectUpdate
from ..services.render_service import validate_document
from .scenes import check_expected_revision, save_document_cas

router = APIRouter(prefix="/api/projects", tags=["projects"])

VALID_STATUSES = ("ACTIVE", "ARCHIVED")
ACTIVE_JOB_STATUSES = ("QUEUED", "RUNNING")


def _default_document() -> dict:
    sample = BASE_DIR / "examples" / "sample_doc.json"
    return json.loads(sample.read_text(encoding="utf-8"))


def project_out(project: Project) -> ProjectOut:
    return ProjectOut(
        id=project.id,
        name=project.name,
        description=project.description,
        status=project.status,
        document=json.loads(project.document_json),
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


def _get_project(session: Session, project_id: str) -> Project:
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    return project


@router.get("", response_model=list[ProjectOut])
def list_projects(
    status: str = Query("ACTIVE"),
    session: Session = Depends(get_session),
):
    query = session.query(Project)
    if status != "ALL":
        if status not in VALID_STATUSES:
            raise HTTPException(status_code=422, detail=f"Invalid status filter: {status!r}.")
        query = query.filter(Project.status == status)
    return [project_out(p) for p in query.order_by(Project.updated_at.desc()).all()]


@router.post("", response_model=ProjectOut, status_code=201)
def create_project(payload: ProjectCreate, session: Session = Depends(get_session)):
    document = payload.document if payload.document is not None else _default_document()
    try:
        validate_document(document)
    except Exception as exc:  # noqa: BLE001 - surface validation errors as 422
        raise HTTPException(status_code=422, detail=f"Invalid storyboard document: {exc}") from exc

    project = Project(
        name=payload.name.strip(),
        description=payload.description.strip(),
        document_json=json.dumps(document),
    )
    session.add(project)
    session.commit()
    session.refresh(project)
    return project_out(project)


@router.get("/{project_id}", response_model=ProjectOut)
def get_project(project_id: str, session: Session = Depends(get_session)):
    return project_out(_get_project(session, project_id))


@router.patch("/{project_id}", response_model=ProjectOut)
def update_project(project_id: str, payload: ProjectUpdate, request: Request, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    expected_json = project.document_json
    if payload.document is not None:
        check_expected_revision(request, project)

    if payload.name is not None:
        name = payload.name.strip()
        if not name:
            raise HTTPException(status_code=422, detail="Project name must not be empty.")
        project.name = name
    if payload.description is not None:
        project.description = payload.description.strip()
    if payload.status is not None:
        if payload.status not in VALID_STATUSES:
            raise HTTPException(status_code=422, detail=f"Invalid status: {payload.status!r}.")
        project.status = payload.status
    if payload.document is not None:
        try:
            validate_document(payload.document)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=422, detail=f"Invalid storyboard document: {exc}") from exc
        save_document_cas(
            session,
            project.id,
            expected_json,
            payload.document,
            extra_values={
                "name": project.name,
                "description": project.description,
                "status": project.status,
            },
        )
        session.commit()
        session.refresh(project)
        return project_out(project)

    session.commit()
    session.refresh(project)
    return project_out(project)


@router.delete("/{project_id}")
def delete_project(
    project_id: str,
    hard: bool = Query(False, description="Permanently remove project records. Project files are retained."),
    session: Session = Depends(get_session),
):
    project = _get_project(session, project_id)

    if not hard:
        project.status = "ARCHIVED"
        session.commit()
        return {"id": project.id, "status": "ARCHIVED", "deleted": False}

    active = (
        session.query(Job)
        .filter(Job.project_id == project_id, Job.status.in_(ACTIVE_JOB_STATUSES))
        .count()
    )
    if active:
        raise HTTPException(status_code=409, detail="Cannot delete a project with active jobs.")
    session.delete(project)
    session.commit()
    return {"id": project_id, "status": "DELETED", "deleted": True, "files_retained": True}
