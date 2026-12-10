"""Render job endpoints."""

import json
import threading
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from sqlalchemy.orm import Session

from ..deps import get_session, get_worker
from ..models import Job, JobConfig, Project
from ..schemas import JobConfigOut, JobOut
from ..services.preflight_service import run_preflight

router = APIRouter(prefix="/api", tags=["jobs"])

_submit_lock = threading.Lock()
ACTIVE_JOB_STATUSES = ("QUEUED", "RUNNING")


def _media_ref(path: str | None, projects_dir: Path) -> str | None:
    """Normalize stored output paths to /media-relative refs for legacy rows."""
    if not path:
        return None
    try:
        return Path(path).resolve().relative_to(projects_dir.resolve()).as_posix()
    except ValueError:
        return path


def config_out(config: JobConfig | None) -> JobConfigOut | None:
    if config is None:
        return None
    return JobConfigOut(**json.loads(config.config_json))


def job_out(job: Job, projects_dir: Path, config: JobConfig | None = None) -> JobOut:
    return JobOut(
        id=job.id,
        project_id=job.project_id,
        status=job.status,
        error=job.error,
        output_documentary=_media_ref(job.output_documentary, projects_dir),
        output_short=_media_ref(job.output_short, projects_dir),
        config=config_out(config),
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
    )


def _get_config(session: Session, job_id: str) -> JobConfig | None:
    return session.query(JobConfig).filter(JobConfig.job_id == job_id).first()


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: str, request: Request, session: Session = Depends(get_session)):
    job = session.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job_out(job, request.app.state.settings.projects_dir, _get_config(session, job_id))


@router.get("/projects/{project_id}/jobs", response_model=list[JobOut])
def list_project_jobs(project_id: str, request: Request, session: Session = Depends(get_session)):
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    jobs = session.query(Job).filter(Job.project_id == project_id).order_by(Job.created_at.desc()).all()
    job_ids = [j.id for j in jobs]
    configs = (
        {c.job_id: c for c in session.query(JobConfig).filter(JobConfig.job_id.in_(job_ids)).all()}
        if job_ids
        else {}
    )
    return [job_out(j, request.app.state.settings.projects_dir, configs.get(j.id)) for j in jobs]


@router.post("/projects/{project_id}/render", response_model=JobOut)
def submit_render(
    project_id: str,
    response: Response,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    session: Session = Depends(get_session),
    worker=Depends(get_worker),
):
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    if project.status != "ACTIVE":
        raise HTTPException(status_code=409, detail="Cannot render an archived project.")

    projects_dir = request.app.state.settings.projects_dir
    document = json.loads(project.document_json)
    preflight = run_preflight(document, projects_dir / project_id)
    if not preflight.ready:
        raise HTTPException(
            status_code=409,
            detail={"message": "Production preflight failed.", "blocking": preflight.blocking},
        )

    with _submit_lock:
        if idempotency_key:
            existing = session.query(Job).filter(Job.idempotency_key == idempotency_key).first()
            if existing is not None:
                if existing.project_id != project_id:
                    raise HTTPException(
                        status_code=422,
                        detail="Idempotency-Key was already used for another project.",
                    )
                response.status_code = 200
                return job_out(existing, projects_dir, _get_config(session, existing.id))

        active = (
            session.query(Job)
            .filter(Job.project_id == project_id, Job.status.in_(ACTIVE_JOB_STATUSES))
            .first()
        )
        if active is not None:
            response.status_code = 200
            return job_out(active, projects_dir, _get_config(session, active.id))

        job = Job(project_id=project_id, idempotency_key=idempotency_key or None)
        session.add(job)
        session.flush()
        config = JobConfig(
            job_id=job.id,
            config_json=json.dumps(
                {
                    "outputs": ["documentary_60s.mp4", "short_vertical.mp4"],
                    "scene_count": len(document["scenes"]),
                    "total_duration_seconds": document["documentary"]["duration_seconds"],
                    "audio_source": document["audio"]["source"],
                    "subtitles": any((s.get("subtitle") or "").strip() for s in document["scenes"]),
                }
            ),
        )
        session.add(config)
        session.commit()
        session.refresh(job)
        worker.submit(job.id)
        response.status_code = 202
        return job_out(job, projects_dir, config)
