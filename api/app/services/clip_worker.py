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

from ..models import ClipJob, SourceAnalysis
from . import clip_service
from .source_worker import _friendly_error

logger = logging.getLogger("e2mc.clips")


def _now() -> datetime:
    return datetime.now(timezone.utc)


class _Cancelled(Exception):
    pass


class ClipWorker:
    def __init__(self, session_factory, projects_dir: Path) -> None:
        self._session_factory = session_factory
        self._projects_dir = projects_dir
        self._queue: "queue.Queue[str | None]" = queue.Queue()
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
        self._queue.put(clip_job_id)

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
                self._queue.put(row.id)
            session.commit()

    def _run(self) -> None:
        while True:
            clip_job_id = self._queue.get()
            if clip_job_id is None:
                return
            try:
                self._process(clip_job_id)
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
                    session.commit()
                    placed_final = False  # ownership transferred to the job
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
