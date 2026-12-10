from fastapi.testclient import TestClient

from api.app.main import create_app


def test_cross_origin_state_change_rejected(client):
    resp = client.post(
        "/api/projects", json={"name": "evil"}, headers={"Origin": "http://evil.example"}
    )
    assert resp.status_code == 403


def test_allowed_origin_state_change_accepted(client):
    resp = client.post(
        "/api/projects", json={"name": "ok"}, headers={"Origin": "http://localhost:3000"}
    )
    assert resp.status_code == 201


def test_requests_without_origin_allowed(client):
    assert client.post("/api/projects", json={"name": "curl"}).status_code == 201


def test_cross_origin_get_not_blocked(client):
    resp = client.get("/api/health", headers={"Origin": "http://evil.example"})
    assert resp.status_code == 200


def test_request_size_limit(settings):
    settings.max_request_bytes = 100
    app = create_app(settings)
    with TestClient(app) as client:
        resp = client.post("/api/projects", json={"name": "x" * 200})
        assert resp.status_code == 413
        assert "too large" in resp.json()["detail"]


def test_unhandled_errors_return_json_500(settings, monkeypatch):
    from api.app.db import Base, build_engine, build_session_factory
    from api.app.models import Project

    engine = build_engine(settings)
    Base.metadata.create_all(engine)
    factory = build_session_factory(engine)
    with factory() as session:
        session.add(Project(name="seed", document_json="{}"))
        session.commit()

    def boom(_project):
        raise RuntimeError("boom")

    monkeypatch.setattr("api.app.routers.projects.project_out", boom)
    app = create_app(settings)
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.get("/api/projects")
        assert resp.status_code == 500
        assert resp.json() == {"detail": "Internal server error."}


def test_health_alias_matches_api_health(client):
    api = client.get("/api/health")
    alias = client.get("/health")
    assert api.status_code == 200
    assert alias.status_code == 200
    assert alias.json() == api.json() == {"status": "ok", "service": "e2mc-api"}
