"""Clip-generation endpoints (Stage 6.3).

Trigger is idempotent per candidate (an existing active/completed job for
the same candidate+profile is returned, never duplicated); retry/cancel
use conditional transitions consistent with the highlight lifecycle.
"""

import json
import math
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..deps import get_session
from ..models import (
    ClipJob,
    ClipQcResult,
    ClipReview,
    HighlightAnalysis,
    HighlightCandidate,
    SourceAnalysis,
)
from ..schemas import (
    ClipJobOut,
    ClipQcOut,
    ClipReviewOut,
    ClipReviewRequest,
    ClipTriggerOut,
    ClipTriggerRequest,
)
from .sources import _get_project, _get_source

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


# -- persisted QC results (Stage 6.4C, read-only) -------------------------


def _load_findings(text: str | None) -> list:
    """Parse persisted findings defensively; never recompute or mutate."""
    try:
        value = json.loads(text or "[]")
    except ValueError:
        return []
    return value if isinstance(value, list) else []


def _load_measured(text: str | None) -> dict:
    try:
        value = json.loads(text or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _qc_out(row: ClipQcResult) -> ClipQcOut:
    return ClipQcOut(
        clip_job_id=row.clip_job_id,
        project_id=row.project_id,
        state=row.state,
        status=row.status,
        qc_version=row.qc_version,
        findings=_load_findings(row.findings_json),
        measured=_load_measured(row.measured_json),
        error=row.error,
        created_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        updated_at=row.updated_at,
    )


def _get_qc(session: Session, clip_job_id: str) -> ClipQcResult:
    row = (
        session.query(ClipQcResult)
        .filter(ClipQcResult.clip_job_id == clip_job_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="QC result not found for this clip.")
    return row


@router.get(
    "/projects/{project_id}/sources/{source_id}/highlights/clips/{clip_job_id}/qc",
    response_model=ClipQcOut,
)
def get_clip_qc(
    project_id: str,
    source_id: str,
    clip_job_id: str,
    session: Session = Depends(get_session),
):
    source = _get_source(session, project_id, source_id)
    job = _get_job(session, source.id, clip_job_id)
    return _qc_out(_get_qc(session, job.id))


@router.get("/projects/{project_id}/qc-results", response_model=list[ClipQcOut])
def list_project_qc(project_id: str, session: Session = Depends(get_session)):
    _get_project(session, project_id)
    rows = (
        session.query(ClipQcResult)
        .filter(ClipQcResult.project_id == project_id)
        .order_by(ClipQcResult.created_at.desc())
        .all()
    )
    return [_qc_out(row) for row in rows]


# -- editorial review (Stage 6.4C) ---------------------------------------


def _review_out(row: ClipReview) -> ClipReviewOut:
    return ClipReviewOut(
        id=row.id,
        clip_job_id=row.clip_job_id,
        project_id=row.project_id,
        decision=row.decision,
        rejection_reason=row.rejection_reason,
        created_at=row.created_at,
        updated_at=row.updated_at,
        decided_at=row.decided_at,
    )


def _get_review(session: Session, clip_job_id: str) -> ClipReview:
    row = (
        session.query(ClipReview)
        .filter(ClipReview.clip_job_id == clip_job_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Review not found for this clip.")
    return row


def _require_completed_qc(session: Session, clip_job_id: str) -> None:
    """A clip is reviewable only after a successful QC execution.

    An ``incomplete`` analysis still counts (the execution completed and
    its verdict stays visible); a FAILED execution never does.
    """
    qc = (
        session.query(ClipQcResult)
        .filter(ClipQcResult.clip_job_id == clip_job_id)
        .first()
    )
    if qc is None:
        raise HTTPException(
            status_code=409, detail="QC has not been completed for this clip yet."
        )
    if qc.state != "COMPLETED":
        raise HTTPException(
            status_code=409,
            detail="QC analysis did not complete; the clip cannot be reviewed yet.",
        )


def _decide(
    session: Session, job: ClipJob, decision: str, reason: str | None
) -> tuple[ClipReview, bool]:
    """Apply one editorial decision with create/compare-and-set semantics.

    Returns ``(row, created)`` where ``created`` is True only when the
    decision changed. Repeating the current decision is a no-op. A
    conflicting decision only applies if it wins the CAS against the
    decision that was read; losing the race surfaces as HTTP 409 instead of
    silently overwriting the other reviewer's choice.
    """
    now = datetime.now(timezone.utc)
    if decision == "PENDING":  # never accepted from a request
        raise HTTPException(status_code=422, detail="Invalid review decision.")
    for _attempt in range(2):
        row = (
            session.query(ClipReview)
            .filter(ClipReview.clip_job_id == job.id)
            .first()
        )
        if row is None:
            row = ClipReview(
                clip_job_id=job.id,
                project_id=job.project_id,
                decision=decision,
                rejection_reason=reason,
                decided_at=now,
            )
            session.add(row)
            try:
                session.commit()
                return row, True
            except IntegrityError:
                # Lost the create race: re-read and CAS on the winner's row.
                session.rollback()
                continue
        if row.decision == decision:
            return row, False
        changed = session.execute(
            update(ClipReview)
            .where(
                ClipReview.id == row.id,
                ClipReview.decision == row.decision,
            )
            .values(
                decision=decision,
                rejection_reason=reason,
                decided_at=now,
                updated_at=now,
            )
        )
        if changed.rowcount == 1:
            session.commit()
            session.refresh(row)
            return row, True
        session.rollback()
        latest = (
            session.query(ClipReview)
            .filter(ClipReview.clip_job_id == job.id)
            .first()
        )
        if latest is not None and latest.decision == decision:
            return latest, False
        raise HTTPException(
            status_code=409,
            detail="Review decision changed concurrently; reload and retry.",
        )
    raise HTTPException(
        status_code=409,
        detail="Review decision changed concurrently; reload and retry.",
    )


@router.get(
    "/projects/{project_id}/sources/{source_id}/highlights/clips/{clip_job_id}/review",
    response_model=ClipReviewOut,
)
def get_clip_review(
    project_id: str,
    source_id: str,
    clip_job_id: str,
    session: Session = Depends(get_session),
):
    source = _get_source(session, project_id, source_id)
    job = _get_job(session, source.id, clip_job_id)
    return _review_out(_get_review(session, job.id))


@router.post(
    "/projects/{project_id}/sources/{source_id}/highlights/clips/{clip_job_id}/review/approve",
    response_model=ClipReviewOut,
    status_code=201,
)
def approve_clip(
    project_id: str,
    source_id: str,
    clip_job_id: str,
    response: Response,
    session: Session = Depends(get_session),
):
    source = _get_source(session, project_id, source_id)
    job = _get_job(session, source.id, clip_job_id)
    _require_completed_qc(session, job.id)
    row, created = _decide(session, job, "APPROVED", None)
    if not created:
        response.status_code = 200
    return _review_out(row)


@router.post(
    "/projects/{project_id}/sources/{source_id}/highlights/clips/{clip_job_id}/review/reject",
    response_model=ClipReviewOut,
    status_code=201,
)
def reject_clip(
    project_id: str,
    source_id: str,
    clip_job_id: str,
    response: Response,
    payload: ClipReviewRequest | None = None,
    session: Session = Depends(get_session),
):
    source = _get_source(session, project_id, source_id)
    job = _get_job(session, source.id, clip_job_id)
    _require_completed_qc(session, job.id)
    row, created = _decide(
        session, job, "REJECTED", payload.reason if payload is not None else None
    )
    if not created:
        response.status_code = 200
    return _review_out(row)


@router.get("/projects/{project_id}/clip-reviews", response_model=list[ClipReviewOut])
def list_project_reviews(project_id: str, session: Session = Depends(get_session)):
    _get_project(session, project_id)
    rows = (
        session.query(ClipReview)
        .filter(ClipReview.project_id == project_id)
        .order_by(ClipReview.updated_at.desc())
        .all()
    )
    return [_review_out(row) for row in rows]
