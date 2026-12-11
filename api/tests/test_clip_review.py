"""Stage 6.4C: durable editorial review workflow (API + persistence).

Reviews are separate from QC: approving/rejecting never rewrites QC
findings/state or the clip job/media. All databases and media are isolated
temp fixtures.
"""

import sqlite3
import threading

import pytest
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError

from api.app.db import build_engine, build_session_factory
from api.app.main import create_app
from api.app.models import ClipJob, ClipQcResult, ClipReview
from api.tests.test_clip_qc_api import new_project, seed_clip


def _base(project_id, source_id, job_id):
    return (
        f"/api/projects/{project_id}/sources/{source_id}"
        f"/highlights/clips/{job_id}"
    )


def _review_url(seeded):
    return _base(seeded["project_id"], seeded["source_id"], seeded["job_id"]) + "/review"


def _approve(seeded):
    return _review_url(seeded) + "/approve"


def _reject(seeded):
    return _review_url(seeded) + "/reject"


def _session(client):
    return client.app.state.session_factory()


# --- persistence -----------------------------------------------------------


def test_review_creation_persists(client, project, settings):
    seeded = seed_clip(client, settings, project["id"])

    resp = client.post(_approve(seeded))

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert set(body) == {
        "id",
        "clip_job_id",
        "project_id",
        "decision",
        "rejection_reason",
        "created_at",
        "updated_at",
        "decided_at",
    }
    assert body["decision"] == "APPROVED"
    assert body["clip_job_id"] == seeded["job_id"]
    assert body["project_id"] == project["id"]
    assert body["rejection_reason"] is None
    assert body["decided_at"].endswith("Z")
    assert body["created_at"].endswith("Z")
    assert client.get(_review_url(seeded)).json()["id"] == body["id"]


def test_review_survives_new_engine(client, project, settings):
    seeded = seed_clip(client, settings, project["id"])
    assert client.post(_reject(seeded), json={"reason": "off-topic"}).status_code == 201

    app = create_app(settings)
    factory = build_session_factory(build_engine(settings))
    with factory() as session:
        row = (
            session.query(ClipReview)
            .filter(ClipReview.clip_job_id == seeded["job_id"])
            .one()
        )
        assert row.decision == "REJECTED"
        assert row.rejection_reason == "off-topic"
        assert row.project_id == project["id"]


def test_review_one_to_one_uniqueness(client, project, settings):
    seeded = seed_clip(client, settings, project["id"])
    assert client.post(_approve(seeded)).status_code == 201

    with _session(client) as session:
        session.add(
            ClipReview(
                clip_job_id=seeded["job_id"],
                project_id=project["id"],
                decision="REJECTED",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
        assert session.query(ClipReview).filter_by(clip_job_id=seeded["job_id"]).count() == 1


def test_review_foreign_keys_and_cascade(client, project, settings):
    seeded = seed_clip(client, settings, project["id"])

    # A review cannot reference a nonexistent clip.
    with _session(client) as session:
        session.add(
            ClipReview(
                clip_job_id="does-not-exist",
                project_id=project["id"],
                decision="APPROVED",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

    assert client.post(_approve(seeded)).status_code == 201
    with _session(client) as session:
        session.execute(delete(ClipJob).where(ClipJob.id == seeded["job_id"]))
        session.commit()
        assert (
            session.query(ClipReview).filter_by(clip_job_id=seeded["job_id"]).count()
            == 0
        )


def test_existing_database_gains_review_table(settings):
    create_app(settings)
    db_path = settings.data_dir / "test.db"
    con = sqlite3.connect(str(db_path))
    con.execute("DROP TABLE clip_reviews")
    con.execute(
        "INSERT INTO projects (id,name,description,status,document_json,created_at,updated_at) "
        "VALUES ('keepme','Keep','','ACTIVE','{}','2026-01-01','2026-01-01')"
    )
    con.commit()
    con.close()

    create_app(settings)

    con = sqlite3.connect(str(db_path))
    tables = {
        row[0]
        for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    kept = con.execute("SELECT COUNT(*) FROM projects WHERE id='keepme'").fetchone()[0]
    con.close()
    assert "clip_reviews" in tables
    assert kept == 1


# --- decisions, idempotency, concurrency -----------------------------------


def test_repeated_identical_decision_is_idempotent(client, project, settings):
    seeded = seed_clip(client, settings, project["id"])

    first = client.post(_reject(seeded), json={"reason": "bad take"})
    second = client.post(_reject(seeded), json={"reason": "bad take"})

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["decided_at"] == first.json()["decided_at"]
    with _session(client) as session:
        assert session.query(ClipReview).filter_by(clip_job_id=seeded["job_id"]).count() == 1


def test_decision_change_updates_single_authoritative_row(client, project, settings):
    seeded = seed_clip(client, settings, project["id"])

    approved = client.post(_approve(seeded))
    rejected = client.post(_reject(seeded), json={"reason": "changed my mind"})
    reapproved = client.post(_approve(seeded))

    assert approved.status_code == 201
    assert rejected.status_code == 201
    assert reapproved.status_code == 201
    assert rejected.json()["rejection_reason"] == "changed my mind"
    # Approving clears the stale rejection reason.
    assert reapproved.json()["rejection_reason"] is None
    assert reapproved.json()["id"] == approved.json()["id"]
    with _session(client) as session:
        assert session.query(ClipReview).filter_by(clip_job_id=seeded["job_id"]).count() == 1


def test_concurrent_identical_decisions_single_row(client, project, settings):
    from fastapi.testclient import TestClient

    seeded = seed_clip(client, settings, project["id"])
    url = _approve(seeded)
    codes = []
    barrier = threading.Barrier(2)

    def call():
        barrier.wait()
        with TestClient(client.app) as c:
            codes.append(c.post(url).status_code)

    threads = [threading.Thread(target=call) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(120)

    assert sorted(codes) == [200, 201], codes
    with _session(client) as session:
        assert session.query(ClipReview).filter_by(clip_job_id=seeded["job_id"]).count() == 1


def test_concurrent_conflicting_decisions_are_deterministic(
    client, project, settings
):
    from fastapi.testclient import TestClient

    seeded = seed_clip(client, settings, project["id"])
    approve_url = _approve(seeded)
    reject_url = _reject(seeded)
    results = []
    barrier = threading.Barrier(2)

    def call(url, payload):
        barrier.wait()
        with TestClient(client.app) as c:
            resp = c.post(url, json=payload) if payload is not None else c.post(url)
            results.append((resp.status_code, resp.json()))

    threads = [
        threading.Thread(target=call, args=(approve_url, None)),
        threading.Thread(target=call, args=(reject_url, {"reason": "conflict"})),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(120)

    codes = [code for code, _ in results]
    assert all(code in (200, 201, 409) for code in codes), results
    assert 201 in codes, results
    assert all(code != 500 for code in codes)
    with _session(client) as session:
        rows = session.query(ClipReview).filter_by(clip_job_id=seeded["job_id"]).all()
        assert len(rows) == 1
        assert rows[0].decision in ("APPROVED", "REJECTED")
        # QC is never touched by the decision race.
        qc = session.query(ClipQcResult).filter_by(clip_job_id=seeded["job_id"]).one()
        assert qc.state == "COMPLETED" and qc.status == "pass"


# --- validation ------------------------------------------------------------


def test_review_requires_completed_qc_execution(client, project, settings):
    no_qc = seed_clip(client, settings, project["id"], with_qc=False)
    running = seed_clip(client, settings, project["id"], qc_state="RUNNING")
    queued = seed_clip(client, settings, project["id"], qc_state="QUEUED")
    failed = seed_clip(
        client,
        settings,
        project["id"],
        qc_state="FAILED",
        qc_status="incomplete",
        qc_error="QC FFmpeg pass timed out.",
    )

    for seeded in (no_qc, running, queued, failed):
        resp = client.post(_approve(seeded))
        assert resp.status_code == 409, (seeded["job_id"], resp.text)
        assert "QC" in resp.json()["detail"]
        assert client.get(_review_url(seeded)).status_code == 404
        with _session(client) as session:
            assert (
                session.query(ClipReview).filter_by(clip_job_id=seeded["job_id"]).count()
                == 0
            )


def test_incomplete_analysis_can_be_reviewed_without_rewriting_qc(
    client, project, settings
):
    seeded = seed_clip(
        client,
        settings,
        project["id"],
        qc_state="COMPLETED",
        qc_status="incomplete",
        findings=[
            {
                "code": "qc_malformed_output",
                "severity": "error",
                "message": "Malformed QC event sequence",
                "start": None,
                "end": None,
            }
        ],
    )
    with _session(client) as session:
        before = session.query(ClipQcResult).one()
        snapshot = (
            before.state,
            before.status,
            before.findings_json,
            before.measured_json,
            before.error,
            before.updated_at,
        )

    resp = client.post(_approve(seeded))

    assert resp.status_code == 201
    with _session(client) as session:
        after = session.query(ClipQcResult).one()
        assert (
            after.state,
            after.status,
            after.findings_json,
            after.measured_json,
            after.error,
            after.updated_at,
        ) == snapshot


def test_missing_clip_returns_404(client, project, settings):
    seeded = seed_clip(client, settings, project["id"])

    for resp in (
        client.get(
            _base(project["id"], seeded["source_id"], "missing-job") + "/review"
        ),
        client.post(
            _base(project["id"], seeded["source_id"], "missing-job") + "/review/approve"
        ),
        client.post(
            _base(project["id"], seeded["source_id"], "missing-job") + "/review/reject",
            json={},
        ),
    ):
        assert resp.status_code == 404
        assert resp.json()["detail"] == "Clip job not found."


def test_cross_project_review_access_is_denied(client, settings):
    project_a = new_project(client, "A")
    project_b = new_project(client, "B")
    seeded = seed_clip(client, settings, project_a["id"])
    foreign = seed_clip(client, settings, project_b["id"])

    # Route project A's real clip through project B.
    bogus = _base(project_b["id"], seeded["source_id"], seeded["job_id"])
    assert client.get(bogus + "/review").status_code == 404
    assert client.post(bogus + "/review/approve").status_code == 404
    assert client.post(bogus + "/review/reject", json={}).status_code == 404

    # Project B cannot reach project A's clip with B's own source path.
    swapped = _base(project_b["id"], foreign["source_id"], seeded["job_id"])
    assert client.get(swapped + "/review").status_code == 404

    # Deciding on project A's clip then listing project B must not leak it.
    assert client.post(_approve(seeded)).status_code == 201
    listing = client.get(f"/api/projects/{project_b['id']}/clip-reviews").json()
    assert listing == []


def test_reject_reason_length_bounds(client, project, settings):
    seeded_ok = seed_clip(client, settings, project["id"])
    seeded_bad = seed_clip(client, settings, project["id"])

    accepted = client.post(_reject(seeded_ok), json={"reason": "x" * 500})
    assert accepted.status_code == 201
    assert len(accepted.json()["rejection_reason"]) == 500

    too_long = client.post(_reject(seeded_bad), json={"reason": "x" * 501})
    assert too_long.status_code == 422
    with _session(client) as session:
        assert (
            session.query(ClipReview).filter_by(clip_job_id=seeded_bad["job_id"]).count()
            == 0
        )


def test_reject_reason_malformed_or_blank(client, project, settings):
    seeded = seed_clip(client, settings, project["id"])

    for payload in (
        {"reason": 123},
        {"reason": ["not", "text"]},
        {"reason": {"nested": True}},
        {"reason": "x" * 501},
        {"reason": "ok", "extra": "field"},
    ):
        resp = client.post(_reject(seeded), json=payload)
        assert resp.status_code == 422, (payload, resp.text)
        assert "C:\\" not in resp.text
        assert "Traceback" not in resp.text

    blank = client.post(_reject(seeded), json={"reason": "   "})
    assert blank.status_code == 201
    assert blank.json()["rejection_reason"] is None

    with _session(client) as session:
        assert session.query(ClipReview).filter_by(clip_job_id=seeded["job_id"]).count() == 1


def test_reject_without_body_and_without_reason(client, project, settings):
    a = seed_clip(client, settings, project["id"])
    b = seed_clip(client, settings, project["id"])

    no_body = client.post(_reject(a))
    empty = client.post(_reject(b), json={})

    assert no_body.status_code == 201
    assert empty.status_code == 201
    assert no_body.json()["rejection_reason"] is None
    assert empty.json()["rejection_reason"] is None


# --- reads and listings ----------------------------------------------------


def test_get_review_before_decision_returns_404(client, project, settings):
    seeded = seed_clip(client, settings, project["id"])

    resp = client.get(_review_url(seeded))

    assert resp.status_code == 404
    assert resp.json() == {"detail": "Review not found for this clip."}


def test_project_review_listing(client, settings):
    project_a = new_project(client, "A")
    project_b = new_project(client, "B")
    a1 = seed_clip(client, settings, project_a["id"])
    a2 = seed_clip(client, settings, project_a["id"])
    b1 = seed_clip(client, settings, project_b["id"])
    assert client.post(_approve(a1)).status_code == 201
    assert client.post(_reject(a2), json={"reason": "pacing"}).status_code == 201
    assert client.post(_reject(b1)).status_code == 201

    resp = client.get(f"/api/projects/{project_a['id']}/clip-reviews")

    assert resp.status_code == 200
    body = resp.json()
    assert len(body) == 2
    assert {row["clip_job_id"] for row in body} == {a1["job_id"], a2["job_id"]}
    assert all(row["project_id"] == project_a["id"] for row in body)
    reasons = {row["decision"]: row["rejection_reason"] for row in body}
    assert reasons == {"APPROVED": None, "REJECTED": "pacing"}


def test_project_review_listing_missing_project_returns_404(client):
    resp = client.get("/api/projects/does-not-exist/clip-reviews")
    assert resp.status_code == 404
    assert resp.json() == {"detail": "Project not found."}


# --- invariants ------------------------------------------------------------


def test_review_does_not_change_clip_job_or_media(client, project, settings):
    seeded = seed_clip(client, settings, project["id"], write_media=True)
    media = seeded["media"]
    before_bytes = media.read_bytes()
    before_mtime = media.stat().st_mtime_ns
    with _session(client) as session:
        job = session.get(ClipJob, seeded["job_id"])
        before = {c.name: getattr(job, c.name) for c in ClipJob.__table__.columns}

    assert client.post(_reject(seeded), json={"reason": "keep media"}).status_code == 201

    assert media.read_bytes() == before_bytes
    assert media.stat().st_mtime_ns == before_mtime
    with _session(client) as session:
        job = session.get(ClipJob, seeded["job_id"])
        after = {c.name: getattr(job, c.name) for c in ClipJob.__table__.columns}
    assert after == before
    assert after["status"] == "COMPLETED"


def test_review_errors_do_not_leak_internal_details(client, project, settings):
    no_qc = seed_clip(client, settings, project["id"], with_qc=False)
    failed = seed_clip(
        client,
        settings,
        project["id"],
        qc_state="FAILED",
        qc_status="incomplete",
        qc_error="QC analysis failed (RuntimeError).",
    )

    bodies = [
        client.post(_approve(no_qc)).text,
        client.post(_reject(failed), json={}).text,
        client.get(_review_url(no_qc)).text,
        client.post(_reject(no_qc), json={"reason": "x" * 501}).text,
    ]
    for text in bodies:
        assert "C:\\" not in text
        assert "Traceback" not in text
        assert "site-packages" not in text
        assert "clip.mp4" not in text


def test_pending_review_row_is_readable_but_never_created_by_api(
    client, project, settings
):
    seeded = seed_clip(client, settings, project["id"], decision="PENDING")

    body = client.get(_review_url(seeded)).json()
    assert body["decision"] == "PENDING"
    assert body["decided_at"] is None
