"""Durable source-ingestion worker (Stage 6.1).

Mirrors the render JobWorker contract: DB is the source of truth, an
atomic QUEUED->RUNNING claim prevents double execution, unfinished rows
are requeued on startup, and phase checkpoints under ``work/`` make
resume-after-interruption safe (a phase with a valid checkpoint is
never redone). Single worker thread: transcription/scene-detection are
CPU-heavy, so sources are analyzed one at a time.
"""

import json
import logging
import queue
import threading
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy import func, update

from ..models import SourceAnalysis
from . import source_service, transcription
from .ai_service import AiError
from .job_worker import _safe_error

logger = logging.getLogger("e2mc.sources")

PHASES = ("queued", "probing", "extracting_audio", "transcribing", "detecting_scenes", "finalizing")


def _now() -> datetime:
    return datetime.now(timezone.utc)


class _Cancelled(Exception):
    pass


class SourceWorker:
    def __init__(self, session_factory, projects_dir: Path, transcriber=None) -> None:
        self._session_factory = session_factory
        self._projects_dir = projects_dir
        self.transcriber = transcriber
        self._queue: "queue.Queue[str | None]" = queue.Queue()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._recover()
        self._thread = threading.Thread(target=self._run, name="e2mc-source-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._thread is None:
            return
        self._queue.put(None)
        self._thread.join(timeout=30)
        self._thread = None

    def submit(self, source_id: str) -> None:
        self._queue.put(source_id)

    def _recover(self) -> None:
        with self._session_factory() as session:
            unfinished = session.query(SourceAnalysis).filter(
                SourceAnalysis.status.in_(["QUEUED", "RUNNING"])
            ).all()
            for row in unfinished:
                if row.status == "RUNNING":
                    row.status = "QUEUED"
                self._queue.put(row.id)
            session.commit()

    def _run(self) -> None:
        while True:
            source_id = self._queue.get()
            if source_id is None:
                return
            try:
                self._process(source_id)
            except Exception:  # noqa: BLE001 - worker must never die
                traceback.print_exc()

    # -- helpers -------------------------------------------------------

    def _source_dir(self, project_id: str, source_id: str) -> Path:
        return self._projects_dir / project_id / "sources" / source_id

    def _check_cancel(self, session, row: SourceAnalysis) -> None:
        session.refresh(row)
        if row.cancel_requested:
            raise _Cancelled()

    def _set_phase(self, session, row: SourceAnalysis, phase: str) -> None:
        self._check_cancel(session, row)
        row.phase = phase
        session.commit()

    def _fail(self, source_id: str, phase: str, exc: Exception) -> None:
        with self._session_factory() as session:
            row = session.get(SourceAnalysis, source_id)
            if row is None:
                return
            row.status = "FAILED"
            row.phase = phase
            row.error = _safe_error(exc)
            row.finished_at = _now()
            session.commit()
        logger.warning("Source %s failed in phase %s: %s", source_id, phase, _safe_error(exc))

    # -- main pipeline ---------------------------------------------------

    def _process(self, source_id: str) -> None:
        with self._session_factory() as session:
            row = session.get(SourceAnalysis, source_id)
            if row is None:
                return
            claimed = session.execute(
                update(SourceAnalysis)
                .where(SourceAnalysis.id == source_id, SourceAnalysis.status == "QUEUED")
                .values(
                    status="RUNNING",
                    phase="probing",
                    started_at=func.coalesce(SourceAnalysis.started_at, _now()),
                    error=None,
                )
            )
            session.commit()
            if claimed.rowcount != 1:
                return
            project_id = row.project_id
            filename = row.filename
            sha256 = row.sha256
            size_bytes = row.size_bytes

        source_dir = self._source_dir(project_id, source_id)
        work = source_dir / "work"
        source_path = source_dir / filename
        phase = "probing"
        try:
            if not source_service.free_space_ok(
                self._projects_dir, max(100 * 1024 * 1024, size_bytes)
            ):
                raise source_service.SourceIngestError("Insufficient disk space to process this source.")

            with self._session_factory() as session:
                row = session.get(SourceAnalysis, source_id)
                self._check_cancel(session, row)

                # Phase 1: probe
                probe_cp = source_service.read_checkpoint(work / "probe.json")
                if probe_cp and probe_cp.get("sha256") == sha256 and isinstance(probe_cp.get("media"), dict):
                    media = probe_cp["media"]
                else:
                    media = source_service.probe_media(source_path)
                    source_service.write_checkpoint(
                        work / "probe.json", {"sha256": sha256, "media": media}
                    )
                self._set_phase(session, row, "extracting_audio")
                phase = "extracting_audio"

                # Phase 2: audio
                audio_cp = source_service.read_checkpoint(work / "audio.json")
                audio_path = work / "audio.wav"
                if audio_cp and audio_cp.get("sha256") == sha256:
                    pass  # checkpoint stands (skipped or extracted previously)
                elif not media.get("has_audio"):
                    source_service.write_checkpoint(
                        work / "audio.json", {"sha256": sha256, "skipped": True}
                    )
                else:
                    source_service.extract_audio(source_path, audio_path)
                    source_service.write_checkpoint(
                        work / "audio.json", {"sha256": sha256, "skipped": False}
                    )

                self._set_phase(session, row, "transcribing")
                phase = "transcribing"

                # Phase 3: transcription (optional; never blocks completion)
                tr_cp = source_service.read_checkpoint(work / "transcript.json")
                if tr_cp and tr_cp.get("sha256") == sha256 and "status" in tr_cp:
                    transcript = tr_cp
                else:
                    transcript = self._transcribe(row, audio_path, media)
                    source_service.write_checkpoint(
                        work / "transcript.json", {"sha256": sha256, **transcript}
                    )

                self._set_phase(session, row, "detecting_scenes")
                phase = "detecting_scenes"

                # Phase 4: scene detection + thumbnails
                scenes_cp = source_service.read_checkpoint(work / "scenes.json")
                if scenes_cp and scenes_cp.get("sha256") == sha256 and isinstance(scenes_cp.get("scenes"), list):
                    scenes = scenes_cp["scenes"]
                    truncated = bool(scenes_cp.get("truncated"))
                else:
                    scenes, truncated = source_service.detect_scenes(
                        source_path, float(media.get("duration_seconds") or 0)
                    )
                    thumbs_dir = source_dir / "thumbs"
                    for scene in scenes[: source_service.MAX_THUMBNAILS]:
                        name = source_service.make_thumbnail(
                            source_path,
                            scene["start"],
                            thumbs_dir / f"{scene['index']:04d}.jpg",
                        )
                        if name:
                            scene["thumbnail"] = f"thumbs/{name}"
                    source_service.write_checkpoint(
                        work / "scenes.json",
                        {"sha256": sha256, "scenes": scenes, "truncated": truncated},
                    )

                self._set_phase(session, row, "finalizing")
                phase = "finalizing"

                # Phase 5: assemble + atomically finalize
                analysis = self._assemble(
                    row=row,
                    sha256=sha256,
                    size_bytes=size_bytes,
                    media=media,
                    transcript=transcript,
                    scenes=scenes,
                    truncated=truncated,
                )
                row.analysis_json = json.dumps(analysis)
                row.status = "COMPLETED"
                row.phase = "completed"
                row.error = None
                row.finished_at = _now()
                session.commit()

            # Success cleanup: extracted audio is scratch, not source of truth.
            audio_path.unlink(missing_ok=True)
        except _Cancelled:
            with self._session_factory() as session:
                row = session.get(SourceAnalysis, source_id)
                if row is not None:
                    row.status = "CANCELLED"
                    row.phase = "cancelled"
                    row.finished_at = _now()
                    session.commit()
        except Exception as exc:  # noqa: BLE001 - report on the row, keep worker alive
            logger.error("Source %s failed in phase %s: %s", source_id, phase, exc, exc_info=True)
            self._fail(source_id, phase, exc)

    def _transcribe(self, row: SourceAnalysis, audio_path: Path, media: dict) -> dict:
        if self.transcriber is None:
            return {"status": "unavailable", "engine": None, "model": None, "segments": []}
        if not audio_path.is_file():
            return {
                "status": "unavailable",
                "engine": self.transcriber.engine,
                "model": self.transcriber.model,
                "segments": [],
            }
        raw_segments = self.transcriber.transcribe(audio_path)
        if isinstance(raw_segments, dict):
            parsed = raw_segments
        else:
            parsed = {"segments": raw_segments}
        segments = transcription.validate_segments(
            parsed, duration_seconds=float(media.get("duration_seconds") or 0) or None
        )
        return {
            "status": "ok",
            "engine": self.transcriber.engine,
            "model": self.transcriber.model,
            "segments": segments,
        }

    def _assemble(
        self,
        *,
        row: SourceAnalysis,
        sha256: str,
        size_bytes: int,
        media: dict,
        transcript: dict,
        scenes: list[dict],
        truncated: bool,
    ) -> dict:
        import hashlib as _hashlib

        analysis = {
            "schema_version": 1,
            "source": {
                "id": row.id,
                "filename": row.filename,
                "container": media.get("container"),
                "size_bytes": size_bytes,
                "sha256": sha256,
            },
            "media": {
                "duration_seconds": media.get("duration_seconds"),
                "width": media.get("width"),
                "height": media.get("height"),
                "fps": media.get("fps"),
                "video_codec": media.get("video_codec"),
                "audio_codec": media.get("audio_codec"),
                "sample_rate": media.get("sample_rate"),
                "channels": media.get("channels"),
            },
            "transcript": {
                "status": transcript.get("status", "unavailable"),
                "engine": transcript.get("engine"),
                "model": transcript.get("model"),
                "segments": transcript.get("segments", []),
            },
            "scenes": scenes,
            "scenes_truncated": truncated,
            "status": "completed",
            "tools": {
                **source_service.tool_versions(),
                "transcriber": transcript.get("engine"),
                "transcription_model": transcript.get("model"),
            },
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        canonical = json.dumps(analysis, sort_keys=True)
        analysis["analysis_revision"] = _hashlib.sha256(canonical.encode()).hexdigest()
        return analysis
