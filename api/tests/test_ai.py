"""Stage 5.1: AI script assistance — config, service parsing, endpoints."""

import json

import httpx
import pytest

from api.app.config import Settings
from api.app.services import ai_service


class FakeProvider:
    model = "fake-1"

    def __init__(self, text=None, error=None):
        self.text = (
            text
            if text is not None
            else json.dumps({"title": "Draft Title", "content": "# Opening\nThe moon rises."})
        )
        self.error = error
        self.calls = []

    def complete(self, *, system, user):
        self.calls.append((system, user))
        if self.error is not None:
            raise self.error
        return self.text, 42


def _settings(**overrides) -> Settings:
    s = Settings()
    s.ai_enabled = True
    s.ai_base_url = "https://api.example.test/v1"
    s.ai_api_key = "test-key"
    s.ai_model = "test-model"
    s.ai_timeout_seconds = 30
    for key, value in overrides.items():
        setattr(s, key, value)
    return s


# ---------------- configuration ----------------


def test_ai_disabled_by_default(settings, monkeypatch):
    monkeypatch.delenv("E2MC_AI_ENABLED", raising=False)
    fresh = Settings()
    assert fresh.ai_enabled is False
    assert ai_service.build_provider(fresh) is None


def test_ai_timeout_env_clamped(monkeypatch):
    monkeypatch.setenv("E2MC_AI_TIMEOUT_SECONDS", "999")
    assert Settings().ai_timeout_seconds == 30
    monkeypatch.setenv("E2MC_AI_TIMEOUT_SECONDS", "10")
    assert Settings().ai_timeout_seconds == 10
    monkeypatch.setenv("E2MC_AI_TIMEOUT_SECONDS", "not-a-number")
    assert Settings().ai_timeout_seconds == 30


def test_build_provider_matrix():
    assert ai_service.build_provider(_settings(ai_enabled=False)) is None
    assert ai_service.build_provider(_settings(ai_model="")) is None
    # Remote HTTPS with key: accepted.
    assert ai_service.build_provider(_settings()) is not None
    # Remote HTTPS without a key: not configured.
    assert ai_service.build_provider(_settings(ai_api_key="")) is None
    # Remote plain HTTP: rejected even with a key.
    assert ai_service.build_provider(
        _settings(ai_base_url="http://api.example.test/v1")
    ) is None
    # Loopback HTTP without a key: accepted (local compatible server).
    assert ai_service.build_provider(
        _settings(ai_base_url="http://localhost:11434/v1", ai_api_key="")
    ) is not None
    assert ai_service.build_provider(
        _settings(ai_base_url="http://127.0.0.1:8080/v1", ai_api_key="")
    ) is not None
    # Unknown scheme / malformed URL: rejected.
    assert ai_service.build_provider(_settings(ai_base_url="ftp://example.test/v1")) is None
    assert ai_service.build_provider(_settings(ai_base_url="not a url")) is None


# ---------------- provider transport ----------------


def _transport_provider(handler):
    return ai_service.OpenAICompatibleProvider(
        base_url="https://api.example.test/v1",
        api_key="secret-key",
        model="test-model",
        timeout_seconds=5,
        transport=httpx.MockTransport(handler),
    )


def test_provider_posts_chat_completion_with_auth():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        body = json.loads(request.content)
        seen["model"] = body["model"]
        seen["roles"] = [m["role"] for m in body["messages"]]
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"title": "T", "content": "Body"}'}}],
                "usage": {"total_tokens": 17},
            },
        )

    text, tokens = _transport_provider(handler).complete(system="s", user="u")
    assert text == '{"title": "T", "content": "Body"}'
    assert tokens == 17
    assert seen["url"] == "https://api.example.test/v1/chat/completions"
    assert seen["auth"] == "Bearer secret-key"
    assert seen["model"] == "test-model"
    assert seen["roles"] == ["system", "user"]


def test_provider_timeout_maps_to_ai_timeout():
    def handler(request):
        raise httpx.TimeoutException("slow", request=request)

    with pytest.raises(ai_service.AiTimeout):
        _transport_provider(handler).complete(system="s", user="u")


def test_provider_http_error_maps_to_provider_error():
    def handler(request):
        return httpx.Response(500, json={"error": "boom secret-key"})

    with pytest.raises(ai_service.AiProviderError):
        _transport_provider(handler).complete(system="s", user="u")


def test_provider_malformed_body_maps_to_bad_response():
    def handler(request):
        return httpx.Response(200, text="not json")

    with pytest.raises(ai_service.AiBadResponse):
        _transport_provider(handler).complete(system="s", user="u")


# ---------------- response parsing ----------------


def test_parse_structured_json():
    proposal = ai_service.parse_proposal('{"title": "T", "content": "# A\\nBody"}', "Fallback")
    assert proposal.title == "T"
    assert proposal.content == "# A\nBody"


def test_parse_fenced_json():
    text = '```json\n{"title": "Fenced", "content": "Body text"}\n```'
    proposal = ai_service.parse_proposal(text, "Fallback")
    assert proposal.title == "Fenced"
    assert proposal.content == "Body text"


def test_parse_plain_text_fallback():
    proposal = ai_service.parse_proposal("Just narration text.", "My Project")
    assert proposal.title == "My Project"
    assert proposal.content == "Just narration text."


def test_parse_rejects_empty_and_oversized():
    with pytest.raises(ai_service.AiBadResponse):
        ai_service.parse_proposal("   ", "Fallback")
    with pytest.raises(ai_service.AiBadResponse):
        ai_service.parse_proposal(
            json.dumps({"title": "x" * 201, "content": "Body"}), "Fallback"
        )
    with pytest.raises(ai_service.AiBadResponse):
        ai_service.parse_proposal(
            json.dumps({"title": "T", "content": "y" * 20_001}), "Fallback"
        )


# ---------------- API endpoints ----------------


def _enable(client, provider):
    client.app.state.ai_provider = provider
    return provider


def test_status_disabled_by_default(client):
    resp = client.get("/api/ai/status")
    assert resp.status_code == 200
    assert resp.json() == {"enabled": False}


def test_status_enabled_leaks_nothing(client):
    _enable(client, FakeProvider())
    resp = client.get("/api/ai/status")
    assert resp.status_code == 200
    assert resp.json() == {"enabled": True}


def test_assist_disabled_returns_503(client, project):
    resp = client.post(
        f"/api/projects/{project['id']}/script/assist",
        json={"mode": "generate", "brief": "A moon doc"},
    )
    assert resp.status_code == 503


def test_assist_generate_proposal_is_stateless(client, project):
    fake = _enable(client, FakeProvider())
    before = client.get(f"/api/projects/{project['id']}").json()
    assert client.get(f"/api/projects/{project['id']}/script").status_code == 404

    resp = client.post(
        f"/api/projects/{project['id']}/script/assist",
        json={"mode": "generate", "brief": "A moon doc in two scenes"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data == {"title": "Draft Title", "content": "# Opening\nThe moon rises.", "model": "fake-1"}
    assert "A moon doc" in fake.calls[0][1]

    # No persistence: still no script, project unchanged, no jobs.
    assert client.get(f"/api/projects/{project['id']}/script").status_code == 404
    after = client.get(f"/api/projects/{project['id']}").json()
    assert after["updated_at"] == before["updated_at"]
    assert after["document"] == before["document"]
    assert client.get(f"/api/projects/{project['id']}/jobs").json() == []


def test_assist_rewrite_proposal(client, project):
    fake = _enable(client, FakeProvider())
    client.put(
        f"/api/projects/{project['id']}/script",
        json={"title": "Old", "content": "Old narration.", "status": "DRAFT"},
    )
    resp = client.post(
        f"/api/projects/{project['id']}/script/assist",
        json={"mode": "rewrite", "brief": "Make it punchier", "content": "Old narration."},
    )
    assert resp.status_code == 200
    assert "Old narration." in fake.calls[0][1]
    assert "Make it punchier" in fake.calls[0][1]
    saved = client.get(f"/api/projects/{project['id']}/script").json()
    assert saved["content"] == "Old narration."
    assert saved["status"] == "DRAFT"


def test_assist_missing_project_404(client):
    _enable(client, FakeProvider())
    resp = client.post(
        "/api/projects/nope/script/assist", json={"mode": "generate", "brief": "x"}
    )
    assert resp.status_code == 404


def test_assist_validation_errors(client, project):
    _enable(client, FakeProvider())
    pid = project["id"]
    assert client.post(
        f"/api/projects/{pid}/script/assist", json={"mode": "bogus", "brief": "x"}
    ).status_code == 422
    assert client.post(
        f"/api/projects/{pid}/script/assist", json={"mode": "generate"}
    ).status_code == 422
    assert client.post(
        f"/api/projects/{pid}/script/assist",
        json={"mode": "rewrite", "brief": "x"},
    ).status_code == 422
    assert client.post(
        f"/api/projects/{pid}/script/assist",
        json={"mode": "generate", "brief": "x" * 2001},
    ).status_code == 422
    assert client.post(
        f"/api/projects/{pid}/script/assist",
        json={"mode": "rewrite", "brief": "x", "content": "y" * 20_001},
    ).status_code == 422


@pytest.mark.parametrize(
    ("error", "expected_status"),
    [
        (ai_service.AiTimeout("t"), 504),
        (ai_service.AiProviderError("p"), 502),
        (ai_service.AiBadResponse("b"), 502),
    ],
)
def test_assist_failure_mapping(client, project, error, expected_status):
    _enable(client, FakeProvider(error=error))
    resp = client.post(
        f"/api/projects/{project['id']}/script/assist",
        json={"mode": "generate", "brief": "x"},
    )
    assert resp.status_code == expected_status
    assert "test-key" not in resp.text
    assert "secret" not in resp.text


def test_assist_malformed_provider_output_502(client, project):
    _enable(client, FakeProvider(text="   "))
    resp = client.post(
        f"/api/projects/{project['id']}/script/assist",
        json={"mode": "generate", "brief": "x"},
    )
    assert resp.status_code == 502


# ---------------- Stage 5.3: streaming cap + P3 fixes ----------------


class _TrackingStream(httpx.SyncByteStream):
    def __init__(self, chunks):
        self._chunks = chunks
        self.closed = False

    def __iter__(self):
        yield from self._chunks

    def close(self):
        self.closed = True


def test_provider_streaming_byte_cap_rejects_oversized():
    stream = _TrackingStream([b"x" * 65536] * 20)  # ~1.25 MiB of chunks

    def handler(request):
        return httpx.Response(200, stream=stream)

    provider = ai_service.OpenAICompatibleProvider(
        base_url="https://api.example.test/v1",
        api_key="k",
        model="m",
        timeout_seconds=5,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(ai_service.AiBadResponse):
        provider.complete(system="s", user="u")
    assert stream.closed is True


def test_provider_stream_closed_on_success():
    payload = json.dumps(
        {"choices": [{"message": {"content": "hello"}}], "usage": {"total_tokens": 3}}
    ).encode()
    stream = _TrackingStream([payload])

    def handler(request):
        return httpx.Response(200, stream=stream)

    provider = ai_service.OpenAICompatibleProvider(
        base_url="https://api.example.test/v1",
        api_key="k",
        model="m",
        timeout_seconds=5,
        transport=httpx.MockTransport(handler),
    )
    text, tokens = provider.complete(system="s", user="u")
    assert text == "hello"
    assert tokens == 3
    assert stream.closed is True


def test_provider_bool_token_usage_ignored():
    def handler(request):
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "hi"}}],
                "usage": {"total_tokens": True},
            },
        )

    provider = ai_service.OpenAICompatibleProvider(
        base_url="https://api.example.test/v1",
        api_key="k",
        model="m",
        timeout_seconds=5,
        transport=httpx.MockTransport(handler),
    )
    _text, tokens = provider.complete(system="s", user="u")
    assert tokens is None


def test_plain_text_fallback_uses_script_title(client, project):
    _enable(client, FakeProvider(text="Plain narration only."))
    client.put(
        f"/api/projects/{project['id']}/script",
        json={"title": "My Script Title", "content": "Old.", "status": "DRAFT"},
    )
    resp = client.post(
        f"/api/projects/{project['id']}/script/assist",
        json={"mode": "rewrite", "brief": "shorter", "content": "Old."},
    )
    assert resp.status_code == 200
    assert resp.json()["title"] == "My Script Title"


# ---------------- Stage 5.3: storyboard drafting ----------------


def _storyboard_json(scenes):
    return json.dumps({"scenes": scenes})


def _valid_scene(**overrides):
    scene = {"title": "Opening", "subtitle": "The moon rises.", "duration_seconds": 6, "seed": 42}
    scene.update(overrides)
    return scene


def test_parse_storyboard_proposal_valid_and_fallbacks():
    text = _storyboard_json(
        [
            _valid_scene(),
            {"subtitle": "Second scene.", "duration_seconds": 3.5},
        ]
    )
    scenes = ai_service.parse_storyboard_proposal(text)
    assert scenes[0] == {
        "title": "Opening",
        "subtitle": "The moon rises.",
        "duration_seconds": 6.0,
        "seed": 42,
    }
    assert scenes[1]["title"] == "Scene 2"
    assert scenes[1]["seed"] == 202


@pytest.mark.parametrize(
    "scenes",
    [
        [],
        [_valid_scene(subtitle="")],
        [_valid_scene(subtitle="x" * 5001)],
        [_valid_scene(title="x" * 201)],
        [_valid_scene(duration_seconds=0)],
        [_valid_scene(duration_seconds=-1)],
        [_valid_scene(duration_seconds=3601)],
        [_valid_scene(duration_seconds=True)],
        [_valid_scene(seed=True)],
        [_valid_scene(seed="42")],
        [{"title": "No subtitle", "duration_seconds": 5, "seed": 1}],
        ["not-a-dict"],
    ],
)
def test_parse_storyboard_proposal_rejects_invalid(scenes):
    with pytest.raises(ai_service.AiBadResponse):
        ai_service.parse_storyboard_proposal(_storyboard_json(scenes))


def test_parse_storyboard_proposal_rejects_over_100_and_nan():
    many = [_valid_scene() for _ in range(101)]
    with pytest.raises(ai_service.AiBadResponse):
        ai_service.parse_storyboard_proposal(_storyboard_json(many))
    with pytest.raises(ai_service.AiBadResponse):
        ai_service.parse_storyboard_proposal(
            '{"scenes": [{"subtitle": "x", "duration_seconds": NaN}]}'
        )
    with pytest.raises(ai_service.AiBadResponse):
        ai_service.parse_storyboard_proposal("not json at all")


def _save_script(client, project_id, content="# Opening\nThe moon rises over the ridge."):
    resp = client.put(
        f"/api/projects/{project_id}/script",
        json={"title": "Doc", "content": content, "status": "DRAFT"},
    )
    assert resp.status_code == 200


def _scene_count(client, project_id):
    return len(client.get(f"/api/projects/{project_id}/scenes").json()["scenes"])


def test_storyboard_assist_success_no_writes(client, project):
    _save_script(client, project["id"])
    _enable(
        client,
        FakeProvider(text=_storyboard_json([_valid_scene(), _valid_scene(title="Second", seed=7)])),
    )
    before = _scene_count(client, project["id"])
    resp = client.post(f"/api/projects/{project['id']}/storyboard/assist")
    assert resp.status_code == 200
    data = resp.json()
    assert data["model"] == "fake-1"
    assert data["total_duration_seconds"] == 12.0
    assert [s["title"] for s in data["scenes"]] == ["Opening", "Second"]
    assert _scene_count(client, project["id"]) == before


def test_storyboard_assist_missing_script_409(client, project):
    _enable(client, FakeProvider())
    resp = client.post(f"/api/projects/{project['id']}/storyboard/assist")
    assert resp.status_code == 409


def test_storyboard_assist_disabled_503_and_oversize_script_422(client, project):
    resp = client.post(f"/api/projects/{project['id']}/storyboard/assist")
    assert resp.status_code == 503
    _save_script(client, project["id"], content="x" * 60_001)
    _enable(client, FakeProvider())
    resp = client.post(f"/api/projects/{project['id']}/storyboard/assist")
    assert resp.status_code == 422


def test_storyboard_apply_append_and_replace(client, project):
    pid = project["id"]
    scenes = [
        {"title": "New One", "subtitle": "First new.", "duration_seconds": 5, "seed": 11},
        {"title": "New Two", "subtitle": "Second new.", "duration_seconds": 7, "seed": 12},
    ]
    before = _scene_count(client, pid)
    resp = client.post(
        f"/api/projects/{pid}/scenes/import/ai/apply",
        json={"mode": "append", "scenes": scenes},
    )
    assert resp.status_code == 200
    assert _scene_count(client, pid) == before + 2
    added = resp.json()["scenes"][-2:]
    assert [s["title"] for s in added] == ["New One", "New Two"]
    assert all(s["image"]["type"] == "generated" for s in added)
    assert len({s["id"] for s in resp.json()["scenes"]}) == before + 2

    resp = client.post(
        f"/api/projects/{pid}/scenes/import/ai/apply",
        json={"mode": "replace", "scenes": scenes[:1]},
    )
    assert resp.status_code == 200
    assert _scene_count(client, pid) == 1
    only = resp.json()["scenes"][0]
    assert only["title"] == "New One"
    assert only["image"] == {"type": "generated", "width": 1920, "height": 1080, "seed": 11}


@pytest.mark.parametrize(
    "scenes",
    [
        [{"title": "T", "subtitle": "S.", "duration_seconds": 5, "seed": 1, "id": "pwned"}],
        [
            {
                "title": "T",
                "subtitle": "S.",
                "duration_seconds": 5,
                "seed": 1,
                "image": {"type": "local", "path": "C:/evil.png"},
            }
        ],
        [{"title": "T", "subtitle": "S.", "duration_seconds": True, "seed": 1}],
        [{"title": "T", "subtitle": "S.", "duration_seconds": 5, "seed": True}],
        [{"title": "T", "subtitle": "S.", "duration_seconds": 0, "seed": 1}],
        [{"title": "T", "subtitle": "S.", "duration_seconds": 3601, "seed": 1}],
        [{"title": "T", "subtitle": "", "duration_seconds": 5, "seed": 1}],
    ],
)
def test_storyboard_apply_rejects_untrusted_fields(client, project, scenes):
    pid = project["id"]
    before = client.get(f"/api/projects/{pid}").json()["document"]
    resp = client.post(
        f"/api/projects/{pid}/scenes/import/ai/apply",
        json={"mode": "append", "scenes": scenes},
    )
    assert resp.status_code == 422
    assert client.get(f"/api/projects/{pid}").json()["document"] == before


def test_storyboard_apply_atomic_on_invalid_late_scene(client, project):
    pid = project["id"]
    before = client.get(f"/api/projects/{pid}").json()["document"]
    scenes = [
        {"title": "Good", "subtitle": "Fine.", "duration_seconds": 5, "seed": 1},
        {"title": "Bad", "subtitle": "x" * 5001, "duration_seconds": 5, "seed": 2},
    ]
    resp = client.post(
        f"/api/projects/{pid}/scenes/import/ai/apply",
        json={"mode": "replace", "scenes": scenes},
    )
    assert resp.status_code == 422
    assert client.get(f"/api/projects/{pid}").json()["document"] == before


def test_storyboard_apply_unknown_project_404(client):
    resp = client.post(
        "/api/projects/nope/scenes/import/ai/apply",
        json={"mode": "append", "scenes": [{"subtitle": "S.", "duration_seconds": 5, "seed": 1}]},
    )
    assert resp.status_code == 404


# ---------------- Stage 5.4: per-scene refinement ----------------


def _refine_json(**overrides):
    data = {"title": "Refined", "subtitle": "Refined narration.", "duration_seconds": 8}
    data.update(overrides)
    return json.dumps(data)


def test_refine_success_context_and_no_writes(client, project):
    fake = _enable(client, FakeProvider(text=_refine_json()))
    pid = project["id"]
    # Default fixture document has 5 scenes; capture neighbour subtitles.
    doc = client.get(f"/api/projects/{pid}").json()["document"]
    subs = [s.get("subtitle") for s in doc["scenes"]]
    before = client.get(f"/api/projects/{pid}").json()

    resp = client.post(
        f"/api/projects/{pid}/scenes/scene_03/assist",
        json={"instruction": "Make it punchier"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data == {
        "title": "Refined",
        "subtitle": "Refined narration.",
        "duration_seconds": 8.0,
        "model": "fake-1",
    }
    _system, user = fake.calls[0]
    assert subs[1] in user and subs[3] in user  # neighbours scene_02/scene_04
    assert subs[0] not in user and subs[4] not in user  # not scene_01/scene_05
    assert "Make it punchier" in user
    after = client.get(f"/api/projects/{pid}").json()
    assert after["updated_at"] == before["updated_at"]
    assert after["document"] == before["document"]


def test_refine_first_and_last_scene_context(client, project):
    pid = project["id"]
    doc = client.get(f"/api/projects/{pid}").json()["document"]
    subs = [s.get("subtitle") for s in doc["scenes"]]

    fake = _enable(client, FakeProvider(text=_refine_json()))
    assert client.post(f"/api/projects/{pid}/scenes/scene_01/assist", json={}).status_code == 200
    _s, user_first = fake.calls[-1]
    assert "(none)" in user_first and subs[1] in user_first

    assert client.post(f"/api/projects/{pid}/scenes/scene_05/assist", json={}).status_code == 200
    _s, user_last = fake.calls[-1]
    assert subs[3] in user_last and user_last.count("(none)") == 1


def test_refine_context_truncation_bounded(client, project):
    pid = project["id"]
    document = client.get(f"/api/projects/{pid}").json()["document"]
    for scene in document["scenes"]:
        scene["subtitle"] = "word " * 900
    assert client.patch(f"/api/projects/{pid}", json={"document": document}).status_code == 200

    fake = _enable(client, FakeProvider(text=_refine_json()))
    resp = client.post(f"/api/projects/{pid}/scenes/scene_03/assist", json={})
    assert resp.status_code == 200
    _s, user = fake.calls[-1]
    assert len(user) <= 8500
    assert "…" in user  # truncation actually engaged


def test_refine_unknown_project_and_scene(client, project):
    _enable(client, FakeProvider())
    assert client.post("/api/projects/nope/scenes/scene_01/assist", json={}).status_code == 404
    assert (
        client.post(f"/api/projects/{project['id']}/scenes/nope/assist", json={}).status_code
        == 404
    )


def test_refine_disabled_and_instruction_limit(client, project):
    assert client.post(
        f"/api/projects/{project['id']}/scenes/scene_01/assist", json={}
    ).status_code == 503
    _enable(client, FakeProvider())
    assert client.post(
        f"/api/projects/{project['id']}/scenes/scene_01/assist",
        json={"instruction": "x" * 2001},
    ).status_code == 422


@pytest.mark.parametrize(
    "text",
    [
        '{"title": "T", "subtitle": "S.", "duration_seconds": true}',
        '{"title": "T", "subtitle": "S.", "duration_seconds": NaN}',
        '{"title": "T", "subtitle": "S.", "duration_seconds": Infinity}',
        '{"title": "T", "subtitle": "S.", "duration_seconds": 0}',
        '{"title": "T", "subtitle": "S.", "duration_seconds": 3601}',
        '{"title": "' + "x" * 201 + '", "subtitle": "S.", "duration_seconds": 5}',
        '{"title": "T", "subtitle": "' + "x" * 5001 + '", "duration_seconds": 5}',
        '{"title": "T", "duration_seconds": 5}',
        '{"subtitle": "", "duration_seconds": 5}',
        "   ",
    ],
)
def test_refine_invalid_proposals_rejected(client, project, text):
    if "NaN" in text or "Infinity" in text:
        payload_text = text
        fake = FakeProvider(text=payload_text)
    else:
        fake = FakeProvider(text=text)
    _enable(client, fake)
    resp = client.post(f"/api/projects/{project['id']}/scenes/scene_01/assist", json={})
    assert resp.status_code == 502


def test_refine_plain_text_fallback_retains_title_and_duration(client, project):
    _enable(client, FakeProvider(text="Just better narration."))
    doc = client.get(f"/api/projects/{project['id']}").json()["document"]
    current = doc["scenes"][0]
    resp = client.post(f"/api/projects/{project['id']}/scenes/scene_01/assist", json={})
    assert resp.status_code == 200
    data = resp.json()
    assert data["subtitle"] == "Just better narration."
    assert data["duration_seconds"] == float(current["duration_seconds"])
    assert data["title"] == (current.get("title") or "Untitled scene")


def test_refine_failure_mapping_and_no_writes(client, project, settings):
    pid = project["id"]
    before = client.get(f"/api/projects/{pid}").json()
    for error, expected in [
        (ai_service.AiTimeout("t"), 504),
        (ai_service.AiProviderError("p"), 502),
    ]:
        _enable(client, FakeProvider(error=error))
        resp = client.post(f"/api/projects/{pid}/scenes/scene_01/assist", json={})
        assert resp.status_code == expected
    after = client.get(f"/api/projects/{pid}").json()
    assert after["document"] == before["document"]
    assert after["updated_at"] == before["updated_at"]


# ---------------- Stage 5.4B: P3-2 JSON-shape rejection ----------------


@pytest.mark.parametrize(
    "text",
    [
        '[{"title": "T", "subtitle": "S.", "duration_seconds": 5}]',
        "[]",
        '{"title": "T", "duration_seconds": 5}',
        '{"duration_seconds": 5}',
    ],
)
def test_refine_rejects_structurally_invalid_json(text):
    with pytest.raises(ai_service.AiBadResponse):
        ai_service.parse_refine_proposal(
            text, current_title="Orig", current_duration=6
        )


def test_refine_list_shape_endpoint_502(client, project):
    _enable(client, FakeProvider(text='[{"title": "T", "subtitle": "S.", "duration_seconds": 5}]'))
    resp = client.post(f"/api/projects/{project['id']}/scenes/scene_01/assist", json={})
    assert resp.status_code == 502


def test_refine_bracket_led_plain_text_keeps_fallback():
    proposal = ai_service.parse_refine_proposal(
        "[1] A citation-led narration.", current_title="Orig", current_duration=7
    )
    assert proposal.subtitle == "[1] A citation-led narration."
    assert proposal.title == "Orig"
    assert proposal.duration_seconds == 7.0
