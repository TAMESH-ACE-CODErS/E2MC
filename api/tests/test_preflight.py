from api.app.services.preflight_service import run_preflight


def test_preflight_ready_project(client, project):
    resp = client.get(f"/api/projects/{project['id']}/preflight")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ready"] is True
    assert data["blocking"] == []
    assert all(scene["status"] == "READY" for scene in data["scenes"])
    assert len(data["scenes"]) == 5


def test_preflight_missing_visual_blocks(client, project):
    document = client.get(f"/api/projects/{project['id']}").json()["document"]
    document["scenes"][0]["image"] = {"type": "local", "path": r"C:\missing\image.png"}
    assert client.patch(f"/api/projects/{project['id']}", json={"document": document}).status_code == 200

    data = client.get(f"/api/projects/{project['id']}/preflight").json()
    assert data["ready"] is False
    assert data["scenes"][0]["status"] == "MISSING_VISUAL"
    assert any("missing" in item.lower() for item in data["blocking"])


def test_preflight_warns_on_missing_subtitle(client, project):
    document = client.get(f"/api/projects/{project['id']}").json()["document"]
    document["scenes"][0]["subtitle"] = ""
    client.patch(f"/api/projects/{project['id']}", json={"document": document})

    data = client.get(f"/api/projects/{project['id']}/preflight").json()
    assert data["ready"] is True
    assert any("no subtitle" in warning.lower() for warning in data["warnings"])


def test_preflight_invalid_document(tmp_path):
    result = run_preflight({"schema_version": 99}, tmp_path)
    assert result.ready is False
    assert any("invalid" in item.lower() for item in result.blocking)


def test_preflight_accepts_generated_media_fallback(client, project):
    data = client.get(f"/api/projects/{project['id']}/preflight").json()
    assert data["ready"] is True
    assert data["warnings"] == []


def test_render_blocked_when_preflight_fails(client, project):
    document = client.get(f"/api/projects/{project['id']}").json()["document"]
    document["scenes"][0]["image"] = {"type": "local", "path": r"C:\missing\image.png"}
    client.patch(f"/api/projects/{project['id']}", json={"document": document})

    resp = client.post(f"/api/projects/{project['id']}/render")
    assert resp.status_code == 409
    assert resp.json()["detail"]["message"] == "Production preflight failed."
