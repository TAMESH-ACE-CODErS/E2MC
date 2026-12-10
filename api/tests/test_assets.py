import io
from pathlib import Path

from PIL import Image


def _png_bytes(size=(32, 32)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _upload(client, project_id, content=None, name="visual.png"):
    return client.post(
        f"/api/projects/{project_id}/assets",
        files={"file": (name, content if content is not None else _png_bytes(), "image/png")},
    )


def test_upload_asset(client, project):
    resp = _upload(client, project["id"])
    assert resp.status_code == 201
    data = resp.json()
    assert data["filename"].endswith(".png")
    assert data["media_ref"] == f"{project['id']}/assets/{data['filename']}"
    stored = Path(data["path"])
    assert stored.is_file()
    assert stored.read_bytes() == _png_bytes()
    assert data["size_bytes"] == len(_png_bytes())

    media = client.get("/media/" + data["media_ref"])
    assert media.status_code == 200
    assert media.headers["content-type"].startswith("image/")


def test_upload_rejects_non_image(client, project):
    resp = _upload(client, project["id"], content=b"this is not an image")
    assert resp.status_code == 422
    assert "image" in resp.json()["detail"].lower()


def test_upload_rejects_empty_file(client, project):
    resp = _upload(client, project["id"], content=b"")
    assert resp.status_code == 422


def test_upload_rejects_oversized(client, project, monkeypatch):
    monkeypatch.setattr("api.app.routers.assets.MAX_ASSET_BYTES", 100)
    resp = _upload(client, project["id"], content=_png_bytes((200, 200)))
    assert resp.status_code == 413


def test_upload_rejects_oversized_dimensions(client, project, monkeypatch):
    monkeypatch.setattr("api.app.routers.assets.MAX_IMAGE_PIXELS", 500)
    resp = _upload(client, project["id"], content=_png_bytes((32, 32)))
    assert resp.status_code == 422
    assert "dimensions" in resp.json()["detail"].lower()


def test_upload_rejects_oversized_side(client, project, monkeypatch):
    monkeypatch.setattr("api.app.routers.assets.MAX_IMAGE_SIDE", 16)
    resp = _upload(client, project["id"], content=_png_bytes((32, 32)))
    assert resp.status_code == 422


def test_upload_unknown_project(client):
    resp = _upload(client, "nope")
    assert resp.status_code == 404


def test_assign_uploaded_asset_to_scene(client, project):
    asset = _upload(client, project["id"]).json()
    resp = client.patch(
        f"/api/projects/{project['id']}/scenes/scene_01", json={"image_path": asset["path"]}
    )
    assert resp.status_code == 200
    scene = resp.json()["scenes"][0]
    assert scene["image"]["type"] == "local"
    assert scene["image"]["path"] == asset["path"]


def test_reject_image_path_outside_project_storage(client, project):
    for hostile in [r"C:\Windows\win.ini", "../../secret.png", "relative.png"]:
        resp = client.patch(
            f"/api/projects/{project['id']}/scenes/scene_01", json={"image_path": hostile}
        )
        assert resp.status_code == 422, hostile


def test_assign_missing_asset_rejected(client, project, settings):
    missing = settings.projects_dir / project["id"] / "assets" / "missing.png"
    resp = client.patch(
        f"/api/projects/{project['id']}/scenes/scene_01", json={"image_path": str(missing)}
    )
    assert resp.status_code == 422
    assert "not found" in resp.json()["detail"].lower()


def test_remove_asset_restores_generated_visual(client, project):
    asset = _upload(client, project["id"]).json()
    client.patch(f"/api/projects/{project['id']}/scenes/scene_01", json={"image_path": asset["path"]})
    resp = client.patch(f"/api/projects/{project['id']}/scenes/scene_01", json={"seed": 42})
    assert resp.status_code == 200
    scene = resp.json()["scenes"][0]
    assert scene["image"]["type"] == "generated"
    assert scene["image"]["seed"] == 42
    # The uploaded file is never deleted automatically.
    assert Path(asset["path"]).is_file()
