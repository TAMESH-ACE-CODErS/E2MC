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


# =======================================================================
# Stage 6.1B remediation tests
# =======================================================================

import hashlib as _hashlib
import json as _json
import subprocess as _subprocess
import threading as _threading

from api.app.services import transcription as _transcription


def _source_dir(settings, project_id, source_id):
    return settings.projects_dir / project_id / "sources" / source_id


def _flaky_assemble_once(worker, monkeypatch):
    """Make _assemble raise SourceIngestError on its first call only."""
    original = worker._assemble
    state = {"calls": 0}

    def flaky(*args, **kwargs):
        state["calls"] += 1
        if state["calls"] == 1:
            raise source_service.SourceIngestError("assemble boom")
        return original(*args, **kwargs)

    monkeypatch.setattr(worker, "_assemble", flaky)
    return state


def test_model_change_retranscribes(client, project, sample_video, monkeypatch):
    """P2-1: a Model-A transcript checkpoint must not be reused under Model B."""
    orig_detect = source_service.detect_scenes
    state = {"fail": True}

    def flaky_detect(src, dur):
        if state["fail"]:
            raise source_service.SourceIngestError("detect boom")
        return orig_detect(src, dur)

    monkeypatch.setattr(source_service, "detect_scenes", flaky_detect)
    fake_a = FakeTranscriber()
    fake_a.model = "model-A"
    fake_a.segments = [{"start": 0.0, "end": 1.0, "text": "from A"}]
    client.app.state.source_worker.transcriber = fake_a
    sid = _upload(client, project["id"], sample_video).json()["id"]
    failed = _wait_for(client, project["id"], sid)
    assert failed["status"] == "FAILED" and failed["phase"] == "detecting_scenes"

    state["fail"] = False
    fake_b = FakeTranscriber()
    fake_b.model = "model-B"
    fake_b.segments = [{"start": 0.0, "end": 1.0, "text": "from B"}]
    client.app.state.source_worker.transcriber = fake_b
    assert client.post(f"/api/projects/{project['id']}/sources/{sid}/retry").status_code == 200
    done = _wait_for(client, project["id"], sid)
    assert done["status"] == "COMPLETED"
    assert fake_b.calls == 1, "Model B must be invoked after a model change"
    assert done["analysis"]["transcript"]["model"] == "model-B"
    assert done["analysis"]["transcript"]["segments"][0]["text"] == "from B"


def test_same_model_reuses_transcript_checkpoint(client, project, sample_video, monkeypatch):
    """P2-1 control: unchanged model/configuration reuses the checkpoint."""
    orig_detect = source_service.detect_scenes
    state = {"fail": True}

    def flaky_detect(src, dur):
        if state["fail"]:
            raise source_service.SourceIngestError("detect boom")
        return orig_detect(src, dur)

    monkeypatch.setattr(source_service, "detect_scenes", flaky_detect)
    fake = FakeTranscriber()
    client.app.state.source_worker.transcriber = fake
    sid = _upload(client, project["id"], sample_video).json()["id"]
    failed = _wait_for(client, project["id"], sid)
    assert failed["status"] == "FAILED"
    assert fake.calls == 1

    state["fail"] = False
    assert client.post(f"/api/projects/{project['id']}/sources/{sid}/retry").status_code == 200
    done = _wait_for(client, project["id"], sid)
    assert done["status"] == "COMPLETED"
    assert fake.calls == 1, "same configuration must reuse the transcript checkpoint"


def test_scene_config_change_regenerates_scenes(client, project, sample_video, monkeypatch):
    """P2-1: threshold change invalidates the scenes checkpoint."""
    worker = client.app.state.source_worker
    worker.transcriber = FakeTranscriber()
    _flaky_assemble_once(worker, monkeypatch)

    detect_calls = {"n": 0}
    orig_detect = source_service.detect_scenes

    def counting_detect(src, dur):
        detect_calls["n"] += 1
        return orig_detect(src, dur)

    monkeypatch.setattr(source_service, "detect_scenes", counting_detect)
    sid = _upload(client, project["id"], sample_video).json()["id"]
    failed = _wait_for(client, project["id"], sid)
    assert failed["status"] == "FAILED" and failed["phase"] == "finalizing"
    assert detect_calls["n"] == 1

    monkeypatch.setattr(source_service, "SCENE_DIFF_THRESHOLD", 25.0)
    assert client.post(f"/api/projects/{project['id']}/sources/{sid}/retry").status_code == 200
    done = _wait_for(client, project["id"], sid)
    assert done["status"] == "COMPLETED"
    assert detect_calls["n"] == 2, "threshold change must regenerate scenes"


def test_old_format_checkpoint_not_reused(client, project, sample_video, settings):
    """P2-1: checkpoints without fingerprints are never silently trusted."""
    from api.app.services.ai_service import AiProviderError

    worker = client.app.state.source_worker
    worker.transcriber = FakeTranscriber(error=AiProviderError("down"))
    sid = _upload(client, project["id"], sample_video).json()["id"]
    failed = _wait_for(client, project["id"], sid)
    assert failed["status"] == "FAILED" and failed["phase"] == "transcribing"

    sdir = _source_dir(settings, project["id"], sid)
    (sdir / "work" / "transcript.json").write_text(
        _json.dumps(
            {
                "sha256": failed["sha256"],
                "status": "ok",
                "engine": "fake",
                "model": "old-model",
                "segments": [{"start": 0.0, "end": 1.0, "text": "stale"}],
            }
        )
    )
    ok_fake = FakeTranscriber()
    worker.transcriber = ok_fake
    assert client.post(f"/api/projects/{project['id']}/sources/{sid}/retry").status_code == 200
    done = _wait_for(client, project["id"], sid)
    assert done["status"] == "COMPLETED"
    assert ok_fake.calls == 1, "old-format checkpoint must be ignored"
    assert done["analysis"]["transcript"]["segments"][0]["text"] == "Hello spoken."


def test_empty_media_checkpoint_rejected_and_recomputed(client, project, sample_video, settings):
    """P3 (audit B): semantically-empty probe checkpoint must not complete."""
    from api.app.services.ai_service import AiProviderError

    worker = client.app.state.source_worker
    worker.transcriber = FakeTranscriber(error=AiProviderError("down"))
    sid = _upload(client, project["id"], sample_video).json()["id"]
    failed = _wait_for(client, project["id"], sid)
    assert failed["status"] == "FAILED"

    sdir = _source_dir(settings, project["id"], sid)
    (sdir / "work" / "probe.json").write_text(
        _json.dumps({"sha256": failed["sha256"], "media": {}})
    )
    worker.transcriber = FakeTranscriber()
    assert client.post(f"/api/projects/{project['id']}/sources/{sid}/retry").status_code == 200
    done = _wait_for(client, project["id"], sid)
    assert done["status"] == "COMPLETED"
    media = done["analysis"]["media"]
    assert media["width"] == 320 and media["duration_seconds"] > 0
    for scene in done["analysis"]["scenes"]:
        assert scene["duration_seconds"] > 0
        assert scene["end"] > scene["start"]


def test_semantically_invalid_scenes_checkpoint_recomputed(client, project, sample_video, settings, monkeypatch):
    """P3: a fingerprinted scenes checkpoint with out-of-range scenes is
    rejected by semantic validation and regenerated."""
    worker = client.app.state.source_worker
    worker.transcriber = FakeTranscriber()
    _flaky_assemble_once(worker, monkeypatch)
    sid = _upload(client, project["id"], sample_video).json()["id"]
    failed = _wait_for(client, project["id"], sid)
    assert failed["status"] == "FAILED" and failed["phase"] == "finalizing"

    sdir = _source_dir(settings, project["id"], sid)
    scenes_path = sdir / "work" / "scenes.json"
    payload = _json.loads(scenes_path.read_text())
    payload["scenes"][0]["end"] = 9999.0  # fingerprint intact, semantics broken
    scenes_path.write_text(_json.dumps(payload))

    detect_calls = {"n": 0}
    orig_detect = source_service.detect_scenes

    def counting_detect(src, dur):
        detect_calls["n"] += 1
        return orig_detect(src, dur)

    monkeypatch.setattr(source_service, "detect_scenes", counting_detect)
    assert client.post(f"/api/projects/{project['id']}/sources/{sid}/retry").status_code == 200
    done = _wait_for(client, project["id"], sid)
    assert done["status"] == "COMPLETED"
    assert detect_calls["n"] == 1, "invalid scenes checkpoint must be regenerated"
    duration = done["analysis"]["media"]["duration_seconds"]
    for scene in done["analysis"]["scenes"]:
        assert scene["end"] <= duration + 0.001


def test_friendly_error_has_no_exception_class_name(client, project, sample_video):
    """P3: stored user-facing errors carry no raw exception class names."""
    from api.app.services.ai_service import AiProviderError

    client.app.state.source_worker.transcriber = FakeTranscriber(
        error=AiProviderError("provider down")
    )
    sid = _upload(client, project["id"], sample_video).json()["id"]
    failed = _wait_for(client, project["id"], sid)
    assert failed["status"] == "FAILED"
    assert failed["error"] == "provider down"
    assert "AiProviderError" not in failed["error"]


def test_ffprobe_version_field_labelled_correctly():
    """P3: tools.ffprobe must not report the ffmpeg banner verbatim."""
    versions = source_service.tool_versions()
    if versions.get("ffprobe") is not None:
        assert versions["ffprobe"].startswith("ffprobe version")
        assert not versions["ffprobe"].startswith("ffmpeg version")


def test_transcription_segments_semantics():
    """P3: text-only responses are malformed; genuinely empty is ok."""
    from api.app.services.ai_service import AiBadResponse

    with pytest.raises(AiBadResponse):
        _transcription.validate_segments({"text": "hello world"})
    assert _transcription.validate_segments({}) == []
    assert _transcription.validate_segments({"text": ""}) == []
    assert _transcription.validate_segments({"segments": []}) == []
    assert _transcription.validate_segments({"text": "x", "segments": []}) == []


def test_multipart_multiple_file_parts_rejected(client, project, settings):
    """P3: exactly one file part is accepted; two parts are rejected."""
    boundary = "----audit-multi"
    body = b""
    for fname, data in (("a.mp4", b"x" * 100), ("b.mp4", b"y" * 100)):
        body += f"--{boundary}\r\n".encode()
        body += f'Content-Disposition: form-data; name="file"; filename="{fname}"\r\n\r\n'.encode()
        body += data + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    resp = client.post(
        f"/api/projects/{project['id']}/sources",
        content=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    assert resp.status_code in (400, 422)
    assert client.get(f"/api/projects/{project['id']}/sources").json() == []
    sroot = settings.projects_dir / project["id"] / "sources"
    files = [p for p in sroot.rglob("*") if p.is_file()] if sroot.exists() else []
    assert files == []


def test_multipart_unexpected_field_rejected(client, project):
    resp = client.post(
        f"/api/projects/{project['id']}/sources",
        data={"note": "hi"},
        files={"file": ("a.mp4", b"x" * 100, "video/mp4")},
    )
    assert resp.status_code == 422
    assert client.get(f"/api/projects/{project['id']}/sources").json() == []


def test_multipart_wrong_field_name_rejected(client, project):
    resp = client.post(
        f"/api/projects/{project['id']}/sources",
        files={"video": ("a.mp4", b"x" * 100, "video/mp4")},
    )
    assert resp.status_code == 422
    assert client.get(f"/api/projects/{project['id']}/sources").json() == []


def test_concurrent_identical_uploads_single_row(settings):
    """P3: barrier-synchronized identical uploads create exactly one row
    and one source workspace (unique index + IntegrityError handling)."""
    from fastapi.testclient import TestClient

    from api.app.main import create_app

    app = create_app(settings)
    payload = b"z" * 3000
    results = []
    barrier = _threading.Barrier(6)

    def upload_same():
        barrier.wait()
        with TestClient(app) as c:
            pid = _pid_holder[0]
            r = c.post(
                f"/api/projects/{pid}/sources",
                files={"file": ("dup.mp4", payload, "video/mp4")},
            )
            results.append((r.status_code, r.json().get("id")))

    with TestClient(app) as c:
        pid = c.post("/api/projects", json={"name": "Race"}).json()["id"]
    _pid_holder = [pid]
    threads = [_threading.Thread(target=upload_same) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)

    statuses = sorted(s for s, _ in results)
    assert statuses == [200, 200, 200, 200, 200, 201], results
    assert len({sid for _, sid in results}) == 1
    sroot = settings.projects_dir / pid / "sources"
    dirs = [d for d in sroot.iterdir() if d.is_dir()] if sroot.exists() else []
    assert len(dirs) == 1
    assert not list(sroot.glob(".staging-*"))


def test_concurrent_retry_exactly_one_wins(client, project, sample_video):
    """P3: concurrent retries on a FAILED source — exactly one 200, rest 409."""
    from api.app.services.ai_service import AiProviderError
    from fastapi.testclient import TestClient

    worker = client.app.state.source_worker
    worker.transcriber = FakeTranscriber(error=AiProviderError("down"))
    sid = _upload(client, project["id"], sample_video).json()["id"]
    failed = _wait_for(client, project["id"], sid)
    assert failed["status"] == "FAILED"

    class SlowOk(FakeTranscriber):
        def transcribe(self, audio_path):
            time.sleep(3)
            return super().transcribe(audio_path)

    worker.transcriber = SlowOk()
    app = client.app
    codes = []
    barrier = _threading.Barrier(4)

    def retry():
        barrier.wait()
        with TestClient(app, raise_server_exceptions=False) as c:
            codes.append(c.post(f"/api/projects/{project['id']}/sources/{sid}/retry").status_code)

    threads = [_threading.Thread(target=retry) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert sorted(codes) == [200, 409, 409, 409], codes
    done = _wait_for(client, project["id"], sid)
    assert done["status"] == "COMPLETED"


# --- Stage 6.1B scene-detector fixtures (service level) ------------------


def _ffmpeg_bin():
    from e2mc.render.ffmpeg import get_ffmpeg

    return get_ffmpeg()


def _png_frame(folder: Path, name: str, color: str, size: str) -> Path:
    target = folder / name
    if not target.exists():
        result = _subprocess.run(
            [_ffmpeg_bin(), "-y", "-f", "lavfi", "-i", f"color=c={color}:s={size}:d=0.04:r=25",
             "-frames:v", "1", str(target)],
            capture_output=True, text=True, timeout=60,
        )
        assert result.returncode == 0, result.stderr[-500:]
    return target


def _concat_video(folder: Path, name: str, segments, fps) -> Path:
    """segments: list of (png_path, duration_seconds)."""
    lst = folder / f"{name}.txt"
    lines = []
    for png, dur in segments:
        lines.append(f"file '{png}'")
        lines.append(f"duration {dur}")
    lines.append(f"file '{segments[-1][0]}'")
    lst.write_text("\n".join(lines))
    out = folder / name
    if not out.exists():
        result = _subprocess.run(
            [_ffmpeg_bin(), "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
             "-vsync", "cfr", "-r", str(fps), "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-preset", "ultrafast", str(out)],
            capture_output=True, text=True, timeout=900,
        )
        assert result.returncode == 0, result.stderr[-600:]
    return out


@pytest.fixture(scope="module")
def scene_fixtures(tmp_path_factory):
    from e2mc.render.ffmpeg import get_ffmpeg

    folder = tmp_path_factory.mktemp("scene-fixtures")
    ff = get_ffmpeg()

    def gen(name, args):
        out = folder / name
        if not out.exists():
            result = _subprocess.run(
                [ff, "-y"] + args + [str(out)], capture_output=True, text=True, timeout=300
            )
            assert result.returncode == 0, (name, result.stderr[-600:])
        return out

    red = _png_frame(folder, "red.png", "red", "320x240")
    blue = _png_frame(folder, "blue.png", "blue", "320x240")
    green = _png_frame(folder, "green.png", "green", "320x240")
    yellow = _png_frame(folder, "yellow.png", "yellow", "320x240")
    white = _png_frame(folder, "white.png", "white", "320x240")

    multi = _concat_video(
        folder, "multi.mp4",
        [(red, 0.7), (blue, 1.2), (green, 0.45), (yellow, 0.65)], 30,
    )
    flicker = _concat_video(
        folder, "flicker.mp4",
        [(red if i % 2 == 0 else blue, 0.1) for i in range(30)], 10,
    )
    flicker_slow = _concat_video(
        folder, "flicker_slow.mp4",
        [(red if i % 2 == 0 else blue, 0.5) for i in range(40)], 2,
    )
    cuts05 = _concat_video(
        folder, "cuts05.mp4",
        [(red if i % 2 == 0 else blue, 0.5) for i in range(12)], 10,
    )
    flash_segments = []
    for _ in range(5):
        flash_segments.extend([(blue, 0.1)] * 19)
        flash_segments.append((white, 0.1))
    flash = _concat_video(folder, "flash.mp4", flash_segments, 10)
    static = gen(
        "static.mp4",
        ["-f", "lavfi", "-i", "color=c=slategray:s=320x240:r=10:d=6",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast"],
    )
    noise = gen(
        "noise.mp4",
        ["-f", "lavfi", "-i", "color=c=slategray:s=320x240:r=10:d=6",
         "-vf", "noise=alls=20:allf=t", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-preset", "ultrafast"],
    )
    pan = gen(
        "pan.mp4",
        ["-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:d=6",
         "-vf", "scroll=h=0.005", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-preset", "ultrafast"],
    )
    box = gen(
        "box.mp4",
        ["-f", "lavfi", "-i", "color=c=slategray:s=320x240:r=10:d=6",
         "-vf", r"drawbox=x='mod(t*40,300)':y=100:w=20:h=20:color=white:t=fill",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast"],
    )
    fade = gen(
        "fade.mp4",
        ["-f", "lavfi", "-i", "color=c=orange:s=320x240:r=10:d=6",
         "-vf", "fade=t=in:st=0:d=2,fade=t=out:st=4:d=2",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast"],
    )
    vfr = gen(
        "vfr.mp4",
        ["-f", "lavfi", "-i", "color=c=red:s=320x240:r=10:d=1.5",
         "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=30:d=1.5",
         "-filter_complex", "[0][1]concat=n=2:v=1:a=0[v]", "-map", "[v]",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-vsync", "vfr"],
    )
    black_small = _png_frame(folder, "black_s.png", "black", "160x120")
    white_small = _png_frame(folder, "white_s.png", "white", "160x120")
    longcuts = _concat_video(
        folder, "longcuts.mp4",
        [(black_small if i % 2 == 0 else white_small, 1.0) for i in range(600)], 2,
    )
    return {
        "multi": multi, "flicker": flicker, "flicker_slow": flicker_slow,
        "cuts05": cuts05, "flash": flash, "static": static, "noise": noise,
        "pan": pan, "box": box, "fade": fade, "vfr": vfr, "longcuts": longcuts,
    }


def _starts(path):
    from api.app.services.source_service import detect_scenes, probe_media

    media = probe_media(path)
    scenes, truncated = detect_scenes(path, media["duration_seconds"])
    return [s["start"] for s in scenes], truncated, media


def test_detector_static_no_false_positives(scene_fixtures):
    starts, truncated, _ = _starts(scene_fixtures["static"])
    assert starts == [0.0] and truncated is False


def test_detector_noise_no_false_positives(scene_fixtures):
    starts, _, _ = _starts(scene_fixtures["noise"])
    assert starts == [0.0]


def test_detector_pan_and_motion_no_false_positives(scene_fixtures):
    for key in ("pan", "box", "fade"):
        starts, _, _ = _starts(scene_fixtures[key])
        assert starts == [0.0], f"{key} produced false boundaries: {starts}"


def test_detector_fractional_cuts_and_merge(scene_fixtures):
    starts, truncated, _ = _starts(scene_fixtures["multi"])
    assert len(starts) == 3, starts  # 2.35 cut merged (<1s after 1.9)
    assert abs(starts[1] - 0.7) <= 0.15
    assert abs(starts[2] - 1.9) <= 0.15
    assert truncated is False


def test_detector_single_frame_flicker_detected(scene_fixtures):
    """P2-2 core: 1-frame alternating shots must not collapse to one scene."""
    starts, _, _ = _starts(scene_fixtures["flicker"])
    assert len(starts) >= 3, starts
    assert starts[1] <= 0.25


def test_detector_single_frame_shots_slow_fps(scene_fixtures):
    starts, _, _ = _starts(scene_fixtures["flicker_slow"])
    assert len(starts) >= 8, starts


def test_detector_rapid_cuts_half_second(scene_fixtures):
    starts, _, _ = _starts(scene_fixtures["cuts05"])
    assert abs(starts[1] - 0.5) <= 0.2
    assert len(starts) >= 5


def test_detector_vfr_cut_timestamp(scene_fixtures):
    starts, _, _ = _starts(scene_fixtures["vfr"])
    assert len(starts) == 2
    assert abs(starts[1] - 1.5) <= 0.25


def test_detector_flashes_bounded(scene_fixtures):
    """Periodic 1-frame flashes: at most ~one boundary per flash, not hundreds."""
    starts, truncated, _ = _starts(scene_fixtures["flash"])
    assert 1 <= len(starts) - 1 <= 6, starts
    assert truncated is False


def test_detector_truncation_at_cap(scene_fixtures):
    starts, truncated, media = _starts(scene_fixtures["longcuts"])
    assert media["duration_seconds"] >= 590
    assert truncated is True
    assert len(starts) == source_service.MAX_SCENES + 1


def test_detector_deterministic(scene_fixtures):
    first, _, _ = _starts(scene_fixtures["multi"])
    second, _, _ = _starts(scene_fixtures["multi"])
    assert first == second
