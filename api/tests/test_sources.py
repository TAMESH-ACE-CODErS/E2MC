"""Stage 6.1: source ingestion — upload security, phases, recovery."""

import time
from pathlib import Path

import pytest

from api.app import services as _services_pkg  # noqa: F401  (ensures package importable)
from api.app.services import source_service


@pytest.fixture(scope="module")
def sample_video(tmp_path_factory) -> Path:
    """3s lavfi video with a hard cut at 1.5s and a sine audio track."""
    from e2mc.render.ffmpeg import get_ffmpeg

    out_dir = tmp_path_factory.mktemp("source-fixture")
    target = out_dir / "sample.mp4"
    cmd = [
        get_ffmpeg(),
        "-y",
        "-f", "lavfi", "-i", "color=c=red:s=320x240:r=10:d=1.5",
        "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=10:d=1.5",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:d=3",
        "-filter_complex",
        "[0][1]concat=n=2:v=1:a=0[v];[2]aformat=sample_fmts=s16:channel_layouts=mono[a]",
        "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-shortest",
        str(target),
    ]
    import subprocess

    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-2000:]
    assert target.is_file() and target.stat().st_size > 0
    return target


class FakeTranscriber:
    engine = "fake"
    model = "fake-stt"

    def __init__(self, segments=None, error=None, on_call=None):
        self.segments = (
            segments
            if segments is not None
            else [
                {"start": 0.0, "end": 1.0, "text": "Hello spoken."},
                {"start": 1.0, "end": 2.0, "text": "Second line."},
            ]
        )
        self.error = error
        self.on_call = on_call
        self.calls = 0

    def transcribe(self, audio_path):
        self.calls += 1
        if self.on_call is not None:
            self.on_call()
        if self.error is not None:
            raise self.error
        return list(self.segments)


def _wait_for(client, project_id, source_id, statuses=("COMPLETED", "FAILED", "CANCELLED"), timeout=90):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = client.get(f"/api/projects/{project_id}/sources/{source_id}").json()
        if last["status"] in statuses:
            return last
        time.sleep(0.4)
    raise AssertionError(f"Source did not reach {statuses} in time; last={last}")


def _upload(client, project_id, path: Path, name=None):
    return client.post(
        f"/api/projects/{project_id}/sources",
        files={"file": (name or path.name, path.read_bytes(), "video/mp4")},
    )


def test_upload_processes_end_to_end(client, project, sample_video, settings):
    fake = FakeTranscriber()
    client.app.state.source_worker.transcriber = fake
    resp = _upload(client, project["id"], sample_video)
    assert resp.status_code == 201, resp.text
    summary = resp.json()
    assert summary["status"] == "QUEUED"

    done = _wait_for(client, project["id"], summary["id"])
    assert done["status"] == "COMPLETED"
    analysis = done["analysis"]
    assert analysis["schema_version"] == 1
    assert analysis["source"]["sha256"] == summary["sha256"]
    media = analysis["media"]
    assert 2.5 <= media["duration_seconds"] <= 3.5
    assert (media["width"], media["height"]) == (320, 240)
    assert media["audio_codec"]
    transcript = analysis["transcript"]
    assert transcript["status"] == "ok"
    assert [s["text"] for s in transcript["segments"]] == ["Hello spoken.", "Second line."]
    assert all(s["speaker"] is None for s in transcript["segments"])
    scenes = analysis["scenes"]
    assert len(scenes) >= 2
    cut = scenes[1]["start"]
    assert abs(cut - 1.5) <= 0.6, f"expected cut near 1.5s, got {cut} from {scenes}"
    thumbs = [s for s in scenes if s["thumbnail"]]
    assert thumbs, "expected at least one scene thumbnail"
    source_dir = settings.projects_dir / project["id"] / "sources" / summary["id"]
    assert (source_dir / thumbs[0]["thumbnail"]).is_file()
    assert not (source_dir / "work" / "audio.wav").exists(), "audio scratch removed on success"


def test_transcription_unavailable_still_completes(client, project, sample_video):
    client.app.state.source_worker.transcriber = None
    resp = _upload(client, project["id"], sample_video)
    done = _wait_for(client, project["id"], resp.json()["id"])
    assert done["status"] == "COMPLETED"
    assert done["analysis"]["transcript"]["status"] == "unavailable"
    assert done["analysis"]["scenes"]


def test_corrupt_upload_fails_cleanly(client, project, tmp_path, settings):
    bad = tmp_path / "broken.mp4"
    bad.write_bytes(b"this is not a video file at all" * 10)
    client.app.state.source_worker.transcriber = FakeTranscriber()
    resp = _upload(client, project["id"], bad)
    assert resp.status_code == 201
    done = _wait_for(client, project["id"], resp.json()["id"])
    assert done["status"] == "FAILED"
    assert done["phase"] == "probing"
    assert done["error"] and str(tmp_path) not in done["error"] and "C:\\" not in done["error"]


def test_duplicate_upload_dedupes_by_hash(client, project, sample_video):
    client.app.state.source_worker.transcriber = FakeTranscriber()
    first = _upload(client, project["id"], sample_video)
    second = _upload(client, project["id"], sample_video)
    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    listed = client.get(f"/api/projects/{project['id']}/sources").json()
    assert len(listed) == 1


def test_traversal_filename_sanitized(client, project, sample_video, settings):
    client.app.state.source_worker.transcriber = FakeTranscriber()
    resp = _upload(client, project["id"], sample_video, name="../../evil.mp4")
    assert resp.status_code == 201
    assert resp.json()["filename"] == "evil.mp4"
    created = settings.projects_dir / project["id"] / "sources" / resp.json()["id"] / "evil.mp4"
    assert created.is_file()
    assert not (settings.projects_dir / project["id"] / "evil.mp4").exists()


def test_sources_not_served_via_media_route(client, project, sample_video):
    client.app.state.source_worker.transcriber = FakeTranscriber()
    resp = _upload(client, project["id"], sample_video)
    sid = resp.json()["id"]
    assert client.get(f"/media/{project['id']}/sources/{sid}/evil.mp4").status_code == 404


def test_checkpoint_resume_after_transcription_failure(client, project, sample_video, monkeypatch):
    from api.app.services.ai_service import AiProviderError

    calls = {"probe": 0}
    original_probe = source_service.probe_media

    def counting_probe(path):
        calls["probe"] += 1
        return original_probe(path)

    monkeypatch.setattr(source_service, "probe_media", counting_probe)

    failing = FakeTranscriber(error=AiProviderError("provider down"))
    client.app.state.source_worker.transcriber = failing
    resp = _upload(client, project["id"], sample_video)
    sid = resp.json()["id"]
    failed = _wait_for(client, project["id"], sid)
    assert failed["status"] == "FAILED" and failed["phase"] == "transcribing"
    assert calls["probe"] == 1

    ok_fake = FakeTranscriber()
    client.app.state.source_worker.transcriber = ok_fake
    retry = client.post(f"/api/projects/{project['id']}/sources/{sid}/retry")
    assert retry.status_code == 200
    done = _wait_for(client, project["id"], sid)
    assert done["status"] == "COMPLETED"
    assert calls["probe"] == 1, "probe checkpoint reused on retry"
    assert ok_fake.calls == 1


def test_cancel_between_phases(client, project, sample_video, settings):
    session_factory = client.app.state.session_factory

    def request_cancel():
        from api.app.models import SourceAnalysis

        with session_factory() as session:
            row = session.query(SourceAnalysis).order_by(SourceAnalysis.created_at.desc()).first()
            row.cancel_requested = True
            session.commit()

    client.app.state.source_worker.transcriber = FakeTranscriber(on_call=request_cancel)
    resp = _upload(client, project["id"], sample_video)
    sid = resp.json()["id"]
    done = _wait_for(client, project["id"], sid, statuses=("CANCELLED", "COMPLETED"))
    assert done["status"] == "CANCELLED"
    assert done["analysis"] is None


def test_disk_space_preflight_fails_cleanly(client, project, sample_video, monkeypatch, settings):
    monkeypatch.setattr(source_service, "free_space_ok", lambda directory, needed: False)
    client.app.state.source_worker.transcriber = FakeTranscriber()
    resp = _upload(client, project["id"], sample_video)
    done = _wait_for(client, project["id"], resp.json()["id"])
    assert done["status"] == "FAILED"
    assert "disk space" in (done["error"] or "").lower()


def test_unknown_project_and_source(client, project):
    assert client.get("/api/projects/nope/sources").status_code == 404
    assert client.get(f"/api/projects/{project['id']}/sources/nope").status_code == 404


@pytest.fixture()
def tiny_source_app(settings, tmp_path):
    from api.app.main import create_app
    from fastapi.testclient import TestClient

    settings.max_source_bytes = 1024
    app = create_app(settings)
    with TestClient(app) as tiny:
        proj = tiny.post("/api/projects", json={"name": "Tiny"}).json()
        yield tiny, proj["id"], settings


def test_oversize_upload_rejected_and_cleaned(tiny_source_app, sample_video):
    client, pid, settings = tiny_source_app
    resp = _upload(client, pid, sample_video)
    assert resp.status_code == 413
    assert client.get(f"/api/projects/{pid}/sources").json() == []
    sources_root = settings.projects_dir / pid / "sources"
    leftovers = list(sources_root.rglob("*")) if sources_root.exists() else []
    files = [p for p in leftovers if p.is_file()]
    assert files == [], f"staging residue left behind: {files}"


def test_oversize_chunked_upload_rejected(tiny_source_app):
    client, pid, settings = tiny_source_app

    def gen():
        yield b"x" * 4096
        yield b"y" * 4096

    resp = client.post(
        f"/api/projects/{pid}/sources",
        content=gen(),
        headers={"Content-Type": "multipart/form-data; boundary=missing"},
    )
    # Chunked garbage is rejected (no file part / too large), never accepted.
    assert resp.status_code in (400, 413, 422)
    assert client.get(f"/api/projects/{pid}/sources").json() == []


def test_missing_content_length_valid_multipart_over_cap(tiny_source_app):
    """Chunked (no Content-Length) valid multipart: the endpoint's own byte
    counting must reject a file over the per-file cap, with no residue."""
    client, pid, settings = tiny_source_app
    boundary = "----e2mc-test-boundary"
    head = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="big.mp4"\r\n'
        "Content-Type: video/mp4\r\n\r\n"
    ).encode()
    body = head + b"x" * 2048 + f"\r\n--{boundary}--\r\n".encode()

    def gen():
        yield body[:512]
        yield body[512:]

    resp = client.post(
        f"/api/projects/{pid}/sources",
        content=gen(),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    assert resp.status_code == 413
    assert client.get(f"/api/projects/{pid}/sources").json() == []
    sources_root = settings.projects_dir / pid / "sources"
    files = [p for p in sources_root.rglob("*") if p.is_file()] if sources_root.exists() else []
    assert files == [], f"staging residue left behind: {files}"


def _run_upload_middleware(*, headers, chunks, source_max=1024):
    """Drive RequestSizeLimitMiddleware directly with a fake ASGI app."""
    import asyncio

    from api.app.middleware import RequestSizeLimitMiddleware

    sent = []
    state = {"app_called": False, "bytes": 0}
    incoming = [
        {"type": "http.request", "body": c, "more_body": i < len(chunks) - 1}
        for i, c in enumerate(chunks)
    ] or [{"type": "http.request", "body": b"", "more_body": False}]

    async def app(scope, receive, send):
        state["app_called"] = True
        while True:
            message = await receive()
            state["bytes"] += len(message.get("body", b""))
            if not message.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def receive():
        return incoming.pop(0)

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/projects/p1/sources",
        "headers": headers,
    }
    middleware = RequestSizeLimitMiddleware(app, max_bytes=10**9, source_max_bytes=source_max)
    asyncio.run(middleware(scope, receive, send))
    status = next(
        (m.get("status") for m in sent if m["type"] == "http.response.start"), None
    )
    return status, state


def test_middleware_misleading_content_length_still_capped():
    """A declared Content-Length smaller than the real body must not bypass
    the aggregate cap: bytes are counted as they stream through."""
    from api.app.middleware import SOURCE_UPLOAD_OVERHEAD_BYTES

    aggregate = 1024 + SOURCE_UPLOAD_OVERHEAD_BYTES
    half = aggregate // 2 + 10
    chunks = [b"x" * half, b"y" * (aggregate - half + 100)]
    status, state = _run_upload_middleware(
        headers=[(b"content-length", b"10")], chunks=chunks
    )
    assert status == 413


def test_middleware_missing_content_length_still_capped():
    """Without Content-Length (chunked), streamed bytes are counted and the
    upload is rejected once the aggregate cap is exceeded."""
    from api.app.middleware import SOURCE_UPLOAD_OVERHEAD_BYTES

    aggregate = 1024 + SOURCE_UPLOAD_OVERHEAD_BYTES
    half = aggregate // 2 + 10
    chunks = [b"x" * half, b"y" * (aggregate - half + 100)]
    status, state = _run_upload_middleware(headers=[], chunks=chunks)
    assert status == 413


def test_middleware_oversize_content_length_rejected_before_app():
    """A declared Content-Length over the aggregate cap is rejected early;
    the application is never invoked."""
    from api.app.middleware import SOURCE_UPLOAD_OVERHEAD_BYTES

    aggregate = 1024 + SOURCE_UPLOAD_OVERHEAD_BYTES
    status, state = _run_upload_middleware(
        headers=[(b"content-length", str(aggregate + 1).encode())],
        chunks=[b"small"],
    )
    assert status == 413
    assert state["app_called"] is False


def test_middleware_invalid_content_length_rejected():
    status, state = _run_upload_middleware(
        headers=[(b"content-length", b"not-a-number")], chunks=[b"small"]
    )
    assert status == 400
    assert state["app_called"] is False


def test_middleware_exact_aggregate_passes_intact():
    """Boundary overhead accounting: exactly cap + overhead is accepted and
    delivered byte-for-byte."""
    from api.app.middleware import SOURCE_UPLOAD_OVERHEAD_BYTES

    aggregate = 1024 + SOURCE_UPLOAD_OVERHEAD_BYTES
    status, state = _run_upload_middleware(
        headers=[(b"content-length", str(aggregate).encode())],
        chunks=[b"x" * (aggregate // 2), b"y" * (aggregate - aggregate // 2)],
    )
    assert status == 200
    assert state["bytes"] == aggregate


def test_middleware_under_cap_chunked_passes_intact():
    status, state = _run_upload_middleware(headers=[], chunks=[b"hello ", b"world"])
    assert status == 200
    assert state["bytes"] == 11
