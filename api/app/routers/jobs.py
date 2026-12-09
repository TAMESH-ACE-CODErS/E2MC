"""Render job endpoints."""

import json
import threading

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy.orm import Session

from ..deps import get_session, get_worker
from ..models import Job, Project
from ..schemas import JobOut

router = APIRouter(prefix="/api", tags=["jobs"])

_submit_lock = threading.Lock()
ACTIVE_JOB_STATUSES = ("QUEUED", "RUNNING")


def job_out(job: Job) -> JobOut:
    return JobOut(
        id=job.id,
        project_id=job.project_id,
        status=job.status,
        error=job.error,
        output_documentary=job.output_documentary,
        output_short=job.output_short,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
    )


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: str, session: Session = Depends(get_session)):
    job = session.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job_out(job)


@router.get("/projects/{project_id}/jobs", response_model=list[JobOut])
def list_project_jobs(project_id: str, session: Session = Depends(get_session)):
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    jobs = session.query(Job).filter(Job.project_id == project_id).order_by(Job.created_at.desc()).all()
    return [job_out(j) for j in jobs]


@router.post("/projects/{project_id}/render", response_model=JobOut)
def submit_render(
    project_id: str,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    session: Session = Depends(get_session),
    worker=Depends(get_worker),
):
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    if project.status != "ACTIVE":
        raise HTTPException(status_code=409, detail="Cannot render an archived project.")

    with _submit_lock:
        if idempotency_key:
            existing = session.query(Job).filter(Job.idempotency_key == idempotency_key).first()
            if existing is not None:
                response.status_code = 200
                return job_out(existing)

        active = (
            session.query(Job)
            .filter(Job.project_id == project_id, Job.status.in_(ACTIVE_JOB_STATUSES))
            .first()
        )
        if active is not None:
            response.status_code = 200
            return job_out(active)

        job = Job(project_id=project_id, idempotency_key=idempotency_key or None)
        session.add(job)
        session.commit()
        session.refresh(job)
        worker.submit(job.id)
        response.status_code = 202
        return job_out(job)
