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
