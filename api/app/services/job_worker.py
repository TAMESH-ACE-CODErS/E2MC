"""Durable-enough job worker: DB is the source of truth, Stage 0 checkpoints enable resume.

Supported deployment: one API/worker process per database. The atomic claim below
prevents double execution, but queue recovery is still designed for a single process.
"""

import json
import logging
import queue
import re
import threading
import traceback
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, update

from ..models import Job, Project
from . import render_service

logger = logging.getLogger("e2mc.jobs")

_ABS_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s'\"]+")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _media_ref(projects_dir: Path, path_str: str) -> str:
    """Store a /media-relative reference when the file lives under the projects dir."""
    try:
        return Path(path_str).resolve().relative_to(projects_dir.resolve()).as_posix()
    except ValueError:
        return path_str


def _safe_error(exc: Exception) -> str:
    """Client-facing error: reason only, absolute paths redacted."""
    raw = str(exc).strip()
    first_line = raw.splitlines()[0] if raw else ""
    first_line = _ABS_PATH_RE.sub("<path>", first_line)
    message = f"{type(exc).__name__}: {first_line}" if first_line else type(exc).__name__
    return message[:500]


class JobWorker:
    def __init__(self, session_factory, projects_dir: Path) -> None:
        self._session_factory = session_factory
        self._projects_dir = projects_dir
        self._queue: "queue.Queue[str | None]" = queue.Queue()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._recover()
        self._thread = threading.Thread(target=self._run, name="e2mc-job-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._thread is None:
            return
        self._queue.put(None)
        self._thread.join(timeout=30)
        self._thread = None

    def submit(self, job_id: str) -> None:
        self._queue.put(job_id)

    def _recover(self) -> None:
        """Requeue unfinished jobs after a restart; Stage 0 checkpoints make resume safe."""
        with self._session_factory() as session:
            unfinished = session.query(Job).filter(Job.status.in_(["QUEUED", "RUNNING"])).all()
            for job in unfinished:
                if job.status == "RUNNING":
                    job.status = "QUEUED"
                self._queue.put(job.id)
            session.commit()

    def _run(self) -> None:
        while True:
            job_id = self._queue.get()
            if job_id is None:
                return
            try:
                self._process(job_id)
            except Exception:  # noqa: BLE001 - worker must never die
                traceback.print_exc()

    def _process(self, job_id: str) -> None:
        with self._session_factory() as session:
            job = session.get(Job, job_id)
            if job is None:
                return
            project = session.get(Project, job.project_id)
            if project is None:
                job.status = "FAILED"
                job.error = "Project no longer exists."
                job.finished_at = _now()
                session.commit()
                return
            document = json.loads(project.document_json)
            project_id = project.id

            # Atomic claim: only the winner of QUEUED -> RUNNING may render.
            claimed = session.execute(
                update(Job)
                .where(Job.id == job_id, Job.status == "QUEUED")
                .values(status="RUNNING", started_at=func.coalesce(Job.started_at, _now()), error=None)
            )
            session.commit()
            if claimed.rowcount != 1:
                return

        project_dir = self._projects_dir / project_id
        try:
            result = render_service.render_project(project_id, project_dir, document, job_id=job_id)
        except Exception as exc:  # noqa: BLE001 - report render failures on the job
            logger.error("Render job %s failed: %s", job_id, exc, exc_info=True)
            with self._session_factory() as session:
                job = session.get(Job, job_id)
                if job is not None:
                    job.status = "FAILED"
                    job.error = _safe_error(exc)
                    job.finished_at = _now()
                    session.commit()
        else:
            with self._session_factory() as session:
                job = session.get(Job, job_id)
                if job is not None:
                    job.status = "COMPLETED"
                    job.output_documentary = _media_ref(self._projects_dir, result.documentary)
                    job.output_short = _media_ref(self._projects_dir, result.short)
                    job.finished_at = _now()
                    session.commit()
