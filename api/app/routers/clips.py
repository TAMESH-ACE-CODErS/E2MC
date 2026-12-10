"""Clip-generation endpoints (Stage 6.3).

Trigger is idempotent per candidate (an existing active/completed job for
the same candidate+profile is returned, never duplicated); retry/cancel
use conditional transitions consistent with the highlight lifecycle.
"""

import math
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..deps import get_session
from ..models import ClipJob, HighlightAnalysis, HighlightCandidate, SourceAnalysis
from ..schemas import ClipJobOut, ClipTriggerOut, ClipTriggerRequest
from .sources import _get_source

router = APIRouter(prefix="/api", tags=["clips"])

PROFILE = "original"


def _job_out(job: ClipJob) -> ClipJobOut:
    media_path = None
    if job.status == "COMPLETED":
        media_path = f"/media/{job.project_id}/clips/{job.id}/clip.mp4"
    return ClipJobOut(
        id=job.id,
        candidate_id=job.candidate_id,
        candidate_title=job.candidate_title,
        profile=job.profile,
        status=job.status,
        phase=job.phase,
        requested_start=job.requested_start,
        requested_end=job.requested_end,
        requested_duration=job.requested_duration,
        output_duration=job.output_duration,
        output_width=job.output_width,
        output_height=job.output_height,
        container=job.container,
        video_codec=job.video_codec,
        audio_codec=job.audio_codec,
        size_bytes=job.size_bytes,
        error=job.error,
        media_path=media_path,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


def _get_highlight_analysis(session: Session, source_id: str) -> HighlightAnalysis | None:
    return (
        session.query(HighlightAnalysis)
        .filter(HighlightAnalysis.source_analysis_id == source_id)
        .first()
    )


def _get_job(session: Session, source_id: str, clip_job_id: str) -> ClipJob:
    row = (
        session.query(ClipJob)
        .filter(ClipJob.id == clip_job_id, ClipJob.source_analysis_id == source_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Clip job not found.")
    return row


def _valid_timestamps(cand: HighlightCandidate, source_duration) -> bool:
    start, end = cand.start_seconds, cand.end_seconds
    if not (math.isfinite(start) and math.isfinite(end)):
        return False
    if start < 0 or end <= start:
        return False
    if source_duration is not None and end > float(source_duration) + 0.5:
        return False
    return True


@router.post(
    "/projects/{project_id}/sources/{source_id}/highlights/clips",
    response_model=ClipTriggerOut,
    status_code=201,
)
def trigger_clips(
    project_id: str,
    source_id: str,
    payload: ClipTriggerRequest,
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
):
    source = _get_source(session, project_id, source_id)
    if source.status != "COMPLETED":
        raise HTTPException(status_code=409, detail="Source analysis is not complete yet.")
    analysis = _get_highlight_analysis(session, source.id)
    if analysis is None or analysis.status != "COMPLETED":
        raise HTTPException(status_code=409, detail="Highlight analysis is not complete yet.")

    import json as _json

    try:
        document = _json.loads(source.analysis_json or "{}")
        source_duration = (document.get("media") or {}).get("duration_seconds")
    except ValueError:
        source_duration = None

    # Deduplicate request ids preserving order.
    seen: set[str] = set()
    ordered_ids: list[str] = []
    for cid in payload.candidate_ids:
        if cid not in seen:
            seen.add(cid)
            ordered_ids.append(cid)

    candidates = {
        c.id: c
        for c in session.query(HighlightCandidate)
        .filter(
            HighlightCandidate.highlight_analysis_id == analysis.id,
            HighlightCandidate.id.in_(ordered_ids),
        )
        .all()
    }
    if len(candidates) != len(ordered_ids):
        raise HTTPException(
            status_code=422, detail="One or more candidates were not found for this source."
        )
    for cand in candidates.values():
        if not _valid_timestamps(cand, source_duration):
            raise HTTPException(
                status_code=422, detail="One or more candidates have invalid timestamps."
            )

    jobs: list[ClipJob] = []
    created_any = False
    for cid in ordered_ids:
        cand = candidates[cid]
        existing = (
            session.query(ClipJob)
            .filter(
                ClipJob.candidate_id == cand.id,
                ClipJob.profile == PROFILE,
                ClipJob.status.in_(["QUEUED", "RUNNING", "COMPLETED"]),
            )
            .first()
        )
        if existing is not None:
            jobs.append(existing)
            continue
        job = ClipJob(
            project_id=source.project_id,
            source_analysis_id=source.id,
            highlight_analysis_id=analysis.id,
            candidate_id=cand.id,
            profile=PROFILE,
            candidate_title=cand.title[:255],
            requested_start=float(cand.start_seconds),
            requested_end=float(cand.end_seconds),
            requested_duration=float(cand.duration_seconds),
        )
        session.add(job)
        try:
            session.commit()
            session.refresh(job)
            created_any = True
        except IntegrityError:
            # Lost a concurrent dedup race (partial unique index): return winner.
            session.rollback()
            winner = (
                session.query(ClipJob)
                .filter(
                    ClipJob.candidate_id == cand.id,
                    ClipJob.profile == PROFILE,
                    ClipJob.status.in_(["QUEUED", "RUNNING", "COMPLETED"]),
                )
                .first()
            )
            if winner is None:
                raise HTTPException(status_code=500, detail="Could not create clip job.")
            jobs.append(winner)
            continue
        jobs.append(job)
        request.app.state.clip_worker.submit(job.id)

    if not created_any:
        response.status_code = 200
    return ClipTriggerOut(jobs=[_job_out(j) for j in jobs])


@router.get(
    "/projects/{project_id}/sources/{source_id}/highlights/clips",
    response_model=list[ClipJobOut],
)
def list_clips(
    project_id: str,
    source_id: str,
    session: Session = Depends(get_session),
):
    source = _get_source(session, project_id, source_id)
    rows = (
        session.query(ClipJob)
        .filter(ClipJob.source_analysis_id == source.id)
        .order_by(ClipJob.created_at.desc())
        .all()
    )
    return [_job_out(j) for j in rows]


@router.get(
    "/projects/{project_id}/sources/{source_id}/highlights/clips/{clip_job_id}",
    response_model=ClipJobOut,
)
def get_clip(
    project_id: str,
    source_id: str,
    clip_job_id: str,
    session: Session = Depends(get_session),
):
    source = _get_source(session, project_id, source_id)
    return _job_out(_get_job(session, source.id, clip_job_id))


def _requeue(session: Session, row: ClipJob) -> bool:
    claimed = session.execute(
        update(ClipJob)
        .where(
            ClipJob.id == row.id,
            ClipJob.status.in_(["FAILED", "CANCELLED"]),
        )
        .values(
            status="QUEUED",
            phase="queued",
            error=None,
            cancel_requested=False,
            output_duration=None,
            output_width=None,
            output_height=None,
            container=None,
            video_codec=None,
            audio_codec=None,
            size_bytes=None,
            finished_at=None,
        )
    )
    session.commit()
    return claimed.rowcount == 1


@router.post(
    "/projects/{project_id}/sources/{source_id}/highlights/clips/{clip_job_id}/retry",
    response_model=ClipJobOut,
)
def retry_clip(
    project_id: str,
    source_id: str,
    clip_job_id: str,
    request: Request,
    session: Session = Depends(get_session),
):
    source = _get_source(session, project_id, source_id)
    row = _get_job(session, source.id, clip_job_id)
    if not _requeue(session, row):
        raise HTTPException(
            status_code=409, detail="Only failed or cancelled clip jobs can be retried."
        )
    session.refresh(row)
    request.app.state.clip_worker.submit(row.id)
    return _job_out(row)


@router.post(
    "/projects/{project_id}/sources/{source_id}/highlights/clips/{clip_job_id}/cancel",
    response_model=ClipJobOut,
)
def cancel_clip(
    project_id: str,
    source_id: str,
    clip_job_id: str,
    session: Session = Depends(get_session),
):
    source = _get_source(session, project_id, source_id)
    row = _get_job(session, source.id, clip_job_id)
    now = datetime.now(timezone.utc)
    claimed = session.execute(
        update(ClipJob)
        .where(ClipJob.id == row.id, ClipJob.status == "QUEUED")
        .values(status="CANCELLED", phase="cancelled", finished_at=now)
    )
    if claimed.rowcount != 1:
        session.rollback()
        flagged = session.execute(
            update(ClipJob)
            .where(ClipJob.id == row.id, ClipJob.status == "RUNNING")
            .values(cancel_requested=True)
        )
        if flagged.rowcount != 1:
            session.rollback()
            raise HTTPException(status_code=409, detail="Clip job is not processing.")
    session.commit()
    session.refresh(row)
    return _job_out(row)
