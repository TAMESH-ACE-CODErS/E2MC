"""Stage 6.4C: read-only persisted QC result API.

All fixtures are isolated temp databases/files. QC rows are seeded directly
so these tests exercise the API and never invoke FFmpeg.
"""

import json
import uuid
from datetime import datetime, timezone

import pytest

from api.app.models import (
    ClipJob,
    ClipQcResult,
    ClipReview,
    HighlightAnalysis,
    HighlightCandidate,
    SourceAnalysis,
)

QC_VERSION = "1.0"

MEASURED = {
    "duration_seconds": 4.0,
    "has_audio": True,
    "audio": {"present": True, "mean_db": -21.1, "peak_db": -17.8},
    "black_segments": [],
    "frozen_segments": [],
    "silence_segments": [],
}

WARN_FINDING = {
    "code": "frozen_segment",
    "severity": "warn",
    "message": "Frozen segment detected",
    "start": 1.0,
    "end": 4.0,
}


def new_id() -> str:
    return uuid.uuid4().hex


def new_project(client, name="Project") -> dict:
    resp = client.post("/api/projects", json={"name": name})
    assert resp.status_code == 201, resp.text
    return resp.json()


def seed_clip(
    client,
    settings,
    project_id,
    *,
    with_qc=True,
    qc_state="COMPLETED",
    qc_status="pass",
    findings=None,
    measured=None,
    qc_error=None,
    clip_status="COMPLETED",
    write_media=False,
    decision=None,
):
    """Insert one isolated project-scoped source/highlight/candidate/clip."""
    factory = client.app.state.session_factory
    with factory() as session:
        source = SourceAnalysis(
            id=new_id(),
            project_id=project_id,
            status="COMPLETED",
            phase="completed",
            filename="source.mp4",
            sha256=new_id() + new_id(),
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
        session.add(source)
        session.commit()
        analysis = HighlightAnalysis(
            id=new_id(),
            source_analysis_id=source.id,
            status="COMPLETED",
            phase="completed",
        )
        session.add(analysis)
        session.commit()
        candidate = HighlightCandidate(
            id=new_id(),
            highlight_analysis_id=analysis.id,
            rank=1,
            start_seconds=1.0,
            end_seconds=5.0,
            duration_seconds=4.0,
            score=1.0,
            title="Candidate",
        )
        session.add(candidate)
        session.commit()
        completed = clip_status == "COMPLETED"
        job = ClipJob(
            id=new_id(),
            project_id=project_id,
            source_analysis_id=source.id,
            highlight_analysis_id=analysis.id,
            candidate_id=candidate.id,
            status=clip_status,
            phase="completed" if completed else "rendering",
            candidate_title="Candidate",
            requested_start=1.0,
            requested_end=5.0,
            requested_duration=4.0,
            output_duration=4.0 if completed else None,
            output_width=160 if completed else None,
            output_height=120 if completed else None,
            container="mov,mp4,m4a,3gp,3g2,mj2" if completed else None,
            video_codec="h264" if completed else None,
            audio_codec="aac" if completed else None,
            size_bytes=16 if completed else None,
        )
        session.add(job)
        session.commit()
        if with_qc:
            terminal = qc_state in ("COMPLETED", "FAILED")
            now = datetime.now(timezone.utc)
            session.add(
                ClipQcResult(
                    clip_job_id=job.id,
                    project_id=project_id,
                    state=qc_state,
                    status=qc_status if terminal else None,
                    qc_version=QC_VERSION if terminal else None,
                    findings_json=json.dumps(findings or []),
                    measured_json=json.dumps(measured or {}),
                    error=qc_error,
                    started_at=now if terminal else None,
                    finished_at=now if terminal else None,
                )
            )
            session.commit()
        if decision is not None:
            now = datetime.now(timezone.utc)
            session.add(
                ClipReview(
                    clip_job_id=job.id,
                    project_id=project_id,
                    decision=decision,
                    decided_at=None if decision == "PENDING" else now,
                )
            )
            session.commit()
    media = None
    if write_media:
        media = settings.projects_dir / project_id / "clips" / job.id / "clip.mp4"
        media.parent.mkdir(parents=True, exist_ok=True)
        media.write_bytes(b"fake-clip-bytes-for-api-tests")
    return {
        "project_id": project_id,
        "source_id": source.id,
        "job_id": job.id,
        "candidate_id": candidate.id,
        "media": media,
    }


def _qc_url(project_id, source_id, job_id):
    return (
        f"/api/projects/{project_id}/sources/{source_id}"
        f"/highlights/clips/{job_id}/qc"
    )


def test_get_clip_qc_returns_persisted_record(client, project, settings):
    seeded = seed_clip(
        client, settings, project["id"], findings=[WARN_FINDING], measured=MEASURED
    )

    resp = client.get(_qc_url(project["id"], seeded["source_id"], seeded["job_id"]))

    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {
        "clip_job_id",
        "project_id",
        "state",
        "status",
        "qc_version",
        "findings",
        "measured",
        "error",
        "created_at",
        "started_at",
        "finished_at",
        "updated_at",
    }
    assert body["clip_job_id"] == seeded["job_id"]
    assert body["project_id"] == project["id"]
    assert body["state"] == "COMPLETED"
    assert body["status"] == "pass"
    assert body["qc_version"] == QC_VERSION
    assert body["findings"] == [WARN_FINDING]
    assert body["measured"] == MEASURED
    assert body["error"] is None
    for key in ("created_at", "updated_at", "started_at", "finished_at"):
        assert body[key].endswith("Z"), (key, body[key])


def test_execution_state_is_separate_from_analysis_status(client, project, settings):
    seeded = seed_clip(
        client,
        settings,
        project["id"],
        qc_state="FAILED",
        qc_status="incomplete",
        qc_error="QC FFmpeg pass timed out.",
        findings=[
            {
                "code": "qc_timeout",
                "severity": "error",
                "message": "QC FFmpeg pass timed out.",
                "start": None,
                "end": None,
            }
        ],
    )

    body = client.get(
        _qc_url(project["id"], seeded["source_id"], seeded["job_id"])
    ).json()

    assert body["state"] == "FAILED"
    assert body["status"] == "incomplete"
    assert body["error"] == "QC FFmpeg pass timed out."


def test_get_clip_qc_missing_record_returns_404(client, project, settings):
    seeded = seed_clip(client, settings, project["id"], with_qc=False)

    resp = client.get(_qc_url(project["id"], seeded["source_id"], seeded["job_id"]))

    assert resp.status_code == 404
    assert resp.json() == {"detail": "QC result not found for this clip."}


def test_get_clip_qc_missing_clip_returns_404(client, project, settings):
    seeded = seed_clip(client, settings, project["id"])

    resp = client.get(_qc_url(project["id"], seeded["source_id"], "missing-job"))

    assert resp.status_code == 404
    assert resp.json() == {"detail": "Clip job not found."}


def test_qc_cross_project_access_is_denied(client, settings):
    project_a = new_project(client, "A")
    project_b = new_project(client, "B")
    seeded = seed_clip(client, settings, project_a["id"], findings=[WARN_FINDING])

    # Same clip/source routed through another project must not resolve.
    resp = client.get(_qc_url(project_b["id"], seeded["source_id"], seeded["job_id"]))
    assert resp.status_code == 404
    assert resp.json() == {"detail": "Source not found."}

    # Swapping the source too must not expose the clip.
    other = seed_clip(client, settings, project_b["id"])
    resp = client.get(_qc_url(project_b["id"], other["source_id"], seeded["job_id"]))
    assert resp.status_code == 404
    assert resp.json() == {"detail": "Clip job not found."}


def test_list_project_qc_results_is_project_scoped(client, settings):
    project_a = new_project(client, "A")
    project_b = new_project(client, "B")
    a1 = seed_clip(client, settings, project_a["id"], qc_status="pass")
    a2 = seed_clip(client, settings, project_a["id"], qc_status="warn")
    b1 = seed_clip(client, settings, project_b["id"], qc_status="incomplete")

    resp = client.get(f"/api/projects/{project_a['id']}/qc-results")

    assert resp.status_code == 200
    body = resp.json()
    assert {row["clip_job_id"] for row in body} == {a1["job_id"], a2["job_id"]}
    assert all(row["project_id"] == project_a["id"] for row in body)
    assert b1["job_id"] not in {row["clip_job_id"] for row in body}
    assert [row["status"] for row in body] == ["warn", "pass"]  # created_at desc


def test_list_project_qc_missing_project_returns_404(client):
    resp = client.get("/api/projects/does-not-exist/qc-results")
    assert resp.status_code == 404
    assert resp.json() == {"detail": "Project not found."}


@pytest.mark.parametrize(
    "state,status,expected",
    [
        ("COMPLETED", "pass", ("COMPLETED", "pass")),
        ("COMPLETED", "warn", ("COMPLETED", "warn")),
        ("COMPLETED", "incomplete", ("COMPLETED", "incomplete")),
        ("FAILED", "incomplete", ("FAILED", "incomplete")),
    ],
)
def test_qc_status_representation(client, project, settings, state, status, expected):
    seeded = seed_clip(
        client, settings, project["id"], qc_state=state, qc_status=status
    )

    body = client.get(
        _qc_url(project["id"], seeded["source_id"], seeded["job_id"])
    ).json()

    assert (body["state"], body["status"]) == expected


def test_qc_read_does_not_recompute_or_mutate(client, project, settings, monkeypatch):
    from api.app.services import qc_service

    seeded = seed_clip(client, settings, project["id"], findings=[WARN_FINDING])

    def boom(*args, **kwargs):
        raise AssertionError("QC must never be recomputed during a read")

    monkeypatch.setattr(qc_service, "analyze_clip", boom)

    with client.app.state.session_factory() as session:
        before = session.query(ClipQcResult).count()
        stored = (
            session.query(ClipQcResult)
            .filter(ClipQcResult.clip_job_id == seeded["job_id"])
            .one()
        )
        snapshot = (
            stored.state,
            stored.status,
            stored.findings_json,
            stored.measured_json,
            stored.updated_at,
        )

    assert client.get(_qc_url(project["id"], seeded["source_id"], seeded["job_id"])).status_code == 200
    assert client.get(f"/api/projects/{project['id']}/qc-results").status_code == 200

    with client.app.state.session_factory() as session:
        assert session.query(ClipQcResult).count() == before
        stored = (
            session.query(ClipQcResult)
            .filter(ClipQcResult.clip_job_id == seeded["job_id"])
            .one()
        )
        assert (
            stored.state,
            stored.status,
            stored.findings_json,
            stored.measured_json,
            stored.updated_at,
        ) == snapshot


def test_qc_response_has_no_internal_paths_or_stack_traces(client, project, settings):
    seeded = seed_clip(
        client,
        settings,
        project["id"],
        qc_state="FAILED",
        qc_status="incomplete",
        qc_error="QC analysis failed (RuntimeError).",
    )

    resp = client.get(_qc_url(project["id"], seeded["source_id"], seeded["job_id"]))

    assert resp.status_code == 200
    text = resp.text
    assert "C:\\" not in text
    assert "Traceback" not in text
    assert "site-packages" not in text
    assert "ffmpeg.exe" not in text.lower()
    assert "subprocess" not in text.lower()


def test_corrupt_persisted_json_does_not_break_reads(client, project, settings):
    seeded = seed_clip(client, settings, project["id"])

    with client.app.state.session_factory() as session:
        row = (
            session.query(ClipQcResult)
            .filter(ClipQcResult.clip_job_id == seeded["job_id"])
            .one()
        )
        row.findings_json = "{not-json"
        row.measured_json = "[]"
        session.commit()

    resp = client.get(_qc_url(project["id"], seeded["source_id"], seeded["job_id"]))

    assert resp.status_code == 200
    assert resp.json()["findings"] == []
    assert resp.json()["measured"] == {}
