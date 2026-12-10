import json


def test_create_project_with_defaults(client):
    resp = client.post("/api/projects", json={"name": "My First Project"})
    assert resp.status_code == 201
    data = resp.json()
    assert data["id"]
    assert data["name"] == "My First Project"
    assert data["status"] == "ACTIVE"
    assert data["document"]["schema_version"] == 1
    assert data["created_at"] and data["updated_at"]
    assert data["created_at"].endswith("Z")
    assert data["updated_at"].endswith("Z")


def test_timestamps_are_utc_after_update(client, project):
    updated = client.patch(f"/api/projects/{project['id']}", json={"name": "Renamed twice"}).json()
    assert updated["updated_at"].endswith("Z")
    assert updated["created_at"].endswith("Z")
    from datetime import datetime

    created = datetime.fromisoformat(updated["created_at"].replace("Z", "+00:00"))
    modified = datetime.fromisoformat(updated["updated_at"].replace("Z", "+00:00"))
    assert modified >= created


def test_create_project_rejects_unsafe_scene_id(client):
    document = json.loads(open("examples/sample_doc.json", encoding="utf-8").read())
    document["scenes"][0]["id"] = "..\\..\\pwned"
    resp = client.post("/api/projects", json={"name": "Hostile", "document": document})
    assert resp.status_code == 422
    assert "Scene id" in resp.json()["detail"]


def test_create_project_with_custom_document(client):
    document = json.loads(open("examples/sample_doc.json", encoding="utf-8").read())
    document["project"] = "Custom"
    resp = client.post("/api/projects", json={"name": "Custom", "document": document})
    assert resp.status_code == 201
    assert resp.json()["document"]["project"] == "Custom"


def test_create_project_rejects_invalid_document(client):
    resp = client.post("/api/projects", json={"name": "Bad", "document": {"schema_version": 99}})
    assert resp.status_code == 422


def test_create_project_rejects_empty_name(client):
    resp = client.post("/api/projects", json={"name": ""})
    assert resp.status_code == 422


def test_list_projects(client, project):
    resp = client.get("/api/projects")
    assert resp.status_code == 200
    ids = [p["id"] for p in resp.json()]
    assert project["id"] in ids


def test_get_project(client, project):
    resp = client.get(f"/api/projects/{project['id']}")
    assert resp.status_code == 200
    assert resp.json()["id"] == project["id"]


def test_get_unknown_project_404(client):
    assert client.get("/api/projects/nope").status_code == 404


def test_rename_project(client, project):
    resp = client.patch(f"/api/projects/{project['id']}", json={"name": "Renamed"})
    assert resp.status_code == 200
    assert resp.json()["name"] == "Renamed"


def test_update_project_document(client, project):
    document = client.get(f"/api/projects/{project['id']}").json()["document"]
    document["project"] = "Edited"
    resp = client.patch(f"/api/projects/{project['id']}", json={"document": document})
    assert resp.status_code == 200
    assert resp.json()["document"]["project"] == "Edited"


def test_update_project_rejects_invalid_document(client, project):
    resp = client.patch(f"/api/projects/{project['id']}", json={"document": {"bad": True}})
    assert resp.status_code == 422


def test_archive_is_default_delete(client, project):
    resp = client.delete(f"/api/projects/{project['id']}")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ARCHIVED"

    active = [p["id"] for p in client.get("/api/projects").json()]
    archived = [p["id"] for p in client.get("/api/projects?status=ARCHIVED").json()]
    assert project["id"] not in active
    assert project["id"] in archived


def test_hard_delete_project(client, project):
    resp = client.delete(f"/api/projects/{project['id']}?hard=true")
    assert resp.status_code == 200
    assert resp.json()["deleted"] is True
    assert client.get(f"/api/projects/{project['id']}").status_code == 404


def test_hard_delete_removes_job_configs(client, project, settings):
    from api.app.db import build_engine, build_session_factory
    from api.app.models import Job, JobConfig

    engine = build_engine(settings)
    factory = build_session_factory(engine)
    with factory() as session:
        job = Job(project_id=project["id"], status="COMPLETED")
        session.add(job)
        session.flush()
        session.add(JobConfig(job_id=job.id, config_json="{}"))
        session.commit()
        job_id = job.id

    resp = client.delete(f"/api/projects/{project['id']}?hard=true")
    assert resp.status_code == 200
    with factory() as session:
        assert session.get(Job, job_id) is None
        assert session.query(JobConfig).filter(JobConfig.job_id == job_id).count() == 0


def test_invalid_status_filter(client):
    assert client.get("/api/projects?status=BOGUS").status_code == 422
