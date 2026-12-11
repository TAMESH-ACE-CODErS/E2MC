"""Source video ingestion endpoints (Stage 6.1).

Uploads stream through the dedicated middleware exemption (aggregate byte
cap counted during receive); this router independently enforces the
per-file cap while spooling to disk, hashes content for deduplication,
and leaves all processing to the source worker.
"""

import hashlib
import json
import os
import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException

from ..deps import get_session
from ..models import Project, SourceAnalysis
from ..schemas import SourceDetailOut, SourceSummaryOut

router = APIRouter(prefix="/api", tags=["sources"])

_CHUNK = 1024 * 1024


def _get_project(session: Session, project_id: str) -> Project:
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    return project


def _get_source(session: Session, project_id: str, source_id: str) -> SourceAnalysis:
    project = _get_project(session, project_id)
    row = (
        session.query(SourceAnalysis)
        .filter(SourceAnalysis.id == source_id, SourceAnalysis.project_id == project.id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Source not found.")
    return row


def _summary(row: SourceAnalysis) -> SourceSummaryOut:
    analysis = json.loads(row.analysis_json) if row.analysis_json else {}
    media = analysis.get("media") or {}
    try:
        provider_metadata = json.loads(row.provider_metadata_json or "{}")
    except (TypeError, ValueError):
        provider_metadata = {}
    if not isinstance(provider_metadata, dict):
        provider_metadata = {}
    return SourceSummaryOut(
        id=row.id,
        filename=row.filename,
        size_bytes=row.size_bytes,
        sha256=row.sha256,
        status=row.status,
        phase=row.phase,
        duration_seconds=media.get("duration_seconds"),
        width=media.get("width"),
        height=media.get("height"),
        transcript_status=(analysis.get("transcript") or {}).get("status"),
        transcript_segments=len((analysis.get("transcript") or {}).get("segments") or [])
        if analysis
        else None,
        scene_count=len(analysis.get("scenes") or []) if analysis else None,
        error=row.error,
        # Pre-T2 rows have NULL origin_type and read as local uploads.
        origin_type=row.origin_type or "local_upload",
        provider=row.provider,
        provider_id=row.provider_id,
        submitted_url=row.submitted_url,
        resolved_url=row.resolved_url,
        rights_basis=row.rights_basis,
        rights_confirmed_at=row.rights_confirmed_at,
        provider_metadata=provider_metadata,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def sources_dir(projects_dir: Path, project_id: str) -> Path:
    return projects_dir / project_id / "sources"


def _find_by_hash(session: Session, project_id: str, sha256: str):
    return (
        session.query(SourceAnalysis)
        .filter(SourceAnalysis.project_id == project_id, SourceAnalysis.sha256 == sha256)
        .first()
    )


@router.post(
    "/projects/{project_id}/sources", response_model=SourceSummaryOut, status_code=201
)
async def upload_source(
    project_id: str,
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
):
    project = _get_project(session, project_id)
    settings = request.app.state.settings
    max_bytes = settings.max_source_bytes

    # Strict multipart contract (Stage 6.1B): exactly one file part named
    # "file" and no other fields. The aggregate body cap remains enforced
    # by middleware during receive; Starlette spools parts to disk bounded
    # by that cap, and the per-file cap is re-enforced while copying below.
    try:
        form = await request.form(max_files=1, max_fields=32)
    except MultiPartException:
        raise HTTPException(status_code=400, detail="Invalid multipart upload.")

    try:
        unexpected = [key for key in form.keys() if key != "file"]
        files = [value for value in form.getlist("file") if isinstance(value, UploadFile)]
        if unexpected:
            raise HTTPException(status_code=422, detail="Unexpected form fields are not allowed.")
        if len(files) != 1:
            raise HTTPException(status_code=422, detail="Exactly one video file is required.")
        file = files[0]

        safe_name = Path(file.filename or "").name.strip()[:255] or "source"
        staging_dir = sources_dir(settings.projects_dir, project.id) / f".staging-{uuid.uuid4().hex}"
        staging_dir.mkdir(parents=True, exist_ok=True)
        staging_path = staging_dir / safe_name

        digest = hashlib.sha256()
        total = 0
        try:
            with staging_path.open("wb") as out:
                while True:
                    chunk = await file.read(_CHUNK)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise HTTPException(
                            status_code=413,
                            detail=f"Source file too large (limit {max_bytes} bytes).",
                        )
                    digest.update(chunk)
                    out.write(chunk)
        except BaseException:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise

        if total == 0:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise HTTPException(status_code=422, detail="Uploaded file is empty.")

        sha256 = digest.hexdigest()
        existing = _find_by_hash(session, project.id, sha256)
        if existing is not None:
            shutil.rmtree(staging_dir, ignore_errors=True)
            response.status_code = 200
            return _summary(existing)

        source_id = uuid.uuid4().hex
        final_dir = sources_dir(settings.projects_dir, project.id) / source_id
        final_dir.mkdir(parents=True, exist_ok=True)
        os.replace(staging_path, final_dir / safe_name)
        shutil.rmtree(staging_dir, ignore_errors=True)

        row = SourceAnalysis(
            id=source_id,
            project_id=project.id,
            filename=safe_name,
            size_bytes=total,
            sha256=sha256,
            origin_type="local_upload",
        )
        session.add(row)
        try:
            session.commit()
            session.refresh(row)
        except IntegrityError:
            # Lost a concurrent dedup race (unique index): discard our copy
            # and return the winner's record.
            session.rollback()
            shutil.rmtree(final_dir, ignore_errors=True)
            winner = _find_by_hash(session, project.id, sha256)
            if winner is not None:
                response.status_code = 200
                return _summary(winner)
            raise HTTPException(status_code=500, detail="Could not record the uploaded source.")
        except Exception:
            session.rollback()
            shutil.rmtree(final_dir, ignore_errors=True)
            raise HTTPException(status_code=500, detail="Could not record the uploaded source.")

        request.app.state.source_worker.submit(source_id)
        return _summary(row)
    finally:
        await form.close()


@router.get("/projects/{project_id}/sources", response_model=list[SourceSummaryOut])
def list_sources(project_id: str, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    rows = (
        session.query(SourceAnalysis)
        .filter(SourceAnalysis.project_id == project.id)
        .order_by(SourceAnalysis.created_at.desc())
        .all()
    )
    return [_summary(r) for r in rows]


@router.get("/projects/{project_id}/sources/{source_id}", response_model=SourceDetailOut)
def get_source(project_id: str, source_id: str, session: Session = Depends(get_session)):
    row = _get_source(session, project_id, source_id)
    summary = _summary(row)
    return SourceDetailOut(
        **summary.model_dump(),
        analysis=json.loads(row.analysis_json) if row.analysis_json else None,
    )


@router.post("/projects/{project_id}/sources/{source_id}/cancel", response_model=SourceSummaryOut)
def cancel_source(
    project_id: str, source_id: str, session: Session = Depends(get_session)
):
    row = _get_source(session, project_id, source_id)
    if row.status == "QUEUED":
        row.status = "CANCELLED"
        row.phase = "cancelled"
    elif row.status == "RUNNING":
        row.cancel_requested = True
    else:
        raise HTTPException(status_code=409, detail="Source is not processing.")
    session.commit()
    session.refresh(row)
    return _summary(row)


@router.post("/projects/{project_id}/sources/{source_id}/retry", response_model=SourceSummaryOut)
def retry_source(
    project_id: str,
    source_id: str,
    request: Request,
    session: Session = Depends(get_session),
):
    row = _get_source(session, project_id, source_id)
    # Conditional transition (Stage 6.1B): exactly one concurrent retry wins;
    # losers observe rowcount 0 and receive a conflict.
    claimed = session.execute(
        update(SourceAnalysis)
        .where(
            SourceAnalysis.id == row.id,
            SourceAnalysis.status.in_(["FAILED", "CANCELLED"]),
        )
        .values(
            status="QUEUED",
            phase="queued",
            error=None,
            cancel_requested=False,
            finished_at=None,
        )
    )
    session.commit()
    if claimed.rowcount != 1:
        raise HTTPException(status_code=409, detail="Only failed or cancelled sources can be retried.")
    session.refresh(row)
    request.app.state.source_worker.submit(row.id)
    return _summary(row)
