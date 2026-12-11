"""AutomationRun lifecycle and profile snapshots (T2-C).

A run is a durable record of one intended end-to-end automation attempt.
This module owns creation validation and the lifecycle state machine;
it starts no worker and executes nothing — orchestration is a later
stage. Transitions are compare-and-swap updates (WHERE status = the
observed current status), matching the concurrency pattern used by the
stage 6.x workers, so concurrent transitions cannot both succeed.
"""

import json
import re
from typing import Optional

from sqlalchemy import update
from sqlalchemy.orm import Session

from ..models import (
    AUTOMATION_RUN_STATUSES,
    AutomationProfile,
    AutomationRun,
    Project,
    SourceAnalysis,
    utcnow,
)

MAX_SNAPSHOT_BYTES = 16384
ERROR_CODE_PATTERN = re.compile(r"^[a-z0-9_]{1,64}$")
MAX_ERROR_SUMMARY_LENGTH = 2000

TERMINAL_STATUSES = frozenset({"COMPLETED", "CANCELLED"})

# Minimum coherent pipeline lifecycle. FAILED is recoverable via an
# explicit retry transition back to QUEUED; COMPLETED and CANCELLED are
# terminal. Phases mirror statuses (lowercase) except FAILED, which
# keeps the phase it stopped in — the same convention the source/clip
# workers use.
RUN_TRANSITIONS: dict[str, frozenset[str]] = {
    "QUEUED": frozenset({"RESOLVING", "INGESTING", "FAILED", "CANCELLED"}),
    "RESOLVING": frozenset({"INGESTING", "FAILED", "CANCELLED"}),
    "INGESTING": frozenset({"ANALYZING", "FAILED", "CANCELLED"}),
    "ANALYZING": frozenset({"SELECTING", "FAILED", "CANCELLED"}),
    "SELECTING": frozenset({"RENDERING", "FAILED", "CANCELLED"}),
    "RENDERING": frozenset({"QUALITY_CHECK", "FAILED", "CANCELLED"}),
    "QUALITY_CHECK": frozenset({"REVIEW", "FAILED", "CANCELLED"}),
    "REVIEW": frozenset({"COMPLETED", "FAILED", "CANCELLED"}),
    "FAILED": frozenset({"QUEUED"}),
    "COMPLETED": frozenset(),
    "CANCELLED": frozenset(),
}


class AutomationRunError(ValueError):
    """Base for automation-run domain errors."""


class InvalidRunTransitionError(AutomationRunError):
    """Illegal lifecycle transition (including lost CAS races)."""


class RunNotFoundError(LookupError):
    """No automation run with the requested id."""


def _loads(value: str | None, fallback):
    try:
        parsed = json.loads(value) if value else fallback
    except (TypeError, ValueError):
        return fallback
    return parsed if isinstance(parsed, type(fallback)) else fallback


def snapshot_profile(profile: AutomationProfile) -> dict:
    """Freeze a profile's configuration into a run snapshot dict."""
    return {
        "profile_id": profile.id,
        "profile_name": profile.name,
        "schema_version": profile.schema_version,
        "enabled": profile.enabled,
        "outputs": _loads(profile.outputs_json, []),
        "output_counts": _loads(profile.output_counts_json, {}),
        "min_duration_seconds": profile.min_duration_seconds,
        "max_duration_seconds": profile.max_duration_seconds,
        "theme": profile.theme,
        "audience": profile.audience,
        "language": profile.language,
        "edit_profile_ids": _loads(profile.edit_profile_ids_json, []),
    }


def _validate_snapshot(snapshot: dict) -> str:
    if not isinstance(snapshot, dict):
        raise AutomationRunError("config snapshot must be an object")
    try:
        serialized = json.dumps(snapshot, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise AutomationRunError("config snapshot is not JSON-serializable") from exc
    if len(serialized.encode("utf-8")) > MAX_SNAPSHOT_BYTES:
        raise AutomationRunError(f"config snapshot is too large (max {MAX_SNAPSHOT_BYTES} bytes)")
    return serialized


def create_run(
    session: Session,
    *,
    project_id: str,
    profile_id: Optional[str] = None,
    source_analysis_id: Optional[str] = None,
    config_snapshot: Optional[dict] = None,
) -> AutomationRun:
    """Create a QUEUED automation run with a frozen config snapshot.

    Profile/source references must belong to the same project. When no
    snapshot is supplied, one is taken from the referenced profile (or
    {} for ad-hoc runs); later profile edits never alter stored runs.
    """
    if session.get(Project, project_id) is None:
        raise RunNotFoundError(f"Project not found: {project_id}")
    profile = None
    if profile_id is not None:
        profile = session.get(AutomationProfile, profile_id)
        if profile is None or profile.project_id != project_id:
            raise AutomationRunError("Automation profile not found for this project.")
    if source_analysis_id is not None:
        source = session.get(SourceAnalysis, source_analysis_id)
        if source is None or source.project_id != project_id:
            raise AutomationRunError("Source analysis not found for this project.")
    if config_snapshot is None:
        config_snapshot = snapshot_profile(profile) if profile is not None else {}
    run = AutomationRun(
        project_id=project_id,
        profile_id=profile_id,
        source_analysis_id=source_analysis_id,
        status="QUEUED",
        phase="queued",
        config_snapshot_json=_validate_snapshot(config_snapshot),
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _validate_error_fields(to_status: str, error_code, error_summary) -> None:
    if to_status != "FAILED" and (error_code is not None or error_summary is not None):
        raise AutomationRunError("error_code/error_summary are only valid when failing a run")
    if error_code is not None and not ERROR_CODE_PATTERN.fullmatch(error_code):
        raise AutomationRunError("error_code must be a short lowercase identifier")
    if error_summary is not None and len(error_summary) > MAX_ERROR_SUMMARY_LENGTH:
        raise AutomationRunError(f"error_summary is too long (max {MAX_ERROR_SUMMARY_LENGTH} characters)")


def transition_run(
    session: Session,
    run_id: str,
    to_status: str,
    *,
    error_code: Optional[str] = None,
    error_summary: Optional[str] = None,
) -> AutomationRun:
    """Move a run to ``to_status`` if the transition is legal.

    Illegal transitions raise InvalidRunTransitionError and leave the
    row untouched. The update is compare-and-swap on the observed
    current status, so a concurrent transition wins exactly once.
    """
    run = session.get(AutomationRun, run_id)
    if run is None:
        raise RunNotFoundError(f"Automation run not found: {run_id}")
    _validate_error_fields(to_status, error_code, error_summary)
    from_status = run.status
    if to_status not in AUTOMATION_RUN_STATUSES:
        raise InvalidRunTransitionError(f"Unknown automation run status: {to_status!r}")
    if to_status not in RUN_TRANSITIONS.get(from_status, frozenset()):
        raise InvalidRunTransitionError(
            f"Illegal automation run transition {from_status} -> {to_status}."
        )

    now = utcnow()
    values: dict = {"status": to_status, "updated_at": now}
    if to_status != "FAILED":
        values["phase"] = to_status.lower()
    if run.started_at is None and to_status != "QUEUED":
        values["started_at"] = now
    if to_status in TERMINAL_STATUSES or to_status == "FAILED":
        values["finished_at"] = now
    if to_status == "FAILED":
        values["error_code"] = error_code
        values["error_summary"] = error_summary
    if from_status == "FAILED" and to_status == "QUEUED":
        # Explicit retry: reopen the run, count the attempt, clear the
        # previous failure and any stale cancel request.
        values.update(
            {
                "finished_at": None,
                "retry_count": run.retry_count + 1,
                "error_code": None,
                "error_summary": None,
                "cancel_requested": False,
            }
        )

    result = session.execute(
        update(AutomationRun)
        .where(AutomationRun.id == run_id, AutomationRun.status == from_status)
        .values(**values)
    )
    if result.rowcount != 1:
        session.rollback()
        raise InvalidRunTransitionError(
            f"Automation run {run_id} changed concurrently; transition rejected."
        )
    session.commit()
    session.refresh(run)
    return run


def request_cancel(session: Session, run_id: str) -> AutomationRun:
    """Record a cancellation request on a non-terminal run (idempotent)."""
    run = session.get(AutomationRun, run_id)
    if run is None:
        raise RunNotFoundError(f"Automation run not found: {run_id}")
    if run.status in TERMINAL_STATUSES or run.status == "FAILED":
        raise InvalidRunTransitionError(
            f"Cannot request cancellation for a run in status {run.status}."
        )
    result = session.execute(
        update(AutomationRun)
        .where(AutomationRun.id == run_id, AutomationRun.status == run.status)
        .values(cancel_requested=True, updated_at=utcnow())
    )
    if result.rowcount != 1:
        session.rollback()
        raise InvalidRunTransitionError(
            f"Automation run {run_id} changed concurrently; cancel request rejected."
        )
    session.commit()
    session.refresh(run)
    return run
