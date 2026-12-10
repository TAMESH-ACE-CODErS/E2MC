def test_script_missing_returns_404(client, project):
    resp = client.get(f"/api/projects/{project['id']}/script")
    assert resp.status_code == 404


def test_create_script(client, project):
    payload = {"title": "Opening", "content": "The moon rises over the ridge.", "status": "DRAFT"}
    resp = client.put(f"/api/projects/{project['id']}/script", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["title"] == "Opening"
    assert data["status"] == "DRAFT"
    assert data["word_count"] == 6
    assert data["estimated_duration_seconds"] == 2.4
    assert data["created_at"].endswith("Z")
    assert data["updated_at"].endswith("Z")

    again = client.get(f"/api/projects/{project['id']}/script")
    assert again.status_code == 200
    assert again.json()["content"] == payload["content"]


def test_update_script(client, project):
    first = client.put(
        f"/api/projects/{project['id']}/script",
        json={"title": "One", "content": "short", "status": "DRAFT"},
    ).json()
    second = client.put(
        f"/api/projects/{project['id']}/script",
        json={"title": "Two", "content": "a longer script body", "status": "IN_REVIEW"},
    ).json()
    assert second["id"] == first["id"]
    assert second["title"] == "Two"
    assert second["status"] == "IN_REVIEW"
    assert second["word_count"] == 4


def test_invalid_script_status(client, project):
    resp = client.put(
        f"/api/projects/{project['id']}/script",
        json={"title": "x", "content": "y", "status": "BOGUS"},
    )
    assert resp.status_code == 422


def test_script_unknown_project(client):
    assert client.get("/api/projects/nope/script").status_code == 404
    assert client.put("/api/projects/nope/script", json={"title": "", "content": "", "status": "DRAFT"}).status_code == 404
