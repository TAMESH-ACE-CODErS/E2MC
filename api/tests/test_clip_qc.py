"""Stage 6.4B: durable QC results and clip-worker integration.

QC is advisory: these tests pin that a persisted QC record is additive,
one-per-clip, recoverable, and can never change the clip job lifecycle or
the finalized media.
"""

import json
import shutil
import sqlite3
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError

from api.app.db import Base, build_engine, build_session_factory
from api.app.main import create_app
from api.app.models import (
    ClipJob,
    ClipQcResult,
    HighlightAnalysis,
    HighlightCandidate,
    Project,
    SourceAnalysis,
)
from api.app.services import clip_worker, qc_service
from e2mc.render.ffmpeg import get_ffmpeg


# --- media + seeding helpers ------------------------------------------------


@pytest.fixture(scope="module")
def qc_media(tmp_path_factory):
    """A real moving source and a real short finalized clip."""
    out = tmp_path_factory.mktemp("clip-qc-media")
    ffmpeg = get_ffmpeg()
    source = out / "source.mp4"
    clip = out / "clip.mp4"
    commands = [
        (
            [
                ffmpeg, "-y",
                "-f", "lavfi", "-i", "testsrc=s=160x120:r=10:d=10",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:d=10",
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-c:a", "aac", "-shortest", str(source),
            ],
            source,
        ),
        (
            [
                ffmpeg, "-y",
                "-f", "lavfi", "-i", "testsrc=s=160x120:r=10:d=4",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:d=4",
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-c:a", "aac", "-shortest", str(clip),
            ],
            clip,
        ),
    ]
    import subprocess

    for cmd, path in commands:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        assert result.returncode == 0, result.stderr[-1000:]
        assert path.is_file()
    return {"source": source, "clip": clip}


def _new_id() -> str:
    return uuid.uuid4().hex


def _seed_clip(
    session,
    settings,
    media,
    *,
    clip_status="COMPLETED",
    with_source=True,
    with_clip=True,
    qc_state=None,
    start=1.0,
    end=5.0,
):
    """Insert an isolated project/source/highlight/candidate/clip chain."""
    project = Project(id=_new_id(), name="QC Project", document_json="{}")
    source = SourceAnalysis(
        id=_new_id(),
        project_id=project.id,
        status="COMPLETED",
        phase="completed",
        filename="source.mp4",
        sha256="0" * 64,
        analysis_json=json.dumps(
            {
                "media": {
                    "duration_seconds": 10.0,
                    "width": 160,
                    "height": 120,
                    "audio_codec": "aac",
                }
            }
        ),
    )
    analysis = HighlightAnalysis(
        id=_new_id(), source_analysis_id=source.id, status="COMPLETED", phase="completed"
    )
    candidate = HighlightCandidate(
        id=_new_id(),
        highlight_analysis_id=analysis.id,
        rank=1,
        start_seconds=start,
        end_seconds=end,
        duration_seconds=end - start,
        score=1.0,
        title="Candidate",
    )
    completed = clip_status == "COMPLETED"
    job = ClipJob(
        id=_new_id(),
        project_id=project.id,
        source_analysis_id=source.id,
        highlight_analysis_id=analysis.id,
        candidate_id=candidate.id,
        profile="original",
        status=clip_status,
        phase="completed" if completed else "rendering",
        candidate_title="Candidate",
        requested_start=start,
        requested_end=end,
        requested_duration=end - start,
        output_duration=(end - start) if completed else None,
        output_width=160 if completed else None,
        output_height=120 if completed else None,
        container="mov,mp4,m4a,3gp,3g2,mj2" if completed else None,
        video_codec="h264" if completed else None,
        audio_codec="aac" if completed else None,
        size_bytes=media["clip"].stat().st_size if completed else None,
    )
    session.add_all([project, source, analysis, candidate])
    session.commit()
    # ClipJob has no ORM relationship to its parents, so flush them first to
    # keep the foreign keys valid under PRAGMA foreign_keys=ON.
    session.add(job)
    session.commit()

    project_dir = settings.projects_dir / project.id
    source_dir = project_dir / "sources" / source.id
    clip_dir = project_dir / "clips" / job.id
    source_dir.mkdir(parents=True, exist_ok=True)
    clip_dir.mkdir(parents=True, exist_ok=True)
    if with_source:
        shutil.copy2(media["source"], source_dir / "source.mp4")
    if with_clip:
        shutil.copy2(media["clip"], clip_dir / "clip.mp4")

    if qc_state is not None:
        session.add(
            ClipQcResult(clip_job_id=job.id, project_id=project.id, state=qc_state)
        )
        session.commit()

    return {
        "project": project,
        "source": source,
        "analysis": analysis,
        "candidate": candidate,
        "job": job,
        "clip_path": clip_dir / "clip.mp4",
        "source_path": source_dir / "source.mp4",
    }


def _measured():
    return {
        "duration_seconds": 4.0,
        "has_audio": True,
        "audio": {"present": True, "mean_db": -21.0, "peak_db": -17.0},
        "black_segments": [],
        "frozen_segments": [],
        "silence_segments": [],
    }


def _qc_result(status="pass", findings=None, measured=None, version=None):
    return {
        "version": version or qc_service.QC_VERSION,
        "status": status,
        "incomplete": status == "incomplete",
        "findings": list(findings or []),
        "measured": dict(measured or _measured()),
    }


def _fake_analyze(result, calls=None):
    def fake(path):
        if calls is not None:
            calls.append(Path(path))
        return result

    return fake


def _qc_row(session_factory, clip_job_id):
    with session_factory() as session:
        return (
            session.query(ClipQcResult)
            .filter(ClipQcResult.clip_job_id == clip_job_id)
            .one_or_none()
        )


def _job_row(session_factory, clip_job_id):
    with session_factory() as session:
        return session.get(ClipJob, clip_job_id)


def _wait_qc(session_factory, clip_job_id, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        row = _qc_row(session_factory, clip_job_id)
        if row is not None and row.state in ("COMPLETED", "FAILED"):
            return row
        time.sleep(0.2)
    raise AssertionError(f"QC record did not finish: {_qc_row(session_factory, clip_job_id)}")


# --- persistence ------------------------------------------------------------


def test_qc_record_one_to_one_and_ownership(client, settings, qc_media, monkeypatch):
    with client.app.state.session_factory() as session:
        seeded = _seed_clip(session, settings, qc_media)
    job_id = seeded["job"].id
    monkeypatch.setattr(
        clip_worker.qc_service, "analyze_clip", _fake_analyze(_qc_result("pass"))
    )

    client.app.state.clip_worker._run_qc(job_id)

    with client.app.state.session_factory() as session:
        rows = session.query(ClipQcResult).filter_by(clip_job_id=job_id).all()
        assert len(rows) == 1
        row = rows[0]
        assert row.project_id == seeded["project"].id
        assert row.state == "COMPLETED"
        assert row.status == "pass"
        assert row.qc_version == qc_service.QC_VERSION
        assert json.loads(row.findings_json) == []
        assert json.loads(row.measured_json)["duration_seconds"] == 4.0
        assert row.error is None
        assert row.started_at is not None and row.finished_at is not None

        # One authoritative row per clip job.
        session.add(
            ClipQcResult(
                clip_job_id=job_id,
                project_id=seeded["project"].id,
                state="QUEUED",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_qc_result_survives_restart(client, settings, qc_media, monkeypatch):
    with client.app.state.session_factory() as session:
        seeded = _seed_clip(session, settings, qc_media)
    job_id = seeded["job"].id
    monkeypatch.setattr(
        clip_worker.qc_service, "analyze_clip", _fake_analyze(_qc_result("warn"))
    )
    client.app.state.clip_worker._run_qc(job_id)

    # A fresh application/engine over the same database sees the row.
    create_app(settings)
    engine = build_engine(settings)
    factory = build_session_factory(engine)
    row = _qc_row(factory, job_id)
    assert row is not None and row.state == "COMPLETED" and row.status == "warn"


def test_qc_cascade_delete_with_clip_job(client, settings, qc_media, monkeypatch):
    with client.app.state.session_factory() as session:
        seeded = _seed_clip(session, settings, qc_media)
    job_id = seeded["job"].id
    monkeypatch.setattr(
        clip_worker.qc_service, "analyze_clip", _fake_analyze(_qc_result("pass"))
    )
    client.app.state.clip_worker._run_qc(job_id)

    with client.app.state.session_factory() as session:
        session.execute(delete(ClipJob).where(ClipJob.id == job_id))
        session.commit()
        assert session.query(ClipQcResult).filter_by(clip_job_id=job_id).count() == 0


def test_qc_state_transitions(client, settings, qc_media, monkeypatch):
    with client.app.state.session_factory() as session:
        seeded = _seed_clip(session, settings, qc_media)
    job_id = seeded["job"].id
    worker = client.app.state.clip_worker
    factory = client.app.state.session_factory
    monkeypatch.setattr(
        clip_worker.qc_service, "analyze_clip", _fake_analyze(_qc_result("pass"))
    )

    worker._ensure_qc_record(job_id, seeded["project"].id)
    row = _qc_row(factory, job_id)
    assert row.state == "QUEUED" and row.started_at is None

    assert worker._claim_qc(job_id) is True
    row = _qc_row(factory, job_id)
    assert row.state == "RUNNING" and row.started_at is not None
    # A second claim cannot duplicate the analysis.
    assert worker._claim_qc(job_id) is False

    assert worker._store_qc_result(job_id, _qc_result("pass"), state="COMPLETED", error=None)
    row = _qc_row(factory, job_id)
    assert row.state == "COMPLETED" and row.finished_at is not None


def test_qc_json_serialization_backstop():
    payload = {
        "nan": float("nan"),
        "inf": float("inf"),
        "nested": {"neg": float("-inf"), "ok": 1.5},
        "set": {1, 2},
    }
    encoded = clip_worker._json_dumps(payload, "{}")
    decoded = json.loads(encoded)
    assert decoded["nan"] is None
    assert decoded["inf"] is None
    assert decoded["nested"]["neg"] is None
    assert decoded["nested"]["ok"] == 1.5
    assert isinstance(decoded["set"], str)


def test_existing_database_gains_qc_table(settings):
    create_app(settings)
    db_path = settings.data_dir / "test.db"
    con = sqlite3.connect(str(db_path))
    con.execute("DROP TABLE clip_qc_results")
    con.execute(
        "INSERT INTO projects (id,name,description,status,document_json,created_at,updated_at) "
        "VALUES ('keepqc','Keep','','ACTIVE','{}','2026-01-01','2026-01-01')"
    )
    con.commit()
    con.close()

    create_app(settings)

    con = sqlite3.connect(str(db_path))
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    kept = con.execute("SELECT COUNT(*) FROM projects WHERE id='keepqc'").fetchone()[0]
    con.close()
    assert "clip_qc_results" in tables
    assert kept == 1


# --- worker integration -----------------------------------------------------


def test_pipeline_runs_qc_after_successful_finalization(
    client, settings, qc_media, monkeypatch
):
    with client.app.state.session_factory() as session:
        seeded = _seed_clip(
            session, settings, qc_media, clip_status="QUEUED", with_clip=False
        )
    job_id = seeded["job"].id
    calls = []
    monkeypatch.setattr(
        clip_worker.qc_service,
        "analyze_clip",
        _fake_analyze(_qc_result("pass"), calls),
    )

    client.app.state.clip_worker._process(job_id)

    job = _job_row(client.app.state.session_factory, job_id)
    assert job.status == "COMPLETED"
    assert seeded["clip_path"].is_file()
    assert len(calls) == 1 and calls[0] == seeded["clip_path"]
    row = _qc_row(client.app.state.session_factory, job_id)
    assert row is not None
    assert row.state == "COMPLETED" and row.status == "pass"
    assert json.loads(row.measured_json)["duration_seconds"] == 4.0
    assert not (seeded["clip_path"].parent / "work").exists()


@pytest.mark.parametrize(
    "status,findings,expected_incomplete",
    [
        ("pass", [], False),
        (
            "warn",
            [
                {
                    "code": qc_service.QC_FROZEN_SEGMENT,
                    "severity": "warn",
                    "message": "Frozen segment detected",
                    "start": 1.0,
                    "end": 4.0,
                }
            ],
            False,
        ),
        (
            "incomplete",
            [
                {
                    "code": qc_service.QC_MALFORMED_OUTPUT,
                    "severity": "error",
                    "message": "Malformed QC event sequence",
                    "start": None,
                    "end": None,
                }
            ],
            True,
        ),
    ],
)
def test_worker_qc_result_statuses_are_persisted(
    client, settings, qc_media, monkeypatch, status, findings, expected_incomplete
):
    with client.app.state.session_factory() as session:
        seeded = _seed_clip(session, settings, qc_media)
    job_id = seeded["job"].id
    result = _qc_result(status, findings)
    assert result["incomplete"] is expected_incomplete
    monkeypatch.setattr(
        clip_worker.qc_service, "analyze_clip", _fake_analyze(result)
    )

    client.app.state.clip_worker._run_qc(job_id)

    row = _qc_row(client.app.state.session_factory, job_id)
    # A completed analysis stays COMPLETED even when its verdict is incomplete.
    assert row.state == "COMPLETED"
    assert row.status == status
    assert json.loads(row.findings_json) == findings
    job = _job_row(client.app.state.session_factory, job_id)
    assert job.status == "COMPLETED"
    assert seeded["clip_path"].is_file()


def test_malformed_output_is_incomplete_not_execution_failure(
    client, settings, qc_media, monkeypatch
):
    with client.app.state.session_factory() as session:
        seeded = _seed_clip(session, settings, qc_media)
    job_id = seeded["job"].id
    monkeypatch.setattr(
        clip_worker.qc_service,
        "analyze_clip",
        _fake_analyze(
            _qc_result(
                "incomplete",
                [
                    {
                        "code": qc_service.QC_MALFORMED_OUTPUT,
                        "severity": "error",
                        "message": "Malformed QC event sequence: orphan end.",
                        "start": None,
                        "end": None,
                    }
                ],
            )
        ),
    )

    client.app.state.clip_worker._run_qc(job_id)

    row = _qc_row(client.app.state.session_factory, job_id)
    assert row.state == "COMPLETED"
    assert row.status == "incomplete"
    assert row.error is None


def test_qc_execution_failure_does_not_change_clip(
    client, settings, qc_media, monkeypatch
):
    with client.app.state.session_factory() as session:
        seeded = _seed_clip(session, settings, qc_media)
    job_id = seeded["job"].id
    failure = qc_service._error_result(
        qc_service.QC_TIMEOUT, "QC FFmpeg pass timed out."
    )
    monkeypatch.setattr(
        clip_worker.qc_service, "analyze_clip", _fake_analyze(failure)
    )

    client.app.state.clip_worker._run_qc(job_id)

    row = _qc_row(client.app.state.session_factory, job_id)
    assert row.state == "FAILED"
    assert row.status == "incomplete"
    assert row.error == "QC FFmpeg pass timed out."
    assert json.loads(row.findings_json)[0]["code"] == qc_service.QC_TIMEOUT
    job = _job_row(client.app.state.session_factory, job_id)
    assert job.status == "COMPLETED" and job.phase == "completed"
    assert seeded["clip_path"].is_file()


def test_qc_timeout_real_engine_is_isolated(client, settings, qc_media, monkeypatch):
    with client.app.state.session_factory() as session:
        seeded = _seed_clip(session, settings, qc_media)
    job_id = seeded["job"].id
    real_analyze = qc_service.analyze_clip
    monkeypatch.setattr(
        clip_worker.qc_service,
        "analyze_clip",
        lambda path: real_analyze(path, timeout_seconds=-1),
    )

    client.app.state.clip_worker._run_qc(job_id)

    row = _qc_row(client.app.state.session_factory, job_id)
    assert row.state == "FAILED"
    assert "timed out" in (row.error or "")
    assert _job_row(client.app.state.session_factory, job_id).status == "COMPLETED"
    assert seeded["clip_path"].is_file()


def test_qc_missing_ffmpeg_is_isolated(client, settings, qc_media, monkeypatch):
    with client.app.state.session_factory() as session:
        seeded = _seed_clip(session, settings, qc_media)
    job_id = seeded["job"].id
    monkeypatch.setattr(qc_service.ffmpeg_module, "get_ffmpeg", lambda: None)

    client.app.state.clip_worker._run_qc(job_id)

    row = _qc_row(client.app.state.session_factory, job_id)
    assert row.state == "FAILED"
    assert "FFmpeg" in (row.error or "")
    assert _job_row(client.app.state.session_factory, job_id).status == "COMPLETED"


def test_qc_exception_is_isolated_and_sanitized(
    client, settings, qc_media, monkeypatch
):
    with client.app.state.session_factory() as session:
        seeded = _seed_clip(session, settings, qc_media)
    job_id = seeded["job"].id

    def boom(path):
        raise RuntimeError(r"secret C:\Users\deepa\private\clip.mp4")

    monkeypatch.setattr(clip_worker.qc_service, "analyze_clip", boom)

    client.app.state.clip_worker._run_qc(job_id)

    row = _qc_row(client.app.state.session_factory, job_id)
    assert row.state == "FAILED"
    assert row.error == "QC analysis failed (RuntimeError)."
    assert "secret" not in row.error and "Users" not in row.error
    assert _job_row(client.app.state.session_factory, job_id).status == "COMPLETED"
    assert seeded["clip_path"].is_file()


def test_completion_persists_qc_row_before_analysis(
    client, settings, qc_media, monkeypatch
):
    """A crash right after finalization must still leave a recoverable QC row."""
    with client.app.state.session_factory() as session:
        seeded = _seed_clip(
            session, settings, qc_media, clip_status="QUEUED", with_clip=False
        )
    job_id = seeded["job"].id
    worker = client.app.state.clip_worker
    # Simulate a process death before the in-process QC step runs.
    monkeypatch.setattr(worker, "_run_qc", lambda clip_job_id: None)

    worker._process(job_id)

    assert _job_row(client.app.state.session_factory, job_id).status == "COMPLETED"
    row = _qc_row(client.app.state.session_factory, job_id)
    assert row is not None and row.state == "QUEUED"
    assert row.project_id == seeded["project"].id

    # Startup recovery then finishes the analysis without re-rendering.
    monkeypatch.setattr(
        clip_worker.clip_service,
        "render_clip",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("must not re-render")),
    )
    monkeypatch.setattr(
        clip_worker.qc_service, "analyze_clip", _fake_analyze(_qc_result("pass"))
    )
    fresh = clip_worker.ClipWorker(
        client.app.state.session_factory, settings.projects_dir
    )
    fresh._recover()
    assert ("qc", job_id) in _drain(fresh)
    fresh._run_qc(job_id)
    assert _qc_row(client.app.state.session_factory, job_id).state == "COMPLETED"


def _drain(worker):
    items = []
    while not worker._queue.empty():
        items.append(worker._queue.get_nowait())
    return items


def test_duplicate_qc_invocation_analyzes_once(
    client, settings, qc_media, monkeypatch
):
    with client.app.state.session_factory() as session:
        seeded = _seed_clip(session, settings, qc_media)
    job_id = seeded["job"].id
    calls = []
    monkeypatch.setattr(
        clip_worker.qc_service,
        "analyze_clip",
        _fake_analyze(_qc_result("pass"), calls),
    )
    worker = client.app.state.clip_worker

    worker._run_qc(job_id)
    worker._run_qc(job_id)

    assert len(calls) == 1
    with client.app.state.session_factory() as session:
        assert session.query(ClipQcResult).filter_by(clip_job_id=job_id).count() == 1


def test_qc_skips_failed_clip(client, settings, qc_media, monkeypatch):
    with client.app.state.session_factory() as session:
        seeded = _seed_clip(
            session, settings, qc_media, clip_status="FAILED", with_clip=False
        )
    job_id = seeded["job"].id
    monkeypatch.setattr(
        clip_worker.qc_service, "analyze_clip", _fake_analyze(_qc_result("pass"))
    )

    client.app.state.clip_worker._run_qc(job_id)

    assert _qc_row(client.app.state.session_factory, job_id) is None
    assert _job_row(client.app.state.session_factory, job_id).status == "FAILED"


def test_qc_missing_finalized_clip_fails_without_touching_job(
    client, settings, qc_media, monkeypatch
):
    with client.app.state.session_factory() as session:
        seeded = _seed_clip(
            session, settings, qc_media, with_clip=False
        )
    job_id = seeded["job"].id
    monkeypatch.setattr(
        clip_worker.qc_service, "analyze_clip", _fake_analyze(_qc_result("pass"))
    )

    client.app.state.clip_worker._run_qc(job_id)

    row = _qc_row(client.app.state.session_factory, job_id)
    assert row.state == "FAILED"
    assert row.error == "Finalized clip file is not available for QC."
    assert _job_row(client.app.state.session_factory, job_id).status == "COMPLETED"


def test_qc_database_failure_keeps_finalized_media(
    client, settings, qc_media, monkeypatch
):
    with client.app.state.session_factory() as session:
        seeded = _seed_clip(session, settings, qc_media)
    job_id = seeded["job"].id
    worker = client.app.state.clip_worker
    monkeypatch.setattr(
        clip_worker.qc_service, "analyze_clip", _fake_analyze(_qc_result("pass"))
    )

    def boom(clip_job_id, result, **kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(worker, "_store_qc_result", boom)

    worker._run_qc(job_id)  # must not raise

    assert seeded["clip_path"].is_file()
    assert _job_row(client.app.state.session_factory, job_id).status == "COMPLETED"
    # Left RUNNING on purpose: startup recovery requeues it. No result lost.
    assert _qc_row(client.app.state.session_factory, job_id).state == "RUNNING"


def test_strict_verification_failure_never_runs_qc(
    client, settings, qc_media, monkeypatch
):
    with client.app.state.session_factory() as session:
        seeded = _seed_clip(
            session, settings, qc_media, clip_status="QUEUED", with_clip=False
        )
    job_id = seeded["job"].id
    calls = []
    monkeypatch.setattr(
        clip_worker.clip_service,
        "_strict_decode_check",
        lambda path, timeout_seconds: (_ for _ in ()).throw(
            clip_worker.clip_service.ClipRenderError("synthetic decode failure")
        ),
    )
    monkeypatch.setattr(
        clip_worker.qc_service,
        "analyze_clip",
        _fake_analyze(_qc_result("pass"), calls),
    )

    client.app.state.clip_worker._process(job_id)

    job = _job_row(client.app.state.session_factory, job_id)
    assert job.status == "FAILED" and job.phase == "verifying"
    assert not seeded["clip_path"].exists()
    assert _qc_row(client.app.state.session_factory, job_id) is None
    assert calls == []


# --- recovery ---------------------------------------------------------------


def test_recovery_requeues_interrupted_qc_without_rerender(
    client, settings, qc_media, monkeypatch
):
    with client.app.state.session_factory() as session:
        seeded = _seed_clip(session, settings, qc_media, qc_state="RUNNING")
    job_id = seeded["job"].id
    calls = []
    monkeypatch.setattr(
        clip_worker.qc_service,
        "analyze_clip",
        _fake_analyze(_qc_result("pass"), calls),
    )
    monkeypatch.setattr(
        clip_worker.clip_service,
        "render_clip",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("must not re-render")),
    )

    worker = clip_worker.ClipWorker(
        client.app.state.session_factory, settings.projects_dir
    )
    worker._recover()

    assert _qc_row(client.app.state.session_factory, job_id).state == "QUEUED"
    assert worker._queue.get_nowait() == ("qc", job_id)

    worker._run_qc(job_id)

    row = _qc_row(client.app.state.session_factory, job_id)
    assert row.state == "COMPLETED" and row.status == "pass"
    assert len(calls) == 1
    assert _job_row(client.app.state.session_factory, job_id).status == "COMPLETED"


def test_startup_recovery_runs_qc_for_completed_clip(settings, qc_media, monkeypatch):
    engine = build_engine(settings)
    Base.metadata.create_all(engine)
    factory = build_session_factory(engine)
    with factory() as session:
        seeded = _seed_clip(
            session, settings, qc_media, qc_state="RUNNING"
        )
    job_id = seeded["job"].id
    seeded["source_path"].unlink()  # a re-render would be impossible
    monkeypatch.setattr(
        clip_worker.clip_service,
        "render_clip",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("must not re-render")),
    )

    app = create_app(settings)
    from fastapi.testclient import TestClient

    with TestClient(app):
        row = _wait_qc(app.state.session_factory, job_id)

    assert row.state == "COMPLETED"
    assert row.status in ("pass", "warn")
    assert row.project_id == seeded["project"].id
    assert row.qc_version == qc_service.QC_VERSION
    job = _job_row(app.state.session_factory, job_id)
    assert job.status == "COMPLETED" and job.phase == "completed"
    assert seeded["clip_path"].is_file()
    with app.state.session_factory() as session:
        assert session.query(ClipQcResult).filter_by(clip_job_id=job_id).count() == 1
