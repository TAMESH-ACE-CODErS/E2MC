"""Script endpoints: one script per project, plus optional AI proposals."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..deps import get_ai_provider, get_session
from ..models import Project, Script
from ..schemas import (
    SCRIPT_STATUSES,
    AiStatusOut,
    ScriptAssistRequest,
    ScriptAssistResponse,
    ScriptOut,
    ScriptUpdate,
)
from ..services import ai_service
from ..services.script_service import script_metrics

router = APIRouter(prefix="/api", tags=["scripts"])


def _get_project(session: Session, project_id: str) -> Project:
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    return project


def script_out(script: Script) -> ScriptOut:
    words, estimated = script_metrics(script.content)
    return ScriptOut(
        id=script.id,
        project_id=script.project_id,
        title=script.title,
        content=script.content,
        status=script.status,
        word_count=words,
        estimated_duration_seconds=estimated,
        created_at=script.created_at,
        updated_at=script.updated_at,
    )


@router.get("/projects/{project_id}/script", response_model=ScriptOut)
def get_script(project_id: str, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    if project.script is None:
        raise HTTPException(status_code=404, detail="No script yet for this project.")
    return script_out(project.script)


@router.put("/projects/{project_id}/script", response_model=ScriptOut)
def save_script(project_id: str, payload: ScriptUpdate, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    if payload.status not in SCRIPT_STATUSES:
        raise HTTPException(status_code=422, detail=f"Invalid script status: {payload.status!r}.")

    script = project.script
    if script is None:
        script = Script(project_id=project.id)
        session.add(script)
    script.title = payload.title.strip()
    script.content = payload.content
    script.status = payload.status
    session.commit()
    session.refresh(script)
    return script_out(script)


@router.get("/ai/status", response_model=AiStatusOut)
def ai_status(provider=Depends(get_ai_provider)):
    """Report only whether AI assistance is configured (never any secrets)."""
    return AiStatusOut(enabled=provider is not None)


@router.post("/projects/{project_id}/script/assist", response_model=ScriptAssistResponse)
def script_assist(
    project_id: str,
    payload: ScriptAssistRequest,
    session: Session = Depends(get_session),
    provider=Depends(get_ai_provider),
):
    """Return an editable AI proposal. Never writes to the database."""
    project = _get_project(session, project_id)
    if provider is None:
        raise HTTPException(status_code=503, detail="AI assistance is not configured.")
    try:
        proposal = ai_service.assist_script(
            provider,
            project_id=project.id,
            project_title=project.name,
            project_description=project.description,
            mode=payload.mode,
            brief=(payload.brief or "").strip(),
            content=(payload.content or "").strip(),
            fallback_title=project.script.title if project.script else "",
        )
    except ai_service.AiTimeout as exc:
        raise HTTPException(status_code=504, detail="AI provider timed out. Please try again.") from exc
    except ai_service.AiBadResponse as exc:
        raise HTTPException(
            status_code=502, detail="AI provider returned an unusable response."
        ) from exc
    except ai_service.AiProviderError as exc:
        raise HTTPException(status_code=502, detail="AI provider request failed.") from exc
    return ScriptAssistResponse(
        title=proposal.title, content=proposal.content, model=proposal.model
    )
