"""Automation-profile endpoints (T2-B).

Profiles are saved settings only: creating, editing, or deleting one
starts no work and produces no content. Execution orchestration is a
later stage. All access is scoped through the parent project.
"""

import json

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from ..deps import get_session
from ..models import AutomationProfile
from ..schemas import AutomationProfileCreate, AutomationProfileOut, AutomationProfileUpdate
from .sources import _get_project

router = APIRouter(prefix="/api", tags=["automation-profiles"])


def _loads(value: str | None, fallback):
    try:
        parsed = json.loads(value) if value else fallback
    except (TypeError, ValueError):
        return fallback
    return parsed if isinstance(parsed, type(fallback)) else fallback


def _out(row: AutomationProfile) -> AutomationProfileOut:
    return AutomationProfileOut(
        id=row.id,
        project_id=row.project_id,
        name=row.name,
        description=row.description,
        enabled=row.enabled,
        outputs=_loads(row.outputs_json, []),
        output_counts=_loads(row.output_counts_json, {}),
        min_duration_seconds=row.min_duration_seconds,
        max_duration_seconds=row.max_duration_seconds,
        theme=row.theme,
        audience=row.audience,
        language=row.language,
        edit_profile_ids=_loads(row.edit_profile_ids_json, []),
        schema_version=row.schema_version,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _get_profile(session: Session, project_id: str, profile_id: str) -> AutomationProfile:
    project = _get_project(session, project_id)
    row = (
        session.query(AutomationProfile)
        .filter(AutomationProfile.id == profile_id, AutomationProfile.project_id == project.id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Automation profile not found.")
    return row


@router.post(
    "/projects/{project_id}/automation-profiles",
    response_model=AutomationProfileOut,
    status_code=201,
)
def create_profile(
    project_id: str,
    payload: AutomationProfileCreate,
    session: Session = Depends(get_session),
):
    project = _get_project(session, project_id)
    row = AutomationProfile(
        project_id=project.id,
        name=payload.name,
        description=payload.description,
        enabled=payload.enabled,
        outputs_json=json.dumps(payload.outputs),
        output_counts_json=json.dumps(payload.output_counts),
        min_duration_seconds=payload.min_duration_seconds,
        max_duration_seconds=payload.max_duration_seconds,
        theme=payload.theme,
        audience=payload.audience,
        language=payload.language,
        edit_profile_ids_json=json.dumps(payload.edit_profile_ids),
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return _out(row)


@router.get(
    "/projects/{project_id}/automation-profiles", response_model=list[AutomationProfileOut]
)
def list_profiles(project_id: str, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    rows = (
        session.query(AutomationProfile)
        .filter(AutomationProfile.project_id == project.id)
        .order_by(AutomationProfile.created_at, AutomationProfile.id)
        .all()
    )
    return [_out(row) for row in rows]


@router.get(
    "/projects/{project_id}/automation-profiles/{profile_id}",
    response_model=AutomationProfileOut,
)
def get_profile(
    project_id: str,
    profile_id: str,
    session: Session = Depends(get_session),
):
    return _out(_get_profile(session, project_id, profile_id))


@router.patch(
    "/projects/{project_id}/automation-profiles/{profile_id}",
    response_model=AutomationProfileOut,
)
def update_profile(
    project_id: str,
    profile_id: str,
    payload: AutomationProfileUpdate,
    session: Session = Depends(get_session),
):
    row = _get_profile(session, project_id, profile_id)
    provided = payload.model_fields_set

    # Duration bounds are validated on the merged record: a patch may
    # tighten one bound against the stored other bound.
    effective_min = (
        payload.min_duration_seconds if "min_duration_seconds" in provided else row.min_duration_seconds
    )
    effective_max = (
        payload.max_duration_seconds if "max_duration_seconds" in provided else row.max_duration_seconds
    )
    if (
        effective_min is not None
        and effective_max is not None
        and effective_min > effective_max
    ):
        raise HTTPException(
            status_code=422,
            detail="min_duration_seconds must not exceed max_duration_seconds.",
        )

    if "name" in provided:
        row.name = payload.name
    if "description" in provided:
        row.description = payload.description
    if "enabled" in provided:
        row.enabled = payload.enabled
    if "outputs" in provided:
        row.outputs_json = json.dumps(payload.outputs)
    if "output_counts" in provided:
        row.output_counts_json = json.dumps(payload.output_counts)
    if "min_duration_seconds" in provided:
        row.min_duration_seconds = payload.min_duration_seconds
    if "max_duration_seconds" in provided:
        row.max_duration_seconds = payload.max_duration_seconds
    if "theme" in provided:
        row.theme = payload.theme
    if "audience" in provided:
        row.audience = payload.audience
    if "language" in provided:
        row.language = payload.language
    if "edit_profile_ids" in provided:
        row.edit_profile_ids_json = json.dumps(payload.edit_profile_ids)
    session.commit()
    session.refresh(row)
    return _out(row)


@router.delete(
    "/projects/{project_id}/automation-profiles/{profile_id}", status_code=204
)
def delete_profile(
    project_id: str,
    profile_id: str,
    session: Session = Depends(get_session),
):
    row = _get_profile(session, project_id, profile_id)
    session.delete(row)
    session.commit()
    return Response(status_code=204)
