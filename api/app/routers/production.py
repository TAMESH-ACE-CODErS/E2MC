"""Production preflight endpoint."""

import json

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..deps import get_session
from ..models import Project
from ..schemas import PreflightOut
from ..services.preflight_service import run_preflight

router = APIRouter(prefix="/api", tags=["production"])


@router.get("/projects/{project_id}/preflight", response_model=PreflightOut)
def get_preflight(project_id: str, request: Request, session: Session = Depends(get_session)):
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    document = json.loads(project.document_json)
    result = run_preflight(document, request.app.state.settings.projects_dir / project_id)
    return result.to_dict()
