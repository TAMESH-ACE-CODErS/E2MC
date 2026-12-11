"""Durable clip-generation worker (Stage 6.3).

Mirrors the audited source/highlight worker contracts: DB is the source of
truth, atomic QUEUED->RUNNING claim, startup requeue, cooperative
cancellation (including terminating a running FFmpeg), CAS-guarded
terminal transitions, and atomic publication — a clip file only becomes
the completed output after FFprobe + decode verification succeeds.
"""

import json
import logging
import math
import os
import queue
import shutil
import threading
import traceback
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError

from ..models import ClipJob, ClipQcResult, SourceAnalysis
from . import clip_service, qc_service
from .source_worker import _friendly_error

logger = logging.getLogger("e2mc.clips")

# Engine-reported failures mean the QC pass produced no trustworthy
# analysis. Everything else (pass/warn/incomplete, including malformed
# event sequences) is a completed analysis stored verbatim.
_QC_EXECUTION_FAILURE_CODES = frozenset(
    {
        qc_service.QC_FFMPEG_MISSING,
        qc_service.QC_SPAWN_FAILED,
        qc_service.QC_TIMEOUT,
        qc_service.QC_NONZERO_EXIT,
        qc_service.QC_DETECTION_OVERFLOW,
    }
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _json_safe(value):
    """Coerce a QC report value into something json.dumps always accepts.

    QC reports are plain JSON by contract; this is a backstop so an
    unexpected value can never break persistence. Non-finite floats become
    null rather than invalid JSON tokens.
    """
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return str(value)


def _json_dumps(value, fallback: str) -> str:
    try:
        return json.dumps(_json_safe(value), ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return fallback


def _qc_failure_message(result: dict) -> str | None:
    """Return a client-safe message when the engine could not analyze."""
    failed = [
        finding
        for finding in result.get("findings", [])
        if finding.get("code") in _QC_EXECUTION_FAILURE_CODES
    ]
    if not failed:
        return None
    text = "; ".join(
        str(finding.get("message") or "") for finding in failed
    ).strip()
    if not text:
        text = "QC analysis could not be completed."
    return text[:500]


def _qc_exception_message(exc: Exception) -> str:
    """Client-safe QC failure message (no paths or stack traces)."""
    return f"QC analysis failed ({type(exc).__name__})."


class _Cancelled(Exception):
    pass


class ClipWorker:
    def __init__(self, session_factory, projects_dir: Path) -> None:
        self._session_factory = session_factory
        self._projects_dir = projects_dir
        # Work items are ("clip", clip_job_id) for the render pipeline or
        # ("qc", clip_job_id) for advisory QC on an already-finalized clip.
        self._queue: "queue.Queue[tuple[str, str] | None]" = queue.Queue()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._recover()
        self._thread = threading.Thread(
            target=self._run, name="e2mc-clip-worker", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        if self._thread is None:
            return
        self._queue.put(None)
        self._thread.join(timeout=30)
        self._thread = None

    def submit(self, clip_job_id: str) -> None:
        self._queue.put(("clip", clip_job_id))

    def _recover(self) -> None:
        with self._session_factory() as session:
            unfinished = (
                session.query(ClipJob)
                .filter(ClipJob.status.in_(["QUEUED", "RUNNING"]))
                .all()
            )
            for row in unfinished:
                if row.status == "RUNNING":
                    row.status = "QUEUED"
                self._queue.put(("clip", row.id))
            # QC interrupted after the clip itself finalized: requeue the
            # advisory analysis only. The clip is never re-rendered.
            pending_qc = (
                session.query(ClipQcResult)
                .filter(ClipQcResult.state.in_(["QUEUED", "RUNNING"]))
                .all()
            )
            for qc in pending_qc:
                if qc.state == "RUNNING":
                    qc.state = "QUEUED"
                self._queue.put(("qc", qc.clip_job_id))
            session.commit()

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            kind, identifier = item
            try:
                if kind == "qc":
                    self._run_qc(identifier)
                else:
                    self._process(identifier)
            except Exception:  # noqa: BLE001 - worker must never die
                traceback.print_exc()

    # -- helpers -------------------------------------------------------

    def _job_dir(self, project_id: str, clip_job_id: str) -> Path:
        return self._projects_dir / project_id / "clips" / clip_job_id

    def _is_cancel_requested(self, clip_job_id: str) -> bool:
        with self._session_factory() as session:
            row = session.get(ClipJob, clip_job_id)
            return bool(row is not None and row.cancel_requested)

    def _check_cancel(self, session, row: ClipJob) -> None:
        session.refresh(row)
        if row.cancel_requested:
            raise _Cancelled()

    def _set_phase(self, session, row: ClipJob, phase: str) -> None:
        self._check_cancel(session, row)
        row.phase = phase
        session.commit()

    def _cas_terminal(self, session, clip_job_id: str, *, failed_phase=None, error=None) -> bool:
        """CAS RUNNING -> FAILED (unless cancel requested) or CANCELLED."""
        now = _now()
        if failed_phase is not None:
            done = session.execute(
                update(ClipJob)
                .where(
                    ClipJob.id == clip_job_id,
                    ClipJob.status == "RUNNING",
                    ClipJob.cancel_requested == False,  # noqa: E712
                )
                .values(status="FAILED", phase=failed_phase, error=error, finished_at=now)
            )
            if done.rowcount == 1:
                session.commit()
                return True
            session.rollback()
        cancelled = session.execute(
            update(ClipJob)
            .where(ClipJob.id == clip_job_id, ClipJob.status == "RUNNING")
            .values(status="CANCELLED", phase="cancelled", finished_at=now)
        )
        if cancelled.rowcount == 1:
            session.commit()
            return True
        session.rollback()
        return False

    def _fail(self, clip_job_id: str, phase: str, exc: Exception) -> None:
        with self._session_factory() as session:
            self._cas_terminal(
                session, clip_job_id, failed_phase=phase, error=_friendly_error(exc)
            )
        logger.warning(
            "Clip job %s failed in phase %s: %s", clip_job_id, phase, exc
        )

    # -- main pipeline ---------------------------------------------------

    def _process(self, clip_job_id: str) -> None:
        with self._session_factory() as session:
            row = session.get(ClipJob, clip_job_id)
            if row is None:
                return
            claimed = session.execute(
                update(ClipJob)
                .where(ClipJob.id == clip_job_id, ClipJob.status == "QUEUED")
                .values(
                    status="RUNNING",
                    phase="rendering",
                    started_at=func.coalesce(ClipJob.started_at, _now()),
                    error=None,
                )
            )
            session.commit()
            if claimed.rowcount != 1:
                return
            session.refresh(row)
            project_id = row.project_id
            source_id = row.source_analysis_id
            start = float(row.requested_start)
            end = float(row.requested_end)
            requested_duration = float(row.requested_duration)

        job_dir = self._job_dir(project_id, clip_job_id)
        tmp_path = job_dir / "work" / "render.tmp.mp4"
        final_path = job_dir / "clip.mp4"
        phase = "rendering"
        placed_final = False
        run_qc = False
        try:
            tmp_path.unlink(missing_ok=True)  # stale temp from a crashed attempt

            with self._session_factory() as session:
                row = session.get(ClipJob, clip_job_id)
                self._check_cancel(session, row)
                source = session.get(SourceAnalysis, source_id)
                if source is None or source.status != "COMPLETED" or not source.analysis_json:
                    raise clip_service.ClipRenderError("Source analysis is not available.")
                try:
                    document = json.loads(source.analysis_json)
                except ValueError as exc:
                    raise clip_service.ClipRenderError("Source analysis data is invalid.") from exc
                media = document.get("media") or {}
                duration = media.get("duration_seconds")
                if (
                    isinstance(duration, bool)
                    or not isinstance(duration, (int, float))
                    or not math.isfinite(float(duration))
                    or float(duration) <= 0
                ):
                    raise clip_service.ClipRenderError("Source analysis data is invalid.")
                source_duration = float(duration)
                if not (math.isfinite(start) and math.isfinite(end)) or start < 0 or end <= start:
                    raise clip_service.ClipRenderError("Candidate timestamps are invalid.")
                if end > source_duration + 0.5:
                    raise clip_service.ClipRenderError("Candidate timestamps are invalid.")
                has_audio = bool(media.get("audio_codec"))
                expected_width = media.get("width") if isinstance(media.get("width"), int) else None
                expected_height = media.get("height") if isinstance(media.get("height"), int) else None
                source_path = (
                    self._projects_dir / project_id / "sources" / source_id / source.filename
                )
                if not source_path.is_file():
                    raise clip_service.ClipRenderError("Source file is not available.")

                clip_service.render_clip(
                    source_path=source_path,
                    start=start,
                    end=end,
                    dest_tmp=tmp_path,
                    has_audio=has_audio,
                    should_cancel=lambda: self._is_cancel_requested(clip_job_id),
                    timeout_seconds=clip_service.render_timeout_seconds(requested_duration),
                )

                self._set_phase(session, row, "verifying")
                phase = "verifying"
                info = clip_service.verify_clip(
                    tmp_path,
                    requested_duration=requested_duration,
                    expected_width=expected_width,
                    expected_height=expected_height,
                    has_audio=has_audio,
                )

                self._set_phase(session, row, "finalizing")
                phase = "finalizing"

                # Publish atomically, then CAS-complete. If cancellation won
                # the race, unpublish and persist CANCELLED instead.
                final_path.parent.mkdir(parents=True, exist_ok=True)
                os.replace(tmp_path, final_path)
                placed_final = True
                completed = session.execute(
                    update(ClipJob)
                    .where(
                        ClipJob.id == clip_job_id,
                        ClipJob.status == "RUNNING",
                        ClipJob.cancel_requested == False,  # noqa: E712
                    )
                    .values(
                        status="COMPLETED",
                        phase="completed",
                        output_duration=info["duration_seconds"],
                        output_width=info["width"],
                        output_height=info["height"],
                        container=info["container"],
                        video_codec=info["video_codec"],
                        audio_codec=info["audio_codec"],
                        size_bytes=info["size_bytes"],
                        error=None,
                        finished_at=_now(),
                    )
                )
                if completed.rowcount == 1:
                    # Create the single QC row in the same transaction as
                    # the completion CAS so a crash before QC starts still
                    # leaves a durable QUEUED row for startup recovery.
                    # Only this worker won the CAS, so there is no racer.
                    existing_qc = (
                        session.query(ClipQcResult)
                        .filter(ClipQcResult.clip_job_id == clip_job_id)
                        .first()
                    )
                    if existing_qc is None:
                        session.add(
                            ClipQcResult(
                                clip_job_id=clip_job_id,
                                project_id=project_id,
                                state="QUEUED",
                            )
                        )
                    session.commit()
                    placed_final = False  # ownership transferred to the job
                    run_qc = True
                else:
                    session.rollback()
                    final_path.unlink(missing_ok=True)
                    placed_final = False
                    self._cas_terminal(session, clip_job_id)
        except _Cancelled:
            tmp_path.unlink(missing_ok=True)
            with self._session_factory() as session:
                self._cas_terminal(session, clip_job_id)
        except clip_service.ClipCancelled:
            tmp_path.unlink(missing_ok=True)
            with self._session_factory() as session:
                self._cas_terminal(session, clip_job_id)
        except Exception as exc:  # noqa: BLE001 - report on the row, keep worker alive
            logger.error(
                "Clip job %s failed in phase %s: %s", clip_job_id, phase, exc, exc_info=True
            )
            tmp_path.unlink(missing_ok=True)
            if placed_final:
                final_path.unlink(missing_ok=True)
            self._fail(clip_job_id, phase, exc)
        finally:
            # Remove scratch space; the finalized clip (if any) stays.
            work_dir = tmp_path.parent
            if work_dir.is_dir():
                shutil.rmtree(work_dir, ignore_errors=True)

        if run_qc:
            # Advisory QC runs only after the clip is durably COMPLETED.
            # Its own record/lifecycle is isolated and can never change the
            # clip job state or the published media.
            self._run_qc(clip_job_id)

    # -- advisory QC (Stage 6.4B) ----------------------------------------

    def _qc_path(self, project_id: str, clip_job_id: str) -> Path:
        return self._job_dir(project_id, clip_job_id) / "clip.mp4"

    def _ensure_qc_record(self, clip_job_id: str, project_id: str) -> None:
        """Create this clip's single QC row if it does not exist yet."""
        with self._session_factory() as session:
            existing = (
                session.query(ClipQcResult)
                .filter(ClipQcResult.clip_job_id == clip_job_id)
                .first()
            )
            if existing is not None:
                return
            session.add(
                ClipQcResult(
                    clip_job_id=clip_job_id,
                    project_id=project_id,
                    state="QUEUED",
                )
            )
            try:
                session.commit()
            except IntegrityError:
                # Another worker created the authoritative row first.
                session.rollback()

    def _claim_qc(self, clip_job_id: str) -> bool:
        """Atomically QUEUED -> RUNNING so only one analysis runs per clip."""
        with self._session_factory() as session:
            claimed = session.execute(
                update(ClipQcResult)
                .where(
                    ClipQcResult.clip_job_id == clip_job_id,
                    ClipQcResult.state == "QUEUED",
                )
                .values(
                    state="RUNNING",
                    started_at=func.coalesce(ClipQcResult.started_at, _now()),
                    error=None,
                )
            )
            session.commit()
            return claimed.rowcount == 1

    def _store_qc_result(
        self, clip_job_id: str, result: dict, *, state: str, error: str | None
    ) -> bool:
        """Persist a completed analysis, guarded by the RUNNING state."""
        with self._session_factory() as session:
            stored = session.execute(
                update(ClipQcResult)
                .where(
                    ClipQcResult.clip_job_id == clip_job_id,
                    ClipQcResult.state == "RUNNING",
                )
                .values(
                    state=state,
                    status=result.get("status"),
                    qc_version=result.get("version"),
                    findings_json=_json_dumps(result.get("findings", []), "[]"),
                    measured_json=_json_dumps(result.get("measured", {}), "{}"),
                    error=error,
                    finished_at=_now(),
                )
            )
            session.commit()
            return stored.rowcount == 1

    def _store_qc_failure(self, clip_job_id: str, message: str) -> bool:
        """Record an execution failure without touching any prior result."""
        try:
            with self._session_factory() as session:
                stored = session.execute(
                    update(ClipQcResult)
                    .where(
                        ClipQcResult.clip_job_id == clip_job_id,
                        ClipQcResult.state == "RUNNING",
                    )
                    .values(state="FAILED", error=message[:500], finished_at=_now())
                )
                session.commit()
                return stored.rowcount == 1
        except Exception as exc:  # noqa: BLE001 - recovery will requeue
            logger.error("Could not record QC failure for clip job %s: %s", clip_job_id, exc)
            return False

    def _run_qc(self, clip_job_id: str) -> None:
        """Analyze an already-finalized clip and persist the advisory result.

        Every failure mode is contained here: the clip job is COMPLETED and
        the media is published before this method runs, so QC can never
        change the clip lifecycle, delete the clip, or trigger a re-render.
        """
        try:
            with self._session_factory() as session:
                row = session.get(ClipJob, clip_job_id)
                if row is None or row.status != "COMPLETED":
                    return
                project_id = row.project_id

            self._ensure_qc_record(clip_job_id, project_id)
            if not self._claim_qc(clip_job_id):
                return

            path = self._qc_path(project_id, clip_job_id)
            if not path.is_file() or path.stat().st_size == 0:
                self._store_qc_failure(
                    clip_job_id, "Finalized clip file is not available for QC."
                )
                return

            try:
                result = qc_service.analyze_clip(path)
            except Exception as exc:  # noqa: BLE001 - advisory only
                logger.warning(
                    "QC analysis failed for clip job %s: %s", clip_job_id, exc
                )
                self._store_qc_failure(clip_job_id, _qc_exception_message(exc))
                return

            error = _qc_failure_message(result)
            state = "FAILED" if error is not None else "COMPLETED"
            try:
                self._store_qc_result(clip_job_id, result, state=state, error=error)
            except Exception as exc:  # noqa: BLE001 - row stays RUNNING -> recovery
                logger.error(
                    "Could not persist QC result for clip job %s: %s", clip_job_id, exc
                )
        except Exception as exc:  # noqa: BLE001 - QC must never break clips
            logger.error("QC orchestration failed for clip job %s: %s", clip_job_id, exc)
