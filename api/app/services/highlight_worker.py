"""Durable highlight-detection worker (Stage 6.2).

Mirrors the source-ingestion worker contract: DB is the source of truth,
an atomic QUEUED->RUNNING claim prevents double execution, unfinished rows
are requeued on startup, and candidates persist in a single transaction
(old candidates replaced atomically) so a failed run never leaves partial
results visible as completed.
"""

import json
import logging
import math
import queue
import threading
import traceback
from datetime import datetime, timezone

from sqlalchemy import func, update

from ..models import HighlightAnalysis, HighlightCandidate, SourceAnalysis
from . import highlight_service
from .source_service import SourceIngestError
from .source_worker import _friendly_error

logger = logging.getLogger("e2mc.highlights")


def _now() -> datetime:
    return datetime.now(timezone.utc)


class _Cancelled(Exception):
    pass


class HighlightWorker:
    def __init__(self, session_factory, provider=None) -> None:
        self._session_factory = session_factory
        self.provider = provider
        self._queue: "queue.Queue[str | None]" = queue.Queue()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._recover()
        self._thread = threading.Thread(
            target=self._run, name="e2mc-highlight-worker", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        if self._thread is None:
            return
        self._queue.put(None)
        self._thread.join(timeout=30)
        self._thread = None

    def submit(self, highlight_analysis_id: str) -> None:
        self._queue.put(highlight_analysis_id)

    def _recover(self) -> None:
        with self._session_factory() as session:
            unfinished = (
                session.query(HighlightAnalysis)
                .filter(HighlightAnalysis.status.in_(["QUEUED", "RUNNING"]))
                .all()
            )
            for row in unfinished:
                if row.status == "RUNNING":
                    row.status = "QUEUED"
                self._queue.put(row.id)
            session.commit()

    def _run(self) -> None:
        while True:
            analysis_id = self._queue.get()
            if analysis_id is None:
                return
            try:
                self._process(analysis_id)
            except Exception:  # noqa: BLE001 - worker must never die
                traceback.print_exc()

    def _check_cancel(self, session, row: HighlightAnalysis) -> None:
        session.refresh(row)
        if row.cancel_requested:
            raise _Cancelled()

    def _set_phase(self, session, row: HighlightAnalysis, phase: str) -> None:
        self._check_cancel(session, row)
        row.phase = phase
        session.commit()

    def _fail(self, analysis_id: str, phase: str, exc: Exception) -> None:
        with self._session_factory() as session:
            # CAS: never overwrite a terminal/cancelled state with FAILED.
            failed = session.execute(
                update(HighlightAnalysis)
                .where(
                    HighlightAnalysis.id == analysis_id,
                    HighlightAnalysis.status == "RUNNING",
                    HighlightAnalysis.cancel_requested == False,  # noqa: E712
                )
                .values(
                    status="FAILED",
                    phase=phase,
                    error=_friendly_error(exc),
                    finished_at=_now(),
                )
            )
            if failed.rowcount == 1:
                session.commit()
            else:
                session.rollback()
                cancelled = session.execute(
                    update(HighlightAnalysis)
                    .where(
                        HighlightAnalysis.id == analysis_id,
                        HighlightAnalysis.status == "RUNNING",
                    )
                    .values(
                        status="CANCELLED",
                        phase="cancelled",
                        finished_at=_now(),
                    )
                )
                if cancelled.rowcount == 1:
                    session.commit()
        logger.warning(
            "Highlight analysis %s failed in phase %s: %s", analysis_id, phase, exc
        )

    def _process(self, analysis_id: str) -> None:
        with self._session_factory() as session:
            row = session.get(HighlightAnalysis, analysis_id)
            if row is None:
                return
            claimed = session.execute(
                update(HighlightAnalysis)
                .where(
                    HighlightAnalysis.id == analysis_id,
                    HighlightAnalysis.status == "QUEUED",
                )
                .values(
                    status="RUNNING",
                    phase="generating",
                    started_at=func.coalesce(HighlightAnalysis.started_at, _now()),
                    error=None,
                    method=None,
                    ai_refined_count=None,
                    ai_candidate_count=None,
                    note=None,
                )
            )
            session.commit()
            if claimed.rowcount != 1:
                return
            source_id = row.source_analysis_id

        phase = "generating"
        try:
            with self._session_factory() as session:
                row = session.get(HighlightAnalysis, analysis_id)
                self._check_cancel(session, row)
                source = session.get(SourceAnalysis, source_id)
                if source is None or source.status != "COMPLETED" or not source.analysis_json:
                    raise SourceIngestError("Source analysis is not available.")
                try:
                    document = json.loads(source.analysis_json)
                except ValueError as exc:
                    raise SourceIngestError("Source analysis data is invalid.") from exc
                media = document.get("media") or {}
                duration = media.get("duration_seconds")
                if (
                    isinstance(duration, bool)
                    or not isinstance(duration, (int, float))
                    or not math.isfinite(float(duration))
                    or float(duration) <= 0
                ):
                    raise SourceIngestError("Source analysis data is invalid.")
                duration = float(duration)
                transcript_doc = document.get("transcript") or {}
                scenes_doc = document.get("scenes") or []

                note: str | None = None
                candidates: list[dict] = []
                if transcript_doc.get("status") != "ok":
                    note = "Transcript unavailable — highlights need a transcript."
                else:
                    segments = highlight_service.sanitize_segments(
                        transcript_doc.get("segments") or [], duration
                    )
                    if not segments:
                        note = "Transcript is empty — no moments to highlight."
                    else:
                        candidates = highlight_service.generate_candidates(
                            segments, scenes_doc, duration
                        )
                        if not candidates:
                            note = "No passages long enough to form a highlight."

                self._set_phase(session, row, "refining")
                phase = "refining"
                applied = 0
                if candidates and self.provider is not None:
                    applied = highlight_service.refine_with_ai(self.provider, candidates)

                self._set_phase(session, row, "finalizing")
                phase = "finalizing"
                self._validate_candidates(candidates, duration)

                # Atomic replace: old candidates + new state commit together.
                # Completion is CAS-guarded on cancel_requested == False so a
                # cancellation landing after the last phase check cannot be
                # silently overwritten by COMPLETED.
                session.query(HighlightCandidate).filter(
                    HighlightCandidate.highlight_analysis_id == analysis_id
                ).delete(synchronize_session=False)
                for cand in candidates:
                    session.add(
                        HighlightCandidate(
                            highlight_analysis_id=analysis_id,
                            rank=cand["rank"],
                            start_seconds=cand["start_seconds"],
                            end_seconds=cand["end_seconds"],
                            duration_seconds=cand["duration_seconds"],
                            score=cand["score"],
                            component_scores_json=json.dumps(cand["components"]),
                            title=cand["title"][:255],
                            rationale=cand["rationale"],
                            evidence_json=json.dumps(cand["evidence"]),
                            scene_refs_json=json.dumps(cand["scenes"]),
                            standalone=bool(cand["standalone"]),
                        )
                    )
                completed = session.execute(
                    update(HighlightAnalysis)
                    .where(
                        HighlightAnalysis.id == analysis_id,
                        HighlightAnalysis.status == "RUNNING",
                        HighlightAnalysis.cancel_requested == False,  # noqa: E712
                    )
                    .values(
                        status="COMPLETED",
                        phase="completed",
                        method="ai-assisted" if applied > 0 else "deterministic",
                        detector_version=highlight_service.DETECTOR_VERSION,
                        note=note,
                        error=None,
                        ai_refined_count=applied,
                        ai_candidate_count=len(candidates),
                        finished_at=_now(),
                    )
                )
                if completed.rowcount == 1:
                    session.commit()
                else:
                    # Cancellation won the race: discard staged candidates.
                    session.rollback()
                    cancelled = session.execute(
                        update(HighlightAnalysis)
                        .where(
                            HighlightAnalysis.id == analysis_id,
                            HighlightAnalysis.status == "RUNNING",
                        )
                        .values(
                            status="CANCELLED",
                            phase="cancelled",
                            finished_at=_now(),
                        )
                    )
                    if cancelled.rowcount == 1:
                        session.commit()
        except _Cancelled:
            with self._session_factory() as session:
                cancelled = session.execute(
                    update(HighlightAnalysis)
                    .where(
                        HighlightAnalysis.id == analysis_id,
                        HighlightAnalysis.status == "RUNNING",
                    )
                    .values(
                        status="CANCELLED",
                        phase="cancelled",
                        finished_at=_now(),
                    )
                )
                if cancelled.rowcount == 1:
                    session.commit()
        except Exception as exc:  # noqa: BLE001 - report on the row, keep worker alive
            logger.error(
                "Highlight analysis %s failed in phase %s: %s",
                analysis_id,
                phase,
                exc,
                exc_info=True,
            )
            self._fail(analysis_id, phase, exc)

    @staticmethod
    def _validate_candidates(candidates: list[dict], duration: float) -> None:
        for cand in candidates:
            start = cand["start_seconds"]
            end = cand["end_seconds"]
            score = cand["score"]
            if not (0.0 <= start < end <= duration + 0.001):
                raise SourceIngestError("Generated candidate timestamps are invalid.")
            if not (0.0 <= score <= 1.0):
                raise SourceIngestError("Generated candidate scores are invalid.")
