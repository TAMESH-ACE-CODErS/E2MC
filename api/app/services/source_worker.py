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


import re as _re

_POSIX_PATH_RE = _re.compile(r"/(?:[A-Za-z0-9._-]+/)+[A-Za-z0-9._-]*")


def _friendly_error(exc: Exception) -> str:
    """User-facing source error: sanitized message without the raw
    exception class name (full detail stays in server-side logs)."""
    message = _safe_error(exc)
    prefix = f"{type(exc).__name__}: "
    if message.startswith(prefix):
        message = message[len(prefix) :]
    message = _POSIX_PATH_RE.sub("<path>", message)
    return message.strip() or "Processing failed."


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
            row.error = _friendly_error(exc)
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

            # Configuration fingerprints (Stage 6.1B): each checkpoint is
            # reusable only when its content hash AND producing-configuration
            # fingerprint match; fingerprints chain upstream → downstream.
            probe_fp = source_service.probe_fingerprint(sha256)
            audio_fp = source_service.audio_fingerprint(sha256, probe_fp)
            scenes_fp = source_service.scenes_fingerprint(sha256, probe_fp)
            tr_engine = getattr(self.transcriber, "engine", None) if self.transcriber else None
            tr_model = getattr(self.transcriber, "model", None) if self.transcriber else None
            tr_base = (getattr(self.transcriber, "base_url", "") or "") if self.transcriber else ""
            transcript_fp = source_service.transcript_fingerprint(
                sha256, audio_fp, tr_engine, tr_model, tr_base
            )

            with self._session_factory() as session:
                row = session.get(SourceAnalysis, source_id)
                self._check_cancel(session, row)

                # Phase 1: probe
                media = source_service.load_probe_checkpoint(
                    source_service.read_checkpoint(work / "probe.json"), sha256, probe_fp
                )
                if media is None:
                    media = source_service.probe_media(source_path)
                    source_service.write_checkpoint(
                        work / "probe.json",
                        {"sha256": sha256, "fingerprint": probe_fp, "media": media},
                    )
                duration = float(media["duration_seconds"])
                self._set_phase(session, row, "extracting_audio")
                phase = "extracting_audio"

                # Phase 2: audio
                audio_path = work / "audio.wav"
                skipped = source_service.load_audio_checkpoint(
                    source_service.read_checkpoint(work / "audio.json"), sha256, audio_fp, media
                )
                if skipped is None:
                    skipped = not media.get("has_audio")
                    if not skipped:
                        source_service.extract_audio(source_path, audio_path)
                    source_service.write_checkpoint(
                        work / "audio.json",
                        {"sha256": sha256, "fingerprint": audio_fp, "skipped": skipped},
                    )
                elif not skipped and not audio_path.is_file():
                    # Checkpoint stands but the extracted scratch is gone.
                    source_service.extract_audio(source_path, audio_path)

                self._set_phase(session, row, "transcribing")
                phase = "transcribing"

                # Phase 3: transcription (optional; never blocks completion)
                transcript = source_service.load_transcript_checkpoint(
                    source_service.read_checkpoint(work / "transcript.json"),
                    sha256,
                    transcript_fp,
                    duration,
                )
                if transcript is None:
                    transcript = self._transcribe(row, audio_path, media)
                    source_service.write_checkpoint(
                        work / "transcript.json",
                        {"sha256": sha256, "fingerprint": transcript_fp, **transcript},
                    )

                self._set_phase(session, row, "detecting_scenes")
                phase = "detecting_scenes"

                # Phase 4: scene detection + thumbnails
                loaded_scenes = source_service.load_scenes_checkpoint(
                    source_service.read_checkpoint(work / "scenes.json"),
                    sha256,
                    scenes_fp,
                    duration,
                    source_dir,
                )
                if loaded_scenes is not None:
                    scenes, truncated = loaded_scenes
                else:
                    scenes, truncated = source_service.detect_scenes(source_path, duration)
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
                        {
                            "sha256": sha256,
                            "fingerprint": scenes_fp,
                            "scenes": scenes,
                            "truncated": truncated,
                        },
                    )

                self._set_phase(session, row, "finalizing")
                phase = "finalizing"

                # Re-validate assembled inputs: never mark COMPLETED with
                # incomplete media, invalid scenes, or a bad transcript.
                if (
                    not source_service.validate_media_dict(media)
                    or not source_service.validate_transcript_dict(transcript, duration)
                    or not source_service.validate_scenes_list(scenes, duration, source_dir)
                ):
                    raise source_service.SourceIngestError(
                        "Analysis validation failed: assembled result is incomplete or inconsistent."
                    )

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
                "probe": source_service.PROBE_VERSION,
                "audio_extraction": source_service.AUDIO_EXTRACT_VERSION,
                "scene_detector": source_service.DETECTOR_VERSION,
                "scene_threshold": source_service.SCENE_DIFF_THRESHOLD,
                "scene_width": source_service.SCENE_WIDTH,
            },
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        canonical = json.dumps(analysis, sort_keys=True)
        analysis["analysis_revision"] = _hashlib.sha256(canonical.encode()).hexdigest()
        return analysis
