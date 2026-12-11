"""Stage 6.3: clip generation — rendering, verification, lifecycle, API."""

import subprocess
import threading
import time
from pathlib import Path

import pytest

from api.app.services import clip_service
from api.tests.test_highlights import SEGMENTS, FakeTranscriber, _setup_source, _wait_highlights


@pytest.fixture(scope="module")
def long_video(tmp_path_factory) -> Path:
    from e2mc.render.ffmpeg import get_ffmpeg

    out_dir = tmp_path_factory.mktemp("clip-fixture")
    target = out_dir / "long.mp4"
    cmd = [
        get_ffmpeg(), "-y",
        "-f", "lavfi", "-i", "color=c=red:s=320x240:r=10:d=16",
        "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=10:d=16",
        "-f", "lavfi", "-i", "color=c=green:s=320x240:r=10:d=16",
        "-f", "lavfi", "-i", "color=c=yellow:s=320x240:r=10:d=16",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:d=64",
        "-filter_complex",
        "[0][1][2][3]concat=n=4:v=1:a=0[v];[4]aformat=sample_fmts=s16:channel_layouts=mono[a]",
        "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        "-c:a", "aac", "-shortest", str(target),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stderr[-1000:]
    return target


def _completed_highlights(client, project_id, long_video) -> dict:
    client.app.state.highlight_worker.provider = None
    source = _setup_source(client, project_id, long_video)
    resp = client.post(f"/api/projects/{project_id}/sources/{source['id']}/highlights")
    assert resp.status_code == 201, resp.text
    done = _wait_highlights(client, project_id, source["id"])
    assert done["status"] == "COMPLETED" and done["candidates"]
    return source, done


def _trigger(client, project_id, source_id, candidate_ids):
    return client.post(
        f"/api/projects/{project_id}/sources/{source_id}/highlights/clips",
        json={"candidate_ids": candidate_ids},
    )


def _wait_job(client, project_id, source_id, job_id, timeout=300):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = client.get(
            f"/api/projects/{project_id}/sources/{source_id}/highlights/clips/{job_id}"
        ).json()
        if last["status"] in ("COMPLETED", "FAILED", "CANCELLED"):
            return last
        time.sleep(0.5)
    raise AssertionError(f"clip job did not finish: {last}")


def _clip_file(settings, project_id, job_id) -> Path:
    return settings.projects_dir / project_id / "clips" / job_id / "clip.mp4"


def test_single_candidate_clip_e2e(client, project, long_video, settings):
    source, highlights = _completed_highlights(client, project["id"], long_video)
    cand = highlights["candidates"][0]
    resp = _trigger(client, project["id"], source["id"], [cand["id"]])
    assert resp.status_code == 201, resp.text
    job = resp.json()["jobs"][0]
    assert job["candidate_id"] == cand["id"]
    assert job["requested_start"] == cand["start_seconds"]
    assert job["requested_end"] == cand["end_seconds"]

    done = _wait_job(client, project["id"], source["id"], job["id"])
    assert done["status"] == "COMPLETED", done
    assert done["video_codec"] == "h264"
    assert done["audio_codec"] == "aac"
    assert "mp4" in (done["container"] or "")
    assert (done["output_width"], done["output_height"]) == (320, 240)
    assert done["size_bytes"] and done["size_bytes"] > 0
    tolerance = max(1.0, 0.03 * done["requested_duration"])
    assert abs(done["output_duration"] - done["requested_duration"]) <= tolerance

    path = _clip_file(settings, project["id"], job["id"])
    assert path.is_file()

    # Independent probe of the produced file.
    from e2mc.verify.ffprobe import probe

    info = probe(path)
    video = next(s for s in info["streams"] if s.get("codec_type") == "video")
    assert video["codec_name"] == "h264"
    assert (video["width"], video["height"]) == (320, 240)

    # Guarded media serving incl. range request.
    media = client.get(done["media_path"])
    assert media.status_code == 200
    assert len(media.content) == done["size_bytes"]
    ranged = client.get(done["media_path"], headers={"Range": "bytes=0-99"})
    assert ranged.status_code == 206
    assert len(ranged.content) == 100


def test_multiple_candidates(client, project, long_video):
    source, highlights = _completed_highlights(client, project["id"], long_video)
    ids = [c["id"] for c in highlights["candidates"][:2]]
    if len(ids) < 2:
        pytest.skip("fixture produced fewer than two candidates")
    resp = _trigger(client, project["id"], source["id"], ids)
    assert resp.status_code == 201, resp.text
    jobs = resp.json()["jobs"]
    assert len(jobs) == 2
    for job in jobs:
        done = _wait_job(client, project["id"], source["id"], job["id"])
        assert done["status"] == "COMPLETED", done


def test_invalid_candidate_ids_rejected(client, project, long_video):
    source, highlights = _completed_highlights(client, project["id"], long_video)
    resp = _trigger(client, project["id"], source["id"], ["no-such-candidate"])
    assert resp.status_code == 422
    listed = client.get(f"/api/projects/{project['id']}/sources/{source['id']}/highlights/clips").json()
    assert listed == []
    # Mixed valid + invalid: nothing created.
    good = highlights["candidates"][0]["id"]
    resp = _trigger(client, project["id"], source["id"], [good, "bogus"])
    assert resp.status_code == 422
    listed = client.get(f"/api/projects/{project['id']}/sources/{source['id']}/highlights/clips").json()
    assert listed == []


def test_cross_project_candidate_rejected(client, project, long_video):
    source_a, highlights_a = _completed_highlights(client, project["id"], long_video)
    other = client.post("/api/projects", json={"name": "Other"}).json()
    source_b, _ = _completed_highlights(client, other["id"], long_video)
    foreign_id = highlights_a["candidates"][0]["id"]
    resp = _trigger(client, other["id"], source_b["id"], [foreign_id])
    assert resp.status_code == 422
    assert client.get(f"/api/projects/{other['id']}/sources/nope/highlights/clips").status_code == 404
    assert _trigger(client, "nope", source_b["id"], [foreign_id]).status_code == 404


def test_trigger_requires_completed_highlights(client, project, long_video):
    source = _setup_source(client, project["id"], long_video)
    resp = _trigger(client, project["id"], source["id"], ["whatever"])
    assert resp.status_code == 409


def test_idempotent_trigger_returns_same_job(client, project, long_video):
    source, highlights = _completed_highlights(client, project["id"], long_video)
    cand_id = highlights["candidates"][0]["id"]
    first = _trigger(client, project["id"], source["id"], [cand_id])
    assert first.status_code == 201
    job_id = first.json()["jobs"][0]["id"]
    done = _wait_job(client, project["id"], source["id"], job_id)
    assert done["status"] == "COMPLETED"
    again = _trigger(client, project["id"], source["id"], [cand_id])
    assert again.status_code == 200
    assert again.json()["jobs"][0]["id"] == job_id
    listed = client.get(f"/api/projects/{project['id']}/sources/{source['id']}/highlights/clips").json()
    assert len(listed) == 1


def test_concurrent_trigger_single_job(client, project, long_video, settings):
    from api.app.models import ClipJob
    from fastapi.testclient import TestClient

    source, highlights = _completed_highlights(client, project["id"], long_video)
    cand_id = highlights["candidates"][0]["id"]
    app = client.app
    codes = []
    barrier = threading.Barrier(4)

    def trigger():
        barrier.wait()
        with TestClient(app) as c:
            codes.append(
                c.post(
                    f"/api/projects/{project['id']}/sources/{source['id']}/highlights/clips",
                    json={"candidate_ids": [cand_id]},
                ).status_code
            )

    threads = [threading.Thread(target=trigger) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert all(code in (200, 201) for code in codes), codes
    assert codes.count(201) == 1, codes
    with _session(settings) as sen:
        count = sen.query(ClipJob).filter(ClipJob.candidate_id == cand_id).count()
    assert count == 1


def _session(settings):
    from api.app.db import build_engine, build_session_factory

    return build_session_factory(build_engine(settings))()


def test_retry_after_render_failure(client, project, long_video, settings):
    source, highlights = _completed_highlights(client, project["id"], long_video)
    cand = highlights["candidates"][0]
    source_path = (
        settings.projects_dir / project["id"] / "sources" / source["id"] / source["filename"]
    )
    original_bytes = source_path.read_bytes()
    source_path.write_bytes(b"corrupted-not-a-video" * 100)
    try:
        resp = _trigger(client, project["id"], source["id"], [cand["id"]])
        job_id = resp.json()["jobs"][0]["id"]
        failed = _wait_job(client, project["id"], source["id"], job_id)
        assert failed["status"] == "FAILED", failed
        assert failed["error"]
        assert str(settings.projects_dir) not in failed["error"]
        assert not _clip_file(settings, project["id"], job_id).exists()
        job_dir = settings.projects_dir / project["id"] / "clips" / job_id
        assert not (job_dir / "work" / "render.tmp.mp4").exists()
    finally:
        source_path.write_bytes(original_bytes)

    retry = client.post(
        f"/api/projects/{project['id']}/sources/{source['id']}/highlights/clips/{job_id}/retry"
    )
    assert retry.status_code == 200, retry.text
    done = _wait_job(client, project["id"], source["id"], job_id)
    assert done["status"] == "COMPLETED"
    assert _clip_file(settings, project["id"], job_id).is_file()
    # Retry on COMPLETED conflicts.
    assert client.post(
        f"/api/projects/{project['id']}/sources/{source['id']}/highlights/clips/{job_id}/retry"
    ).status_code == 409


def test_ffmpeg_unavailable_fails_cleanly(client, project, long_video, settings, monkeypatch):
    source, highlights = _completed_highlights(client, project["id"], long_video)
    cand = highlights["candidates"][0]
    monkeypatch.setattr("e2mc.render.ffmpeg.get_ffmpeg", lambda: "/nonexistent/ffmpeg-xyz")
    resp = _trigger(client, project["id"], source["id"], [cand["id"]])
    job_id = resp.json()["jobs"][0]["id"]
    failed = _wait_job(client, project["id"], source["id"], job_id)
    assert failed["status"] == "FAILED"
    assert "/nonexistent" not in (failed["error"] or "")
    assert not _clip_file(settings, project["id"], job_id).exists()


def test_verify_failure_fails_and_retry_recovers(client, project, long_video, settings, monkeypatch):
    from e2mc.errors import VerifyError

    source, highlights = _completed_highlights(client, project["id"], long_video)
    cand = highlights["candidates"][0]

    def bad_decode(path, timeout_seconds):
        raise clip_service.ClipRenderError("synthetic decode failure")

    monkeypatch.setattr(clip_service, "_strict_decode_check", bad_decode)
    resp = _trigger(client, project["id"], source["id"], [cand["id"]])
    job_id = resp.json()["jobs"][0]["id"]
    failed = _wait_job(client, project["id"], source["id"], job_id)
    assert failed["status"] == "FAILED"
    assert failed["phase"] == "verifying"
    assert not _clip_file(settings, project["id"], job_id).exists()

    monkeypatch.undo()
    retry = client.post(
        f"/api/projects/{project['id']}/sources/{source['id']}/highlights/clips/{job_id}/retry"
    )
    assert retry.status_code == 200
    done = _wait_job(client, project["id"], source["id"], job_id)
    assert done["status"] == "COMPLETED"


def test_cancel_queued_job(client, project, long_video, settings):
    from api.app.models import ClipJob

    source, highlights = _completed_highlights(client, project["id"], long_video)
    cand = highlights["candidates"][0]
    sf = client.app.state.session_factory
    from api.app.models import HighlightAnalysis

    job_id = "cd" * 16
    with sf() as sen:
        ha = sen.query(HighlightAnalysis).filter_by(source_analysis_id=source["id"]).first()
        sen.add(
            ClipJob(
                id=job_id,
                project_id=project["id"],
                source_analysis_id=source["id"],
                highlight_analysis_id=ha.id,
                candidate_id=cand["id"],
                profile="original",
                candidate_title=cand["title"],
                requested_start=cand["start_seconds"],
                requested_end=cand["end_seconds"],
                requested_duration=cand["duration_seconds"],
            )
        )
        sen.commit()

    resp = client.post(
        f"/api/projects/{project['id']}/sources/{source['id']}/highlights/clips/{job_id}/cancel"
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "CANCELLED"
    # Second cancel conflicts.
    assert client.post(
        f"/api/projects/{project['id']}/sources/{source['id']}/highlights/clips/{job_id}/cancel"
    ).status_code == 409
    # Retry from cancelled works and completes.
    retry = client.post(
        f"/api/projects/{project['id']}/sources/{source['id']}/highlights/clips/{job_id}/retry"
    )
    assert retry.status_code == 200
    done = _wait_job(client, project["id"], source["id"], job_id)
    assert done["status"] == "COMPLETED"


def test_cancel_during_render(client, project, long_video, settings, monkeypatch):
    source, highlights = _completed_highlights(client, project["id"], long_video)
    cand = highlights["candidates"][0]
    original_render = clip_service.render_clip

    def slow_render(**kwargs):
        deadline = time.time() + 30
        while time.time() < deadline:
            if kwargs["should_cancel"]():
                raise clip_service.ClipCancelled()
            time.sleep(0.1)
        return original_render(**kwargs)

    monkeypatch.setattr(clip_service, "render_clip", slow_render)
    # Worker module imported the function into its namespace via the package.
    from api.app.services import clip_worker

    monkeypatch.setattr(clip_worker.clip_service, "render_clip", slow_render)

    resp = _trigger(client, project["id"], source["id"], [cand["id"]])
    job_id = resp.json()["jobs"][0]["id"]
    deadline = time.time() + 60
    while time.time() < deadline:
        detail = client.get(
            f"/api/projects/{project['id']}/sources/{source['id']}/highlights/clips/{job_id}"
        ).json()
        if detail["status"] == "RUNNING":
            break
        time.sleep(0.1)
    assert detail["status"] == "RUNNING"
    cancel = client.post(
        f"/api/projects/{project['id']}/sources/{source['id']}/highlights/clips/{job_id}/cancel"
    )
    assert cancel.status_code == 200
    done = _wait_job(client, project["id"], source["id"], job_id)
    assert done["status"] == "CANCELLED", done
    assert not _clip_file(settings, project["id"], job_id).exists()
    monkeypatch.undo()


def test_restart_recovery_seeded_queued(client, project, long_video, settings):
    from api.app.main import create_app
    from api.app.models import ClipJob, HighlightAnalysis
    from fastapi.testclient import TestClient

    source, highlights = _completed_highlights(client, project["id"], long_video)
    cand = highlights["candidates"][0]
    sf = client.app.state.session_factory
    job_id = "ef" * 16
    with sf() as sen:
        ha = sen.query(HighlightAnalysis).filter_by(source_analysis_id=source["id"]).first()
        sen.add(
            ClipJob(
                id=job_id,
                project_id=project["id"],
                source_analysis_id=source["id"],
                highlight_analysis_id=ha.id,
                candidate_id=cand["id"],
                profile="original",
                candidate_title=cand["title"],
                requested_start=cand["start_seconds"],
                requested_end=cand["end_seconds"],
                requested_duration=cand["duration_seconds"],
            )
        )
        sen.commit()

    app2 = create_app(settings)
    with TestClient(app2) as c2:
        done = _wait_job(c2, project["id"], source["id"], job_id)
    assert done["status"] == "COMPLETED"
    assert _clip_file(settings, project["id"], job_id).is_file()


def test_render_clip_without_audio_service_level(tmp_path):
    from e2mc.render.ffmpeg import get_ffmpeg

    src = tmp_path / "silent.mp4"
    cmd = [
        get_ffmpeg(), "-y", "-f", "lavfi", "-i", "color=c=navy:s=320x240:r=10:d=6",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src),
    ]
    assert subprocess.run(cmd, capture_output=True, timeout=120).returncode == 0
    dest = tmp_path / "out.tmp.mp4"
    clip_service.render_clip(
        source_path=src, start=1.0, end=5.0, dest_tmp=dest, has_audio=False,
        should_cancel=lambda: False, timeout_seconds=300,
    )
    info = clip_service.verify_clip(
        dest, requested_duration=4.0, expected_width=320, expected_height=240, has_audio=False
    )
    assert info["video_codec"] == "h264"
    assert info["audio_codec"] is None
    assert abs(info["duration_seconds"] - 4.0) <= 1.0


def test_media_route_guards_clips(client, project, long_video):
    source, highlights = _completed_highlights(client, project["id"], long_video)
    cand = highlights["candidates"][0]
    resp = _trigger(client, project["id"], source["id"], [cand["id"]])
    job_id = resp.json()["jobs"][0]["id"]
    _wait_job(client, project["id"], source["id"], job_id)
    base = f"/media/{project['id']}/clips/{job_id}"
    assert client.get(f"{base}/clip.mp4").status_code == 200
    assert client.get(f"{base}/../sources").status_code == 404
    assert client.get(f"/media/{project['id']}/clips/{job_id}/work/render.tmp.mp4").status_code == 404
    assert client.get(f"/media/other-project/clips/{job_id}/clip.mp4").status_code == 404


def test_old_database_gains_clip_table(settings):
    """Startup on a DB created before clip_jobs existed recreates it additively."""
    import sqlite3

    from api.app.main import create_app

    app = create_app(settings)
    db_path = settings.data_dir / "test.db"
    con = sqlite3.connect(str(db_path))
    con.execute("DROP TABLE clip_jobs")
    con.execute("INSERT INTO projects (id,name,description,status,document_json,created_at,updated_at) VALUES ('keep1','Keep','','ACTIVE','{}','2026-01-01','2026-01-01')")
    con.commit()
    con.close()
    create_app(settings)  # must recreate clip_jobs without touching projects
    con = sqlite3.connect(str(db_path))
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    kept = con.execute("SELECT COUNT(*) FROM projects WHERE id='keep1'").fetchone()[0]
    con.close()
    assert "clip_jobs" in tables
    assert kept == 1


# --- Stage 6.3B: duration tolerance + duration-source selection -----------


def _mock_verify_env(tmp_path, monkeypatch, *, video_duration=2.0, fmt_duration=2.0,
                     fps="30/1", audio=True, audio_duration=None, start_time=None):
    """Real dummy file + crafted ffprobe metadata (decode stubbed)."""
    dummy = tmp_path / "dummy.mp4"
    dummy.write_bytes(b"\0" * 1024)
    video = {
        "codec_type": "video", "codec_name": "h264", "width": 320, "height": 240,
        "avg_frame_rate": fps,
    }
    if video_duration != "missing":
        video["duration"] = video_duration
    streams = [video]
    if audio:
        audio_stream = {"codec_type": "audio", "codec_name": "aac"}
        if audio_duration is not None:
            audio_stream["duration"] = audio_duration
        streams.append(audio_stream)
    fmt = {"format_name": "mov,mp4,m4a,3gp,3g2,mj2"}
    if fmt_duration != "missing":
        fmt["duration"] = fmt_duration
    if start_time is not None:
        fmt["start_time"] = start_time
        video["start_time"] = start_time
    info = {"streams": streams, "format": fmt}
    monkeypatch.setattr(clip_service, "ffprobe_probe", lambda p: info)
    monkeypatch.setattr(clip_service, "_strict_decode_check", lambda path, timeout_seconds: None)
    return dummy


def _verify(dummy, requested, has_audio=True):
    return clip_service.verify_clip(
        dummy, requested_duration=requested, expected_width=320,
        expected_height=240, has_audio=has_audio,
    )


def test_tolerance_rejects_materially_wrong_short_clip(tmp_path, monkeypatch):
    """P3-1 regression: 3.0s actual vs 2.0s requested must fail."""
    dummy = _mock_verify_env(tmp_path, monkeypatch, video_duration=3.0, fmt_duration=3.0)
    with pytest.raises(clip_service.ClipRenderError):
        _verify(dummy, 2.0)


def test_tolerance_floor_boundaries_short_clip(tmp_path, monkeypatch):
    dummy = _mock_verify_env(tmp_path, monkeypatch, video_duration=2.24, fmt_duration=2.24)
    assert _verify(dummy, 2.0)["duration_seconds"] == 2.24
    dummy = _mock_verify_env(tmp_path, monkeypatch, video_duration=2.26, fmt_duration=2.26)
    with pytest.raises(clip_service.ClipRenderError):
        _verify(dummy, 2.0)


def test_tolerance_long_clip_cap(tmp_path, monkeypatch):
    dummy = _mock_verify_env(tmp_path, monkeypatch, video_duration=90.9, fmt_duration=90.9)
    assert _verify(dummy, 90.0)["duration_seconds"] == 90.9
    dummy = _mock_verify_env(tmp_path, monkeypatch, video_duration=91.4, fmt_duration=91.4)
    with pytest.raises(clip_service.ClipRenderError):
        _verify(dummy, 90.0)


def test_tolerance_frame_rate_term(tmp_path, monkeypatch):
    """Low-fps sources get a bounded frame term: tol = 0.5s at 2 fps."""
    dummy = _mock_verify_env(tmp_path, monkeypatch, video_duration=2.4, fmt_duration=2.4, fps="2/1")
    assert _verify(dummy, 2.0)["duration_seconds"] == 2.4
    dummy = _mock_verify_env(tmp_path, monkeypatch, video_duration=2.6, fmt_duration=2.6, fps="2/1")
    with pytest.raises(clip_service.ClipRenderError):
        _verify(dummy, 2.0)


def test_video_duration_preferred_over_container(tmp_path, monkeypatch):
    """P3-2: video-stream duration governs; a correct-looking container
    cannot rescue a materially wrong video duration (and vice versa)."""
    dummy = _mock_verify_env(tmp_path, monkeypatch, video_duration=2.0, fmt_duration=9.9)
    assert _verify(dummy, 2.0)["duration_seconds"] == 2.0
    dummy = _mock_verify_env(tmp_path, monkeypatch, video_duration=5.0, fmt_duration=2.0)
    with pytest.raises(clip_service.ClipRenderError):
        _verify(dummy, 2.0)


def test_container_fallback_when_video_duration_missing(tmp_path, monkeypatch):
    dummy = _mock_verify_env(tmp_path, monkeypatch, video_duration="missing", fmt_duration=2.0)
    assert _verify(dummy, 2.0)["duration_seconds"] == 2.0
    dummy = _mock_verify_env(tmp_path, monkeypatch, video_duration="missing", fmt_duration=7.0)
    with pytest.raises(clip_service.ClipRenderError):
        _verify(dummy, 2.0)


def test_invalid_video_duration_falls_back_safely(tmp_path, monkeypatch):
    for bad in ("N/A", "nan", float("nan"), float("inf"), 0, -1):
        dummy = _mock_verify_env(tmp_path, monkeypatch, video_duration=bad, fmt_duration=2.0)
        assert _verify(dummy, 2.0)["duration_seconds"] == 2.0, bad


def test_both_durations_invalid_fails_and_start_time_ignored(tmp_path, monkeypatch):
    dummy = _mock_verify_env(
        tmp_path, monkeypatch, video_duration="missing", fmt_duration="missing", start_time=7.5
    )
    with pytest.raises(clip_service.ClipRenderError):
        _verify(dummy, 2.0)


def test_audio_duration_does_not_govern(tmp_path, monkeypatch):
    dummy = _mock_verify_env(
        tmp_path, monkeypatch, video_duration=2.0, fmt_duration=2.0, audio_duration=99.0
    )
    assert _verify(dummy, 2.0)["duration_seconds"] == 2.0


def test_nonfinite_requested_duration_rejected(tmp_path, monkeypatch):
    dummy = _mock_verify_env(tmp_path, monkeypatch)
    for bad in (float("nan"), float("inf"), 0.0, -1.0):
        with pytest.raises(clip_service.ClipRenderError):
            _verify(dummy, bad)


def test_small_container_stream_delta_accepted(tmp_path, monkeypatch):
    """Legitimate container/stream deltas (~0.1s) still pass."""
    dummy = _mock_verify_env(tmp_path, monkeypatch, video_duration=2.95, fmt_duration=3.05)
    assert _verify(dummy, 3.0)["duration_seconds"] == 2.95


def test_real_short_clip_verifies(tmp_path, long_video):
    """Real-media control: a genuine 2s render passes the tightened rule."""
    dest = tmp_path / "short.tmp.mp4"
    clip_service.render_clip(
        source_path=long_video, start=4.0, end=6.0, dest_tmp=dest, has_audio=True,
        should_cancel=lambda: False, timeout_seconds=300,
    )
    info = clip_service.verify_clip(
        dest, requested_duration=2.0, expected_width=320, expected_height=240, has_audio=True
    )
    assert abs(info["duration_seconds"] - 2.0) <= 0.25


# --- Stage 6.3D: strict decode integrity (truncated/corrupt outputs) ------


def _rendered_six_second_clip(tmp_path, long_video) -> Path:
    dest = tmp_path / "good.tmp.mp4"
    clip_service.render_clip(
        source_path=long_video, start=2.0, end=8.0, dest_tmp=dest, has_audio=True,
        should_cancel=lambda: False, timeout_seconds=300,
    )
    return dest


def _verify6(path):
    return clip_service.verify_clip(
        path, requested_duration=6.0, expected_width=320, expected_height=240, has_audio=True
    )


def test_strict_decode_accepts_valid_faststart_clip(tmp_path, long_video):
    good = _rendered_six_second_clip(tmp_path, long_video)
    info = _verify6(good)
    assert abs(info["duration_seconds"] - 6.0) <= 0.25


@pytest.mark.parametrize("fraction", [0.5, 0.9, 0.99])
def test_strict_decode_rejects_truncations(tmp_path, long_video, fraction):
    """P2 regression: faststart moov survives truncation, so only strict
    (-xerror) decoding catches missing/corrupt tail data."""
    good = _rendered_six_second_clip(tmp_path, long_video)
    data = good.read_bytes()
    cut = tmp_path / f"trunc_{int(fraction * 100)}.mp4"
    cut.write_bytes(data[: int(len(data) * fraction)])
    with pytest.raises(clip_service.ClipRenderError):
        _verify6(cut)


def test_strict_decode_rejects_mid_file_corruption(tmp_path, long_video):
    good = _rendered_six_second_clip(tmp_path, long_video)
    blob = bytearray(good.read_bytes())
    offset = int(len(blob) * 0.55)
    for k in range(offset, min(len(blob), offset + 4096)):
        blob[k] ^= 0xFF
    corrupt = tmp_path / "mid-corrupt.mp4"
    corrupt.write_bytes(bytes(blob))
    with pytest.raises(clip_service.ClipRenderError):
        _verify6(corrupt)


def test_strict_decode_rejects_zeroed_tail(tmp_path, long_video):
    good = _rendered_six_second_clip(tmp_path, long_video)
    blob = bytearray(good.read_bytes())
    for k in range(int(len(blob) * 0.9), len(blob)):
        blob[k] = 0
    corrupt = tmp_path / "zeroed-tail.mp4"
    corrupt.write_bytes(bytes(blob))
    with pytest.raises(clip_service.ClipRenderError):
        _verify6(corrupt)


def test_strict_decode_rejects_header_only_truncation(tmp_path, long_video):
    good = _rendered_six_second_clip(tmp_path, long_video)
    data = good.read_bytes()
    cut = tmp_path / "head-only.mp4"
    cut.write_bytes(data[: max(1, len(data) // 20)])
    with pytest.raises(clip_service.ClipRenderError):
        _verify6(cut)


def test_strict_decode_timeout_fails_safely(tmp_path, long_video):
    good = _rendered_six_second_clip(tmp_path, long_video)
    # Negative timeout puts the deadline unambiguously in the past on the
    # first poll (0 races the first tick against process startup).
    with pytest.raises(clip_service.ClipRenderError, match="timed out"):
        clip_service._strict_decode_check(good, timeout_seconds=-1)


def test_truncated_render_never_publishes_completed_clip(
    client, project, long_video, settings, monkeypatch
):
    """Worker level: a render truncated after encode fails verification,
    publishes no final file, and cleans temporary output."""
    source, highlights = _completed_highlights(client, project["id"], long_video)
    cand = highlights["candidates"][0]
    original_render = clip_service.render_clip

    def truncating_render(**kwargs):
        original_render(**kwargs)
        dest = kwargs["dest_tmp"]
        data = dest.read_bytes()
        dest.write_bytes(data[: len(data) // 2])

    monkeypatch.setattr(clip_service, "render_clip", truncating_render)
    resp = _trigger(client, project["id"], source["id"], [cand["id"]])
    job_id = resp.json()["jobs"][0]["id"]
    failed = _wait_job(client, project["id"], source["id"], job_id)
    assert failed["status"] == "FAILED", failed
    assert failed["phase"] == "verifying"
    assert not _clip_file(settings, project["id"], job_id).exists()
    work_dir = settings.projects_dir / project["id"] / "clips" / job_id / "work"
    assert not (work_dir / "render.tmp.mp4").exists()
