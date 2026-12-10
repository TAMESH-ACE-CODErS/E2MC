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

def test_asset_list_includes_metadata(client, project):
    asset = _upload(client, project["id"]).json()
    assert asset["id"]
    assert asset["original_name"] == "visual.png"
    assert asset["format"] == "PNG"
    assert asset["width"] == 32
    assert asset["height"] == 32
    assert asset["created_at"].endswith("Z")
    assert asset["used_by_scene_ids"] == []
    assert asset["missing"] is False

    listed = client.get(f"/api/projects/{project['id']}/assets").json()
    assert [item["id"] for item in listed] == [asset["id"]]


def test_asset_list_reconciles_legacy_files(client, project, settings):
    legacy = settings.projects_dir / project["id"] / "assets" / "legacy.png"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_bytes(_png_bytes())

    listed = client.get(f"/api/projects/{project['id']}/assets").json()
    names = {item["filename"] for item in listed}
    assert "legacy.png" in names
    entry = next(item for item in listed if item["filename"] == "legacy.png")
    assert entry["format"] == "PNG"
    assert entry["width"] == 32

    # Reconciliation is idempotent.
    again = client.get(f"/api/projects/{project['id']}/assets").json()
    assert len([i for i in again if i["filename"] == "legacy.png"]) == 1


def test_asset_thumbnail(client, project):
    asset = _upload(client, project["id"]).json()
    resp = client.get(f"/api/projects/{project['id']}/assets/{asset['filename']}/thumbnail")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/jpeg"
    assert len(resp.content) > 0


def test_asset_thumbnail_unknown(client, project):
    resp = client.get(f"/api/projects/{project['id']}/assets/nope.png/thumbnail")
    assert resp.status_code == 404


def test_delete_unused_asset_removes_file(client, project):
    asset = _upload(client, project["id"]).json()
    resp = client.delete(f"/api/projects/{project['id']}/assets/{asset['filename']}")
    assert resp.status_code == 204
    assert not Path(asset["path"]).exists()
    assert client.get(f"/api/projects/{project['id']}/assets").json() == []


def test_delete_used_asset_blocked(client, project):
    asset = _upload(client, project["id"]).json()
    assigned = client.patch(
        f"/api/projects/{project['id']}/scenes/scene_01", json={"asset_id": asset["id"]}
    )
    assert assigned.status_code == 200
    assert assigned.json()["scenes"][0]["image"]["path"] == asset["path"]

    resp = client.delete(f"/api/projects/{project['id']}/assets/{asset['filename']}")
    assert resp.status_code == 409
    assert resp.json()["detail"]["scene_ids"] == ["scene_01"]
    assert Path(asset["path"]).is_file()


def test_asset_reusable_across_scenes(client, project):
    asset = _upload(client, project["id"]).json()
    for scene_id in ("scene_01", "scene_02"):
        resp = client.patch(
            f"/api/projects/{project['id']}/scenes/{scene_id}", json={"asset_id": asset["id"]}
        )
        assert resp.status_code == 200
    listed = client.get(f"/api/projects/{project['id']}/assets").json()
    entry = next(item for item in listed if item["id"] == asset["id"])
    assert sorted(entry["used_by_scene_ids"]) == ["scene_01", "scene_02"]


def test_asset_id_and_image_path_together_rejected(client, project):
    asset = _upload(client, project["id"]).json()
    resp = client.patch(
        f"/api/projects/{project['id']}/scenes/scene_01",
        json={"asset_id": asset["id"], "image_path": asset["path"]},
    )
    assert resp.status_code == 422


def test_asset_cross_project_access_404(client, project):
    other = client.post("/api/projects", json={"name": "Other"}).json()
    asset = _upload(client, project["id"]).json()
    resp = client.delete(f"/api/projects/{other['id']}/assets/{asset['filename']}")
    assert resp.status_code == 404
    asserted = client.patch(
        f"/api/projects/{other['id']}/scenes/scene_01", json={"asset_id": asset["id"]}
    )
    assert asserted.status_code == 404


def test_delete_asset_blocked_during_active_render(client, project, monkeypatch):
    import time

    from api.app.services.render_service import RenderResult

    def slow_render(project_id, project_dir, document, job_id=None):
        time.sleep(0.8)
        return RenderResult("exports/documentary_60s.mp4", "exports/short_vertical.mp4")

    monkeypatch.setattr("api.app.services.render_service.render_project", slow_render)
    asset = _upload(client, project["id"]).json()
    job = client.post(f"/api/projects/{project['id']}/render")
    assert job.status_code == 202

    resp = client.delete(f"/api/projects/{project['id']}/assets/{asset['filename']}")
    assert resp.status_code == 409
    assert Path(asset["path"]).is_file()


def test_media_route_confined_to_assets_and_exports(client, project, settings):
    project_dir = settings.projects_dir / project["id"]
    (project_dir / "work").mkdir(parents=True, exist_ok=True)
    (project_dir / "work" / "clip.mp4").write_bytes(b"secret")
    (project_dir / "storyboard.json").write_text("{}", encoding="utf-8")
    asset = _upload(client, project["id"]).json()
    exports = project_dir / "exports" / "job1"
    exports.mkdir(parents=True, exist_ok=True)
    (exports / "documentary_60s.mp4").write_bytes(b"video-bytes")

    assert client.get(f"/media/{project['id']}/assets/{asset['filename']}").status_code == 200
    assert client.get(f"/media/{project['id']}/exports/job1/documentary_60s.mp4").status_code == 200
    assert client.head(f"/media/{project['id']}/exports/job1/documentary_60s.mp4").status_code == 200
    partial = client.get(
        f"/media/{project['id']}/exports/job1/documentary_60s.mp4",
        headers={"Range": "bytes=0-4"},
    )
    assert partial.status_code == 206
    assert partial.content == b"video"
    assert client.get(f"/media/{project['id']}/work/clip.mp4").status_code == 404
    assert client.get(f"/media/{project['id']}/storyboard.json").status_code == 404
    assert client.get(f"/media/{project['id']}/exports/../storyboard.json").status_code == 404
    assert client.get("/media/..%2F..%2Fsecrets/assets/x.png").status_code == 404


def test_media_disconnect_is_swallowed_and_range_preserved(tmp_path):
    """Stage 5.5: a client hanging up mid-stream must end quietly, while a
    normal range request still returns exactly the requested bytes."""
    import asyncio

    from api.app.media import _DisconnectTolerantFileResponse

    target = tmp_path / "clip.mp4"
    target.write_bytes(b"0123456789abcdef")
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/media/p/exports/clip.mp4",
        "headers": [(b"range", b"bytes=2-5")],
        "asgi": {"version": "3.0", "spec_version": "2.4"},
    }
    sent = []

    async def ok_send(message):
        sent.append(message)

    async def disconnecting_send(message):
        sent.append(message)
        raise ConnectionResetError(10054, "forcibly closed by remote host")

    response = _DisconnectTolerantFileResponse(target)
    asyncio.run(response(scope, _unused_receive, ok_send))
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    assert body == b"2345"

    sent.clear()
    response2 = _DisconnectTolerantFileResponse(target)
    asyncio.run(response2(scope, _unused_receive, disconnecting_send))  # must not raise


async def _unused_receive():
    return {"type": "http.disconnect"}


def test_delete_unreconciled_legacy_asset_assigned_by_path_blocked(client, project, settings):
    """Stage 4.5 C1: a legacy file assigned by path before any asset listing
    (so never reconciled) must still be deletion-protected."""
    assets_dir = settings.projects_dir / project["id"] / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    legacy = assets_dir / "legacy-orphan.png"
    legacy.write_bytes(_png_bytes())

    assigned = client.patch(
        f"/api/projects/{project['id']}/scenes/scene_01", json={"image_path": str(legacy)}
    )
    assert assigned.status_code == 200

    resp = client.delete(f"/api/projects/{project['id']}/assets/legacy-orphan.png")
    assert resp.status_code == 409
    assert resp.json()["detail"]["scene_ids"] == ["scene_01"]
    assert legacy.is_file()
    document = client.get(f"/api/projects/{project['id']}").json()["document"]
    assert document["scenes"][0]["image"]["path"] == str(legacy)


def test_delete_unindexable_orphan_guards(client, project, settings):
    """Stage 4.5 C1: files reconciliation cannot index still get the same
    usage/active-render protection; unused ones remain deletable."""
    assets_dir = settings.projects_dir / project["id"] / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    broken = assets_dir / "broken-orphan.png"
    broken.write_bytes(b"not an image")

    assigned = client.patch(
        f"/api/projects/{project['id']}/scenes/scene_01", json={"image_path": str(broken)}
    )
    assert assigned.status_code == 200
    resp = client.delete(f"/api/projects/{project['id']}/assets/broken-orphan.png")
    assert resp.status_code == 409
    assert resp.json()["detail"]["scene_ids"] == ["scene_01"]
    assert broken.is_file()

    assert client.patch(
        f"/api/projects/{project['id']}/scenes/scene_01", json={"seed": 11}
    ).status_code == 200
    resp = client.delete(f"/api/projects/{project['id']}/assets/broken-orphan.png")
    assert resp.status_code == 204
    assert not broken.exists()


def test_delete_unused_orphan_blocked_during_active_render(client, project, settings, monkeypatch):
    import time

    from api.app.services.render_service import RenderResult

    def slow_render(project_id, project_dir, document, job_id=None):
        time.sleep(0.8)
        return RenderResult("exports/documentary_60s.mp4", "exports/short_vertical.mp4")

    monkeypatch.setattr("api.app.services.render_service.render_project", slow_render)
    assets_dir = settings.projects_dir / project["id"] / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    orphan = assets_dir / "idle-orphan.png"
    orphan.write_bytes(b"not an image")

    job = client.post(f"/api/projects/{project['id']}/render")
    assert job.status_code == 202
    resp = client.delete(f"/api/projects/{project['id']}/assets/idle-orphan.png")
    assert resp.status_code == 409
    assert orphan.is_file()
