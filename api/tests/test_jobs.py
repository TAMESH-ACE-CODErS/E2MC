import json
import threading
import time

from fastapi.testclient import TestClient

from api.app.db import Base, build_engine, build_session_factory
from api.app.main import create_app
from api.app.models import Job, Project
from api.app.services.render_service import RenderResult


def _wait_for_job(client, job_id, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("COMPLETED", "FAILED", "CANCELLED"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not finish in time: {job}")


def _fake_renderer(monkeypatch, delay=0.0, error=None):
    def fake(project_id, project_dir, document):
        if delay:
            time.sleep(delay)
        if error:
            raise error
        return RenderResult("exports/documentary_60s.mp4", "exports/short_vertical.mp4")

    monkeypatch.setattr("api.app.services.render_service.render_project", fake)


def _seed_project_and_job(settings, status="QUEUED"):
    engine = build_engine(settings)
    Base.metadata.create_all(engine)
    factory = build_session_factory(engine)
    with factory() as session:
        project = Project(name="Seeded", document_json=json.dumps({"scenes": []}))
        session.add(project)
        session.commit()
        job = Job(project_id=project.id, status=status)
        session.add(job)
        session.commit()
        return factory, job.id


def test_concurrent_claims_render_once(settings, monkeypatch):
    calls = []

    def fake(project_id, project_dir, document):
        calls.append(project_id)
        time.sleep(0.2)
        return RenderResult("a.mp4", "b.mp4")

    monkeypatch.setattr("api.app.services.render_service.render_project", fake)
    factory, job_id = _seed_project_and_job(settings)

    from api.app.services.job_worker import JobWorker

    worker = JobWorker(factory, settings.projects_dir)
    threads = [threading.Thread(target=worker._process, args=(job_id,)) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(calls) == 1
    with factory() as session:
        assert session.get(Job, job_id).status == "COMPLETED"


def test_render_error_sanitized_but_logged(client, project, monkeypatch, caplog):
    import logging

    secret_path = r"C:\Users\secret\project\tmp\ffmpeg.log"
    with caplog.at_level(logging.ERROR, logger="e2mc.jobs"):
        _fake_renderer(monkeypatch, error=RuntimeError(f"ffmpeg failed reading {secret_path}: invalid data"))
        resp = client.post(f"/api/projects/{project['id']}/render")
        job = _wait_for_job(client, resp.json()["id"])

    assert job["status"] == "FAILED"
    assert "C:\\Users" not in job["error"]
    assert "<path>" in job["error"]
    assert "invalid data" in job["error"]
    assert secret_path in caplog.text


def test_job_timestamps_are_utc(client, project, monkeypatch):
    _fake_renderer(monkeypatch)
    job_id = client.post(f"/api/projects/{project['id']}/render").json()["id"]
    job = _wait_for_job(client, job_id)
    assert job["created_at"].endswith("Z")
    assert job["started_at"].endswith("Z")
    assert job["finished_at"].endswith("Z")


def test_submit_render_completes(client, project, monkeypatch):
    _fake_renderer(monkeypatch)
    resp = client.post(f"/api/projects/{project['id']}/render")
    assert resp.status_code == 202
    job = _wait_for_job(client, resp.json()["id"])
    assert job["status"] == "COMPLETED"
    assert job["output_documentary"] == "exports/documentary_60s.mp4"
    assert job["output_short"] == "exports/short_vertical.mp4"
    assert job["started_at"] and job["finished_at"]


def test_job_configuration_is_persisted(client, project, monkeypatch):
    _fake_renderer(monkeypatch)
    submitted = client.post(f"/api/projects/{project['id']}/render").json()
    config = submitted["config"]
    assert config == {
        "outputs": ["documentary_60s.mp4", "short_vertical.mp4"],
        "scene_count": 5,
        "total_duration_seconds": 60.0,
        "audio_source": "generated",
        "subtitles": True,
    }
    history = client.get(f"/api/jobs/{submitted['id']}").json()
    assert history["config"] == config
    listed = client.get(f"/api/projects/{project['id']}/jobs").json()
    assert listed[0]["config"] == config


def test_render_failure_is_recorded(client, project, monkeypatch):
    _fake_renderer(monkeypatch, error=RuntimeError("ffmpeg exploded"))
    resp = client.post(f"/api/projects/{project['id']}/render")
    job = _wait_for_job(client, resp.json()["id"])
    assert job["status"] == "FAILED"
    assert "ffmpeg exploded" in job["error"]


def test_idempotency_key_dedupes(client, project, monkeypatch):
    _fake_renderer(monkeypatch, delay=0.3)
    headers = {"Idempotency-Key": "key-123"}
    first = client.post(f"/api/projects/{project['id']}/render", headers=headers)
    second = client.post(f"/api/projects/{project['id']}/render", headers=headers)
    assert first.status_code == 202
    assert second.status_code == 200
    assert first.json()["id"] == second.json()["id"]


def test_idempotency_key_cannot_cross_projects(client, project, monkeypatch):
    _fake_renderer(monkeypatch)
    other = client.post("/api/projects", json={"name": "Other"}).json()
    headers = {"Idempotency-Key": "shared-key"}
    assert client.post(f"/api/projects/{project['id']}/render", headers=headers).status_code == 202
    resp = client.post(f"/api/projects/{other['id']}/render", headers=headers)
    assert resp.status_code == 422


def test_active_job_dedupes_without_key(client, project, monkeypatch):
    _fake_renderer(monkeypatch, delay=0.3)
    first = client.post(f"/api/projects/{project['id']}/render")
    second = client.post(f"/api/projects/{project['id']}/render")
    assert first.json()["id"] == second.json()["id"]
    _wait_for_job(client, first.json()["id"])


def test_render_archived_project_rejected(client, project, monkeypatch):
    _fake_renderer(monkeypatch)
    client.delete(f"/api/projects/{project['id']}")
    resp = client.post(f"/api/projects/{project['id']}/render")
    assert resp.status_code == 409


def test_jobs_persist_across_app_restart(settings, project, monkeypatch):
    _fake_renderer(monkeypatch)
    app1 = create_app(settings)
    with TestClient(app1) as c1:
        job_id = c1.post(f"/api/projects/{project['id']}/render").json()["id"]
        _wait_for_job(c1, job_id)

    app2 = create_app(settings)
    with TestClient(app2) as c2:
        job = c2.get(f"/api/jobs/{job_id}").json()
        assert job["status"] == "COMPLETED"
        assert c2.get(f"/api/projects/{project['id']}").status_code == 200


def test_running_job_recovered_on_startup(settings, monkeypatch):
    _fake_renderer(monkeypatch)
    engine = build_engine(settings)
    Base.metadata.create_all(engine)
    factory = build_session_factory(engine)
    with factory() as session:
        project = Project(name="Recover", document_json=json.dumps({"scenes": []}))
        session.add(project)
        session.commit()
        job = Job(project_id=project.id, status="RUNNING")
        session.add(job)
        session.commit()
        job_id = job.id

    app = create_app(settings)
    with TestClient(app) as client:
        job = _wait_for_job(client, job_id)
        assert job["status"] == "COMPLETED"


def test_unknown_job_404(client):
    assert client.get("/api/jobs/nope").status_code == 404


def test_legacy_absolute_output_paths_are_normalized(settings):
    engine = build_engine(settings)
    Base.metadata.create_all(engine)
    factory = build_session_factory(engine)
    with factory() as session:
        project = Project(name="legacy", document_json="{}")
        session.add(project)
        session.commit()
        absolute = settings.projects_dir / project.id / "exports"
        job = Job(
            project_id=project.id,
            status="COMPLETED",
            output_documentary=str(absolute / "documentary_60s.mp4"),
            output_short=str(absolute / "short_vertical.mp4"),
        )
        session.add(job)
        session.commit()
        job_id, project_id = job.id, project.id

    app = create_app(settings)
    with TestClient(app) as client:
        data = client.get(f"/api/jobs/{job_id}").json()
        assert data["output_documentary"] == f"{project_id}/exports/documentary_60s.mp4"
        assert data["output_short"] == f"{project_id}/exports/short_vertical.mp4"


def test_list_project_jobs(client, project, monkeypatch):
    _fake_renderer(monkeypatch)
    job_id = client.post(f"/api/projects/{project['id']}/render").json()["id"]
    _wait_for_job(client, job_id)
    jobs = client.get(f"/api/projects/{project['id']}/jobs").json()
    assert [j["id"] for j in jobs] == [job_id]


def test_export_retrieval_via_media(client, project, monkeypatch):
    def fake(project_id, project_dir, document):
        out = project_dir / "exports"
        out.mkdir(parents=True, exist_ok=True)
        (out / "documentary_60s.mp4").write_bytes(b"fake-mp4-bytes")
        (out / "short_vertical.mp4").write_bytes(b"fake-mp4-bytes")
        return RenderResult(str(out / "documentary_60s.mp4"), str(out / "short_vertical.mp4"))

    monkeypatch.setattr("api.app.services.render_service.render_project", fake)
    job_id = client.post(f"/api/projects/{project['id']}/render").json()["id"]
    job = _wait_for_job(client, job_id)
    assert job["status"] == "COMPLETED"
    assert job["output_documentary"].endswith("exports/documentary_60s.mp4")

    media = client.get("/media/" + job["output_documentary"])
    assert media.status_code == 200
    assert media.content == b"fake-mp4-bytes"

    missing = client.get("/media/" + project["id"] + "/exports/missing.mp4")
    assert missing.status_code == 404
