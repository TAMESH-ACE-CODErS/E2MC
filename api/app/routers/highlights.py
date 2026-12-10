"""Highlight-detection endpoints (Stage 6.2).

Trigger/retry use conditional state transitions so concurrent requests
cannot queue duplicate executions; reads are ownership-scoped through the
parent source analysis.
"""

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..deps import get_session
from ..models import HighlightAnalysis, HighlightCandidate, SourceAnalysis
from ..schemas import HighlightCandidateOut, HighlightDetailOut
from .sources import _get_source

router = APIRouter(prefix="/api", tags=["highlights"])


def _candidate_out(cand: HighlightCandidate) -> HighlightCandidateOut:
    try:
        components = json.loads(cand.component_scores_json or "{}")
    except ValueError:
        components = {}
    try:
        evidence = json.loads(cand.evidence_json or "[]")
    except ValueError:
        evidence = []
    try:
        scenes = json.loads(cand.scene_refs_json or "[]")
    except ValueError:
        scenes = []
    return HighlightCandidateOut(
        id=cand.id,
        rank=cand.rank,
        start_seconds=cand.start_seconds,
        end_seconds=cand.end_seconds,
        duration_seconds=cand.duration_seconds,
        score=cand.score,
        components={k: float(v) for k, v in components.items() if isinstance(v, (int, float))},
        title=cand.title,
        rationale=cand.rationale,
        evidence=evidence if isinstance(evidence, list) else [],
        scenes=[s for s in scenes if isinstance(s, int)] if isinstance(scenes, list) else [],
        standalone=bool(cand.standalone),
    )


def _detail(session: Session, source: SourceAnalysis) -> HighlightDetailOut:
    row = (
        session.query(HighlightAnalysis)
        .filter(HighlightAnalysis.source_analysis_id == source.id)
        .first()
    )
    if row is None:
        return HighlightDetailOut(source_id=source.id, status="NOT_STARTED", phase="not_started")
    candidates = [_candidate_out(c) for c in row.candidates]
    return HighlightDetailOut(
        source_id=source.id,
        status=row.status,
        phase=row.phase,
        method=row.method,
        ai_refined_count=getattr(row, "ai_refined_count", None),
        ai_candidate_count=getattr(row, "ai_candidate_count", None),
        detector_version=row.detector_version,
        note=row.note,
        error=row.error,
        candidate_count=len(candidates),
        candidates=candidates,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _get_analysis(session: Session, source_id: str) -> HighlightAnalysis:
    row = (
        session.query(HighlightAnalysis)
        .filter(HighlightAnalysis.source_analysis_id == source_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Highlight analysis not found.")
    return row


def _requeue(session: Session, row: HighlightAnalysis) -> bool:
    """CAS FAILED/CANCELLED -> QUEUED. True iff this request won."""
    claimed = session.execute(
        update(HighlightAnalysis)
        .where(
            HighlightAnalysis.id == row.id,
            HighlightAnalysis.status.in_(["FAILED", "CANCELLED"]),
        )
        .values(
            status="QUEUED",
            phase="queued",
            error=None,
            note=None,
            method=None,
            ai_refined_count=None,
            ai_candidate_count=None,
            cancel_requested=False,
            finished_at=None,
        )
    )
    session.commit()
    return claimed.rowcount == 1


@router.post(
    "/projects/{project_id}/sources/{source_id}/highlights",
    response_model=HighlightDetailOut,
    status_code=201,
)
def trigger_highlights(
    project_id: str,
    source_id: str,
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
):
    source = _get_source(session, project_id, source_id)
    if source.status != "COMPLETED":
        raise HTTPException(status_code=409, detail="Source analysis is not complete yet.")

    existing = (
        session.query(HighlightAnalysis)
        .filter(HighlightAnalysis.source_analysis_id == source.id)
        .first()
    )
    if existing is not None:
        if existing.status in ("FAILED", "CANCELLED"):
            _requeue(session, existing)
            session.refresh(existing)
            request.app.state.highlight_worker.submit(existing.id)
        response.status_code = 200
        return _detail(session, source)

    row = HighlightAnalysis(source_analysis_id=source.id)
    session.add(row)
    try:
        session.commit()
        session.refresh(row)
    except IntegrityError:
        # Lost a concurrent trigger race (unique FK): return the winner.
        session.rollback()
        response.status_code = 200
        return _detail(session, source)

    request.app.state.highlight_worker.submit(row.id)
    return _detail(session, source)


@router.get(
    "/projects/{project_id}/sources/{source_id}/highlights",
    response_model=HighlightDetailOut,
)
def get_highlights(
    project_id: str,
    source_id: str,
    session: Session = Depends(get_session),
):
    source = _get_source(session, project_id, source_id)
    return _detail(session, source)


@router.post(
    "/projects/{project_id}/sources/{source_id}/highlights/retry",
    response_model=HighlightDetailOut,
)
def retry_highlights(
    project_id: str,
    source_id: str,
    request: Request,
    session: Session = Depends(get_session),
):
    source = _get_source(session, project_id, source_id)
    row = _get_analysis(session, source.id)
    if not _requeue(session, row):
        raise HTTPException(
            status_code=409,
            detail="Only failed or cancelled highlight analyses can be retried.",
        )
    session.refresh(row)
    request.app.state.highlight_worker.submit(row.id)
    return _detail(session, source)


@router.post(
    "/projects/{project_id}/sources/{source_id}/highlights/cancel",
    response_model=HighlightDetailOut,
)
def cancel_highlights(
    project_id: str,
    source_id: str,
    session: Session = Depends(get_session),
):
    source = _get_source(session, project_id, source_id)
    row = _get_analysis(session, source.id)
    # CAS transitions (Stage 6.2B): QUEUED -> CANCELLED only wins while the
    # row is still QUEUED; otherwise flag a RUNNING row for the worker.
    now = datetime.now(timezone.utc)
    claimed = session.execute(
        update(HighlightAnalysis)
        .where(
            HighlightAnalysis.id == row.id,
            HighlightAnalysis.status == "QUEUED",
        )
        .values(status="CANCELLED", phase="cancelled", finished_at=now)
    )
    if claimed.rowcount != 1:
        session.rollback()
        flagged = session.execute(
            update(HighlightAnalysis)
            .where(
                HighlightAnalysis.id == row.id,
                HighlightAnalysis.status == "RUNNING",
            )
            .values(cancel_requested=True)
        )
        if flagged.rowcount != 1:
            session.rollback()
            raise HTTPException(status_code=409, detail="Highlight analysis is not processing.")
    session.commit()
    session.refresh(row)
    return _detail(session, source)
