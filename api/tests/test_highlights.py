"""Stage 6.2: highlight detection — generation, scoring, AI refinement,
persistence, API lifecycle and concurrency."""

import json
import subprocess
import threading
import time
from pathlib import Path

import pytest

from api.app.services import highlight_service
from api.app.services.ai_service import AiProviderError


@pytest.fixture(scope="module")
def long_video(tmp_path_factory) -> Path:
    """64s lavfi video (color cuts every 16s + sine) for candidate windows."""
    from e2mc.render.ffmpeg import get_ffmpeg

    out_dir = tmp_path_factory.mktemp("highlight-fixture")
    target = out_dir / "long.mp4"
    cmd = [
        get_ffmpeg(),
        "-y",
        "-f", "lavfi", "-i", "color=c=red:s=320x240:r=10:d=16",
        "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=10:d=16",
        "-f", "lavfi", "-i", "color=c=green:s=320x240:r=10:d=16",
        "-f", "lavfi", "-i", "color=c=yellow:s=320x240:r=10:d=16",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:d=64",
        "-filter_complex",
        "[0][1][2][3]concat=n=4:v=1:a=0[v];[4]aformat=sample_fmts=s16:channel_layouts=mono[a]",
        "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        "-c:a", "aac", "-shortest",
        str(target),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stderr[-1000:]
    return target


# A crafted transcript: hook question + explanatory payoff, then filler.
SEGMENTS = [
    {"start": 0.0, "end": 4.0, "text": "Welcome back to the channel, today we look at retention."},
    {"start": 4.0, "end": 9.0, "text": "Have you ever wondered why your videos stop growing at a thousand views?"},
    {"start": 9.0, "end": 16.0, "text": "The reason is simple: retention drops in the first thirty seconds because viewers feel confused about what the video promises."},
    {"start": 16.0, "end": 23.0, "text": "Here is the fix with three steps: open with the payoff, then explain how you got there step by step."},
    {"start": 23.0, "end": 31.0, "text": "That is why channels with a strong first ten seconds keep growing, and the result compounds every single week."},
    {"start": 31.0, "end": 38.0, "text": "Anyway, let us look at some comments and a few channel updates for today."},
    {"start": 38.0, "end": 46.0, "text": "So the next thing is this other topic we mentioned briefly before the break."},
    {"start": 46.0, "end": 54.0, "text": "And then we should probably talk about the schedule for next week sometime."},
    {"start": 54.0, "end": 64.0, "text": "Thanks for watching, and see you in the next one very soon."},
]
DURATION = 64.0
SCENES = [
    {"index": 0, "start": 0.0, "end": 16.0, "duration_seconds": 16.0, "thumbnail": None},
    {"index": 1, "start": 16.0, "end": 32.0, "duration_seconds": 16.0, "thumbnail": None},
    {"index": 2, "start": 32.0, "end": 48.0, "duration_seconds": 16.0, "thumbnail": None},
    {"index": 3, "start": 48.0, "end": 64.0, "duration_seconds": 16.0, "thumbnail": None},
]


class FakeTranscriber:
    engine = "fake"
    model = "fake-stt"

    def __init__(self, segments=None, error=None):
        self.segments = SEGMENTS if segments is None else segments
        self.error = error
        self.calls = 0

    def transcribe(self, audio_path):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return list(self.segments)


class FakeProvider:
    model = "fake-chat"

    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = 0
        self.last_user = None

    def complete(self, *, system, user):
        self.calls += 1
        self.last_user = user
        if self.error is not None:
            raise self.error
        return self.response, None


def _setup_source(client, project_id, long_video, segments=SEGMENTS, transcriber="fake"):
    """Upload + complete source analysis; return source summary."""
    if transcriber == "fake":
        client.app.state.source_worker.transcriber = FakeTranscriber(segments)
    elif transcriber is None:
        client.app.state.source_worker.transcriber = None
    else:
        client.app.state.source_worker.transcriber = transcriber
    resp = client.post(
        f"/api/projects/{project_id}/sources",
        files={"file": ("long.mp4", long_video.read_bytes(), "video/mp4")},
    )
    assert resp.status_code == 201, resp.text
    sid = resp.json()["id"]
    deadline = time.time() + 180
    while time.time() < deadline:
        detail = client.get(f"/api/projects/{project_id}/sources/{sid}").json()
        if detail["status"] in ("COMPLETED", "FAILED", "CANCELLED"):
            break
        time.sleep(0.4)
    assert detail["status"] == "COMPLETED", detail
    return detail


def _trigger(client, project_id, source_id):
    return client.post(f"/api/projects/{project_id}/sources/{source_id}/highlights")


def _wait_highlights(client, project_id, source_id, timeout=120):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = client.get(f"/api/projects/{project_id}/sources/{source_id}/highlights").json()
        if last["status"] in ("COMPLETED", "FAILED", "CANCELLED"):
            return last
        time.sleep(0.3)
    raise AssertionError(f"Highlights did not finish: {last}")


# --- pure generation / scoring -------------------------------------------


def test_generate_candidates_finds_hook_window():
    segments = highlight_service.sanitize_segments(SEGMENTS, DURATION)
    candidates = highlight_service.generate_candidates(segments, SCENES, DURATION)
    assert candidates, "expected at least one candidate"
    top = candidates[0]
    assert top["start_seconds"] <= 9.0, top
    assert top["end_seconds"] >= 16.0, top
    assert MIN_OK(top["duration_seconds"])
    assert 0.0 <= top["score"] <= 1.0
    assert set(top["components"]) == {
        "hook", "information", "completeness", "narrative",
        "standalone", "engagement", "duration_fit",
    }
    assert all(0.0 <= v <= 1.0 for v in top["components"].values())
    # Evidence is traceable to actual transcript text.
    texts = {s["text"] for s in SEGMENTS}
    assert top["evidence"], "evidence quotes required"
    for quote in top["evidence"]:
        assert any(quote["text"].startswith(t[:20]) or t.startswith(quote["text"][:20]) for t in texts)
    # Scores are ranked descending.
    scores = [c["score"] for c in candidates]
    assert scores == sorted(scores, reverse=True)


def MIN_OK(duration):  # readability helper for assertions above
    return 12.0 <= duration <= 90.0


def test_generate_candidates_deterministic():
    segments = highlight_service.sanitize_segments(SEGMENTS, DURATION)
    first = highlight_service.generate_candidates(segments, SCENES, DURATION)
    second = highlight_service.generate_candidates(segments, SCENES, DURATION)
    strip = lambda cs: [{k: v for k, v in c.items() if not k.startswith("_")} for c in cs]
    assert strip(first) == strip(second)


def test_diversity_suppresses_repeated_statements():
    repeated = []
    t = 0.0
    sentence = "The quick brown fox jumps over the lazy dog near the river bank today."
    for _ in range(6):
        repeated.append({"start": t, "end": t + 8.0, "text": sentence})
        t += 8.0
    repeated.append({"start": t, "end": t + 10.0, "text": "A completely different story about mountain climbing in winter."})
    segments = highlight_service.sanitize_segments(repeated, t + 10.0)
    candidates = highlight_service.generate_candidates(segments, [], t + 10.0)
    titles = [c["title"] for c in candidates]
    # The repeated sentence may appear in at most a couple of windows: any two
    # selected candidates must not be near-identical in time or text.
    for a in range(len(candidates)):
        for b in range(a + 1, len(candidates)):
            ca, cb = candidates[a], candidates[b]
            overlap = max(0.0, min(ca["end_seconds"], cb["end_seconds"]) - max(ca["start_seconds"], cb["start_seconds"]))
            shortest = min(ca["duration_seconds"], cb["duration_seconds"])
            assert overlap / shortest <= 0.30 + 1e-9


def test_sanitize_segments_drops_invalid():
    raw = [
        {"start": 0.0, "end": 2.0, "text": "fine"},
        {"start": float("nan"), "end": 3.0, "text": "nan start"},
        {"start": 5.0, "end": 4.0, "text": "inverted"},
        {"start": 90.0, "end": 120.0, "text": "beyond duration"},
        {"start": 3.0, "end": 4.0, "text": "   "},
        {"start": "x", "end": 5.0, "text": "bad types"},
        {"start": 60.0, "end": 70.0, "text": "clamped end"},
    ]
    cleaned = highlight_service.sanitize_segments(raw, 64.0)
    texts = [s["text"] for s in cleaned]
    assert texts == ["fine", "clamped end"]
    assert cleaned[-1]["end"] == 64.0


# --- API lifecycle ---------------------------------------------------------


def test_trigger_and_complete(client, project, long_video):
    client.app.state.highlight_worker.provider = None
    source = _setup_source(client, project["id"], long_video)
    resp = _trigger(client, project["id"], source["id"])
    assert resp.status_code == 201, resp.text
    done = _wait_highlights(client, project["id"], source["id"])
    assert done["status"] == "COMPLETED"
    assert done["method"] == "deterministic"
    assert done["detector_version"] == highlight_service.DETECTOR_VERSION
    assert done["candidate_count"] >= 1
    top = done["candidates"][0]
    assert top["rank"] == 1
    assert top["end_seconds"] <= DURATION + 0.001
    assert top["title"] and top["rationale"]
    assert isinstance(top["scenes"], list)


def test_trigger_idempotent_when_completed(client, project, long_video):
    client.app.state.highlight_worker.provider = None
    source = _setup_source(client, project["id"], long_video)
    _trigger(client, project["id"], source["id"])
    done = _wait_highlights(client, project["id"], source["id"])
    again = _trigger(client, project["id"], source["id"])
    assert again.status_code == 200
    assert again.json()["candidate_count"] == done["candidate_count"]


def test_trigger_requires_completed_source(client, project, tmp_path):
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video" * 20)
    client.app.state.source_worker.transcriber = FakeTranscriber()
    resp = client.post(
        f"/api/projects/{project['id']}/sources",
        files={"file": ("junk.mp4", junk.read_bytes(), "video/mp4")},
    )
    sid = resp.json()["id"]
    # Wait until the junk source fails probing (never COMPLETED).
    deadline = time.time() + 60
    while time.time() < deadline:
        st = client.get(f"/api/projects/{project['id']}/sources/{sid}").json()["status"]
        if st in ("FAILED", "COMPLETED"):
            break
        time.sleep(0.3)
    assert _trigger(client, project["id"], sid).status_code == 409


def test_ownership_and_not_found(client, project, long_video):
    source = _setup_source(client, project["id"], long_video)
    assert client.get(f"/api/projects/nope/sources/{source['id']}/highlights").status_code == 404
    assert client.get(f"/api/projects/{project['id']}/sources/nope/highlights").status_code == 404
    assert _trigger(client, "nope", source["id"]).status_code == 404
    # NOT_STARTED is an honest empty state, not an error.
    detail = client.get(f"/api/projects/{project['id']}/sources/{source['id']}/highlights").json()
    assert detail["status"] == "NOT_STARTED"
    assert detail["candidates"] == []


def test_missing_transcript_completes_empty(client, project, long_video):
    source = _setup_source(client, project["id"], long_video, transcriber=None)
    _trigger(client, project["id"], source["id"])
    done = _wait_highlights(client, project["id"], source["id"])
    assert done["status"] == "COMPLETED"
    assert done["candidates"] == []
    assert "Transcript unavailable" in (done["note"] or "")


def test_empty_transcript_completes_empty(client, project, long_video):
    source = _setup_source(client, project["id"], long_video, segments=[])
    _trigger(client, project["id"], source["id"])
    done = _wait_highlights(client, project["id"], source["id"])
    assert done["status"] == "COMPLETED"
    assert done["candidates"] == []
    assert "empty" in (done["note"] or "").lower()


def test_retry_semantics(client, project, long_video):
    client.app.state.highlight_worker.provider = None
    source = _setup_source(client, project["id"], long_video)
    _trigger(client, project["id"], source["id"])
    done = _wait_highlights(client, project["id"], source["id"])
    assert done["status"] == "COMPLETED"
    # Retry on COMPLETED conflicts.
    assert client.post(f"/api/projects/{project['id']}/sources/{source['id']}/highlights/retry").status_code == 409
    # Cancel on COMPLETED conflicts.
    assert client.post(f"/api/projects/{project['id']}/sources/{source['id']}/highlights/cancel").status_code == 409


def test_cancel_queued_then_retry(client, project, long_video, settings):
    from api.app.models import HighlightAnalysis, SourceAnalysis

    source = _setup_source(client, project["id"], long_video)
    sf = client.app.state.session_factory
    hid = "ab" * 16
    with sf() as sen:
        sen.add(HighlightAnalysis(id=hid, source_analysis_id=source["id"]))
        sen.commit()
    resp = client.post(f"/api/projects/{project['id']}/sources/{source['id']}/highlights/cancel")
    assert resp.status_code == 200
    assert resp.json()["status"] == "CANCELLED"
    retry = client.post(f"/api/projects/{project['id']}/sources/{source['id']}/highlights/retry")
    assert retry.status_code == 200
    done = _wait_highlights(client, project["id"], source["id"])
    assert done["status"] == "COMPLETED"


def test_concurrent_trigger_single_row(client, project, long_video, settings):
    from api.app.models import HighlightAnalysis
    from fastapi.testclient import TestClient

    source = _setup_source(client, project["id"], long_video)
    app = client.app
    codes = []
    barrier = threading.Barrier(4)

    def trigger():
        barrier.wait()
        with TestClient(app) as c:
            codes.append(c.post(f"/api/projects/{project['id']}/sources/{source['id']}/highlights").status_code)

    threads = [threading.Thread(target=trigger) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert codes.count(201) == 1, codes
    assert all(code in (200, 201) for code in codes)
    with settings_session(settings) as sen:
        count = sen.query(HighlightAnalysis).filter(
            HighlightAnalysis.source_analysis_id == source["id"]
        ).count()
    assert count == 1
    done = _wait_highlights(client, project["id"], source["id"])
    assert done["status"] == "COMPLETED"


def settings_session(settings):
    from api.app.db import build_engine, build_session_factory

    return build_session_factory(build_engine(settings))()


def test_failed_then_retry_recovers(client, project, long_video, monkeypatch):
    source = _setup_source(client, project["id"], long_video)
    sf = client.app.state.session_factory

    def boom(*args, **kwargs):
        raise RuntimeError("generation exploded at /secret/path")

    monkeypatch.setattr(highlight_service, "generate_candidates", boom)
    _trigger(client, project["id"], source["id"])
    failed = _wait_highlights(client, project["id"], source["id"])
    assert failed["status"] == "FAILED"
    assert failed["phase"] == "generating"
    assert "/secret/path" not in (failed["error"] or "")
    assert "RuntimeError" not in (failed["error"] or "")

    monkeypatch.undo()
    retry = client.post(f"/api/projects/{project['id']}/sources/{source['id']}/highlights/retry")
    assert retry.status_code == 200
    done = _wait_highlights(client, project["id"], source["id"])
    assert done["status"] == "COMPLETED"
    assert done["candidates"]


def test_candidates_survive_restart(client, project, long_video, settings):
    from api.app.main import create_app
    from fastapi.testclient import TestClient

    source = _setup_source(client, project["id"], long_video)
    _trigger(client, project["id"], source["id"])
    done = _wait_highlights(client, project["id"], source["id"])
    assert done["candidates"]

    app2 = create_app(settings)
    with TestClient(app2) as c2:
        again = c2.get(f"/api/projects/{project['id']}/sources/{source['id']}/highlights").json()
    assert again["status"] == "COMPLETED"
    assert again["candidate_count"] == done["candidate_count"]
    assert again["candidates"][0]["title"] == done["candidates"][0]["title"]


# --- AI refinement ---------------------------------------------------------


def _ai_payload(candidates_hint=1):
    items = []
    for idx in range(candidates_hint):
        items.append(
            {
                "index": idx,
                "title": "Retention kills growth",
                "why": "Opens with the exact retention problem and explains the fix.",
                "standalone": True,
                "start": 999.0,  # invented — must be ignored
                "end": 1001.0,
            }
        )
    return json.dumps({"candidates": items})


def test_ai_refinement_applied_safely(client, project, long_video):
    source = _setup_source(client, project["id"], long_video)
    # First run deterministically to learn the candidate count.
    client.app.state.highlight_worker.provider = None
    _trigger(client, project["id"], source["id"])
    baseline = _wait_highlights(client, project["id"], source["id"])
    assert baseline["candidates"]
    base_start = baseline["candidates"][0]["start_seconds"]

    provider = FakeProvider(response=_ai_payload(len(baseline["candidates"])))
    client.app.state.highlight_worker.provider = provider
    # Force a fresh run: fail the row, then retry under the AI provider.
    sf = client.app.state.session_factory
    from api.app.models import HighlightAnalysis

    with sf() as sen:
        row = sen.query(HighlightAnalysis).first()
        row.status = "FAILED"
        sen.commit()
    assert client.post(f"/api/projects/{project['id']}/sources/{source['id']}/highlights/retry").status_code == 200
    done = _wait_highlights(client, project["id"], source["id"])
    assert done["status"] == "COMPLETED"
    assert done["method"] == "ai-assisted"
    assert provider.calls >= 1
    top = done["candidates"][0]
    assert top["title"] == "Retention kills growth"
    assert top["start_seconds"] == base_start, "AI must not move timestamps"
    assert top["end_seconds"] <= DURATION


def test_ai_malformed_falls_back_to_deterministic(client, project, long_video):
    source = _setup_source(client, project["id"], long_video)
    client.app.state.highlight_worker.provider = FakeProvider(response="not json at all")
    _trigger(client, project["id"], source["id"])
    done = _wait_highlights(client, project["id"], source["id"])
    assert done["status"] == "COMPLETED"
    assert done["method"] == "deterministic"
    assert done["candidates"]


def test_ai_provider_error_falls_back(client, project, long_video):
    source = _setup_source(client, project["id"], long_video)
    client.app.state.highlight_worker.provider = FakeProvider(
        error=AiProviderError("provider down")
    )
    _trigger(client, project["id"], source["id"])
    done = _wait_highlights(client, project["id"], source["id"])
    assert done["status"] == "COMPLETED"
    assert done["method"] == "deterministic"
    assert done["candidates"]


# --- Stage 6.2B remediation tests ------------------------------------------


def _gen(raw_segments, duration, scenes=None):
    segments = highlight_service.sanitize_segments(raw_segments, duration)
    return highlight_service.generate_candidates(segments, scenes or [], duration)


def test_diversity_contained_distinct_moments_survive():
    """P2-1 (audit fixture): long top window must not erase contained
    distinct moments; committee repeats still dedupe to at most two."""
    block = "The committee approved the new budget after a long debate about roads."
    rep = [{"start": i * 10.0, "end": i * 10.0 + 10, "text": block} for i in range(3)]
    rep += [
        {"start": 30, "end": 42, "text": "Gardeners prune tomato vines in early spring to improve airflow and fruit size."},
        {"start": 42, "end": 54, "text": "Mountain climbers check weather windows carefully before attempting any summit push."},
    ]
    candidates = _gen(rep, 54.0)
    titles = [c["title"] for c in candidates]
    assert any("Gardeners" in t for t in titles), titles
    assert any("Mountain climbers" in t for t in titles), titles
    committee = [t for t in titles if "committee" in t.lower()]
    assert 1 <= len(committee) <= 2, titles


def test_diversity_repeated_statement_far_apart_suppressed():
    text = "The exact same sentence about engines and pistons appears here today."
    segs = [
        {"start": 0, "end": 20, "text": text},
        {"start": 20, "end": 40, "text": "A different speaker discusses ocean currents and tidal patterns near the coast."},
        {"start": 40, "end": 60, "text": text},
    ]
    candidates = _gen(segs, 60.0)
    pure = [
        c for c in candidates
        if (c["start_seconds"], c["end_seconds"]) in ((0.0, 20.0), (40.0, 60.0))
    ]
    assert len(pure) == 1, [(c["start_seconds"], c["end_seconds"]) for c in candidates]


def test_standalone_filler_not_positive():
    """P3-1: filler-only windows must not score standalone=True."""
    filler = [
        {"start": i * 8.0, "end": i * 8.0 + 8, "text": "This is a plain statement about the topic at hand today."}
        for i in range(6)
    ]
    candidates = _gen(filler, 48.0)
    assert candidates
    top = candidates[0]
    assert top["components"]["standalone"] < 0.5
    assert top["standalone"] is False


def test_standalone_sentence_initial_capitals_not_proper():
    """P3-1: sentence-initial capitalization is not proper-noun evidence."""
    capped = [
        {"start": 0, "end": 8, "text": "This topic is discussed in a plain way today."},
        {"start": 8, "end": 16, "text": "Another plain sentence follows right after this one."},
        {"start": 16, "end": 24, "text": "And a third plain sentence completes the passage."},
    ]
    lower = [
        {"start": s["start"], "end": s["end"], "text": s["text"].lower()} for s in capped
    ]
    # Only sentence-initial capitals differ between the variants; they must
    # contribute nothing to proper-noun evidence.
    a = _gen(capped, 24.0)
    b = _gen(lower, 24.0)
    assert a and b
    assert a[0]["components"]["standalone"] == b[0]["components"]["standalone"]


def test_standalone_genuine_proper_nouns_boost():
    """P3-1: mid-sentence proper nouns are real standalone evidence."""
    proper = [
        {"start": 0, "end": 8, "text": "Maria Silva from Lisbon explained the ferry timetable clearly today."},
        {"start": 8, "end": 20, "text": "She said the morning boats leave the harbor before sunrise every day."},
    ]
    filler = [
        {"start": 0, "end": 8, "text": "This is a plain statement about the topic at hand today."},
        {"start": 8, "end": 20, "text": "Another plain statement follows about the same general topic area."},
    ]
    a = _gen(proper, 20.0)
    b = _gen(filler, 20.0)
    assert a and b
    assert a[0]["components"]["standalone"] > b[0]["components"]["standalone"]
    assert a[0]["components"]["standalone"] >= 0.55


def test_standalone_context_dependent_fragment_penalized():
    """P3-1: mid-sentence fragments opening with context-dependent words
    score lower than the same content at a clean boundary."""
    fresh = [
        {"start": 0, "end": 30, "text": "The council voted on Tuesday night after a long debate about the budget and the roads."},
        {"start": 30, "end": 50, "text": "And then this happened because the bridge inspection failed again yesterday."},
    ]
    fragmented = [
        {"start": 0, "end": 30, "text": "The council voted on Tuesday night after a long debate about the budget and the roads and"},
        {"start": 30, "end": 50, "text": "And then this happened because the bridge inspection failed again yesterday."},
    ]
    a = _gen(fresh, 50.0)
    b = _gen(fragmented, 50.0)
    assert a and b
    # Compare the window starting at the second segment in each variant.
    top_a = next(c for c in a if c["start_seconds"] == 30.0)
    top_b = next(c for c in b if c["start_seconds"] == 30.0)
    assert top_b["components"]["standalone"] < top_a["components"]["standalone"]


def test_provenance_partial_ai_counts(client, project, long_video):
    """P3-2: partial refinement records refined/total counts accurately."""
    source = _setup_source(client, project["id"], long_video)
    client.app.state.highlight_worker.provider = None
    _trigger(client, project["id"], source["id"])
    baseline = _wait_highlights(client, project["id"], source["id"])
    total = len(baseline["candidates"])
    assert total >= 2

    payload = json.dumps(
        {
            "candidates": [
                {"index": 0, "title": "Refined Title", "why": "Only this one refined.", "standalone": True},
                {"index": 1, "title": "x" * 121, "why": "Too long title must drop.", "standalone": True},
            ]
        }
    )
    client.app.state.highlight_worker.provider = FakeProvider(response=payload)
    sf = client.app.state.session_factory
    from api.app.models import HighlightAnalysis

    with sf() as sen:
        row = sen.query(HighlightAnalysis).first()
        row.status = "FAILED"
        sen.commit()
    assert client.post(f"/api/projects/{project['id']}/sources/{source['id']}/highlights/retry").status_code == 200
    done = _wait_highlights(client, project["id"], source["id"])
    assert done["status"] == "COMPLETED"
    assert done["method"] == "ai-assisted"
    assert done["ai_refined_count"] == 1
    assert done["ai_candidate_count"] == total
    assert done["candidates"][0]["title"] == "Refined Title"


def test_provenance_deterministic_counts(client, project, long_video):
    """P3-2 control: deterministic runs record zero refined of N."""
    source = _setup_source(client, project["id"], long_video)
    client.app.state.highlight_worker.provider = None
    _trigger(client, project["id"], source["id"])
    done = _wait_highlights(client, project["id"], source["id"])
    assert done["method"] == "deterministic"
    assert done["ai_refined_count"] == 0
    assert done["ai_candidate_count"] == done["candidate_count"]


def test_nonfinite_duration_rejected(client, project, long_video):
    """P3-3: NaN/Inf/zero/negative durations must FAIL, never COMPLETE."""
    from api.app.models import SourceAnalysis

    source = _setup_source(client, project["id"], long_video)
    sf = client.app.state.session_factory
    for bad in (float("nan"), float("inf"), float("-inf"), 0.0, -3.0):
        with sf() as sen:
            row = sen.get(SourceAnalysis, source["id"])
            doc = json.loads(row.analysis_json)
            doc["media"]["duration_seconds"] = bad
            row.analysis_json = json.dumps(doc)
            sen.commit()
        resp = _trigger(client, project["id"], source["id"])
        assert resp.status_code in (200, 201), resp.text
        done = _wait_highlights(client, project["id"], source["id"])
        assert done["status"] == "FAILED", (bad, done)
        assert "invalid" in (done["error"] or "").lower()
        assert done["candidates"] == []


def test_cancel_during_finalizing_honors_cancel(client, project, long_video, monkeypatch):
    """P3-4: a cancel landing after the final phase check must win via the
    CAS-guarded completion (never silently overwritten by COMPLETED)."""
    from api.app.services.highlight_worker import HighlightWorker

    source = _setup_source(client, project["id"], long_video)
    original = HighlightWorker._validate_candidates

    def slow_validate(candidates, duration):
        time.sleep(1.0)
        return original(candidates, duration)

    monkeypatch.setattr(HighlightWorker, "_validate_candidates", staticmethod(slow_validate))
    _trigger(client, project["id"], source["id"])
    # Wait until the worker is in finalizing (inside slow validation).
    deadline = time.time() + 60
    phase = None
    while time.time() < deadline:
        detail = client.get(f"/api/projects/{project['id']}/sources/{source['id']}/highlights").json()
        phase = detail["phase"]
        if phase == "finalizing" and detail["status"] == "RUNNING":
            break
        time.sleep(0.1)
    assert phase == "finalizing"
    resp = client.post(f"/api/projects/{project['id']}/sources/{source['id']}/highlights/cancel")
    assert resp.status_code == 200
    done = _wait_highlights(client, project["id"], source["id"])
    assert done["status"] == "CANCELLED", done
    assert done["candidates"] == []


def test_concurrent_cancel_vs_claim_consistent(client, project, long_video):
    """P3-4: cancel racing worker claim always ends in a consistent state:
    COMPLETED only with candidates, CANCELLED only without, never FAILED."""
    from api.app.models import HighlightAnalysis, HighlightCandidate

    source = _setup_source(client, project["id"], long_video)
    sf = client.app.state.session_factory
    worker = client.app.state.highlight_worker
    app = client.app
    for trial in range(3):
        hid = f"race{trial}" + "0" * 24
        with sf() as sen:
            sen.query(HighlightCandidate).delete()
            sen.query(HighlightAnalysis).delete()
            sen.commit()
            sen.add(HighlightAnalysis(id=hid, source_analysis_id=source["id"], status="QUEUED", phase="queued"))
            sen.commit()
        barrier = threading.Barrier(2)
        outcomes = {}

        def run_worker():
            barrier.wait()
            worker._process(hid)
            outcomes["worker_done"] = True

        def run_cancel():
            barrier.wait()
            from fastapi.testclient import TestClient

            tc = TestClient(app, raise_server_exceptions=False)
            outcomes["cancel_code"] = tc.post(
                f"/api/projects/{project['id']}/sources/{source['id']}/highlights/cancel"
            ).status_code

        t1 = threading.Thread(target=run_worker)
        t2 = threading.Thread(target=run_cancel)
        t1.start()
        t2.start()
        t1.join(60)
        t2.join(60)
        final = client.get(f"/api/projects/{project['id']}/sources/{source['id']}/highlights").json()
        assert final["status"] in ("COMPLETED", "CANCELLED"), (trial, final)
        if final["status"] == "COMPLETED":
            assert final["candidate_count"] > 0
        else:
            assert final["candidate_count"] == 0
