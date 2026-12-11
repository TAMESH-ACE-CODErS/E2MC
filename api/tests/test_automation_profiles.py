"""T2-B: AutomationProfile CRUD, validation, and ownership scoping."""

import pytest


def _payload(**overrides):
    payload = {
        "name": "Podcast shorts",
        "description": "Weekly interview highlights",
        "enabled": True,
        "outputs": ["shorts", "long_form"],
        "output_counts": {"shorts": 5, "long_form": 1},
        "min_duration_seconds": 20,
        "max_duration_seconds": 180,
        "theme": "Space industry interviews",
        "audience": "General public",
        "language": "en",
        "edit_profile_ids": ["original", "shorts_9x16"],
    }
    payload.update(overrides)
    return payload


def _create(client, project_id, **overrides):
    return client.post(
        f"/api/projects/{project_id}/automation-profiles", json=_payload(**overrides)
    )


def test_create_valid_profile(client, project):
    resp = _create(client, project["id"])
    assert resp.status_code == 201
    body = resp.json()
    assert body["project_id"] == project["id"]
    assert body["name"] == "Podcast shorts"
    assert body["outputs"] == ["shorts", "long_form"]
    assert body["output_counts"] == {"shorts": 5, "long_form": 1}
    assert body["min_duration_seconds"] == 20
    assert body["max_duration_seconds"] == 180
    assert body["edit_profile_ids"] == ["original", "shorts_9x16"]
    assert body["schema_version"] == 1


def test_create_minimal_profile_uses_safe_defaults(client, project):
    resp = client.post(
        f"/api/projects/{project['id']}/automation-profiles", json={"name": "Bare"}
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["enabled"] is True
    assert body["outputs"] == []
    assert body["output_counts"] == {}
    assert body["min_duration_seconds"] is None
    assert body["max_duration_seconds"] is None
    assert body["theme"] == "" and body["language"] == ""
    assert body["edit_profile_ids"] == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"outputs": ["tiktok_ads"]},  # unknown output type
        {"outputs": ["shorts", "shorts"]},  # duplicate output type
        {"output_counts": {"shorts": -1}},  # negative count
        {"output_counts": {"shorts": 101}},  # count over bound
        {"output_counts": {"shorts": True}},  # bool is not a count
        {"output_counts": {"podcasts": 2}},  # unknown count key
        {"min_duration_seconds": 300, "max_duration_seconds": 60},  # contradictory
        {"min_duration_seconds": 0},  # must be positive
        {"max_duration_seconds": -5},
        {"edit_profile_ids": ["hologram_8k"]},  # unregistered edit profile
        {"language": "en_US!"},  # malformed language tag
        {"name": "x" * 201},  # over length bound
        {"theme": "x" * 2001},
        {"schema_version": 99},  # server-owned; extra fields forbidden
        {"run_on_create": True},  # a profile must not smuggle execution config
    ],
)
def test_invalid_profile_payloads_rejected(client, project, overrides):
    resp = _create(client, project["id"], **overrides)
    assert resp.status_code == 422


def test_language_tags_accepted(client, project):
    assert _create(client, project["id"], language="en-US").status_code == 201
    assert _create(client, project["id"], name="DE", language="de").status_code == 201


def test_create_unknown_project_404(client):
    assert _create(client, "no-such-project").status_code == 404


def test_list_and_get_round_trip(client, project):
    created = _create(client, project["id"]).json()
    listed = client.get(f"/api/projects/{project['id']}/automation-profiles")
    assert listed.status_code == 200
    assert [p["id"] for p in listed.json()] == [created["id"]]

    fetched = client.get(
        f"/api/projects/{project['id']}/automation-profiles/{created['id']}"
    )
    assert fetched.status_code == 200
    assert fetched.json()["theme"] == "Space industry interviews"


def test_profile_access_is_project_scoped(client, project):
    created = _create(client, project["id"]).json()
    other = client.post("/api/projects", json={"name": "Other"}).json()

    base = f"/api/projects/{other['id']}/automation-profiles/{created['id']}"
    assert client.get(base).status_code == 404
    assert client.patch(base, json={"name": "hijacked"}).status_code == 404
    assert client.delete(base).status_code == 404

    # Untouched under its real project.
    assert (
        client.get(f"/api/projects/{project['id']}/automation-profiles/{created['id']}").json()[
            "name"
        ]
        == "Podcast shorts"
    )


def test_patch_updates_fields_and_persists(client, project):
    created = _create(client, project["id"]).json()
    url = f"/api/projects/{project['id']}/automation-profiles/{created['id']}"
    resp = client.patch(url, json={"name": "Renamed", "enabled": False, "outputs": ["compilation"]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["name"] == "Renamed"
    assert body["enabled"] is False
    assert body["outputs"] == ["compilation"]
    assert client.get(url).json()["name"] == "Renamed"


def test_patch_duration_merge_contradiction_rejected_and_unchanged(client, project):
    created = _create(client, project["id"]).json()
    url = f"/api/projects/{project['id']}/automation-profiles/{created['id']}"
    resp = client.patch(url, json={"min_duration_seconds": 600})
    assert resp.status_code == 422
    assert client.get(url).json()["min_duration_seconds"] == 20


def test_patch_can_clear_a_duration_bound(client, project):
    created = _create(client, project["id"]).json()
    url = f"/api/projects/{project['id']}/automation-profiles/{created['id']}"
    resp = client.patch(url, json={"max_duration_seconds": None})
    assert resp.status_code == 200
    assert resp.json()["max_duration_seconds"] is None
    assert resp.json()["min_duration_seconds"] == 20


def test_delete_profile(client, project):
    created = _create(client, project["id"]).json()
    url = f"/api/projects/{project['id']}/automation-profiles/{created['id']}"
    assert client.delete(url).status_code == 204
    assert client.get(url).status_code == 404
    assert client.get(f"/api/projects/{project['id']}/automation-profiles").json() == []
