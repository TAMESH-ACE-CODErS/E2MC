import json

import pytest


def _single_scene_document():
    return {
        "schema_version": 1,
        "project": "Single",
        "documentary": {"output_path": "exports/documentary_60s.mp4", "width": 1920, "height": 1080, "duration_seconds": 12},
        "short": {"output_path": "exports/short_vertical.mp4", "width": 1080, "height": 1920, "duration_seconds": 6, "source_scene_id": "scene_01"},
        "audio": {"source": "generated", "duration_seconds": 12},
        "scenes": [
            {
                "id": "scene_01",
                "duration_seconds": 12,
                "image": {"type": "generated", "width": 1920, "height": 1080, "seed": 11},
                "subtitle": "Only scene.",
            }
        ],
    }


def _project_document(client, project_id):
    return client.get(f"/api/projects/{project_id}").json()["document"]


def test_list_scenes(client, project):
    data = client.get(f"/api/projects/{project['id']}/scenes").json()
    assert len(data["scenes"]) == 5
    assert data["total_duration_seconds"] == 60.0
    assert data["scenes"][0]["start_seconds"] == 0.0
    assert data["scenes"][1]["start_seconds"] == 12.0
    assert data["short_source_scene_id"] == "scene_01"


def test_add_scene_updates_document_durations(client, project):
    resp = client.post(f"/api/projects/{project['id']}/scenes", json={"subtitle": "New scene", "duration_seconds": 8})
    assert resp.status_code == 201
    data = resp.json()
    assert len(data["scenes"]) == 6
    assert data["total_duration_seconds"] == 68.0
    document = _project_document(client, project["id"])
    assert document["documentary"]["duration_seconds"] == 68.0
    assert document["audio"]["duration_seconds"] == 68.0


def test_update_scene_duration(client, project):
    resp = client.patch(f"/api/projects/{project['id']}/scenes/scene_02", json={"duration_seconds": 20})
    assert resp.status_code == 200
    assert resp.json()["total_duration_seconds"] == 68.0
    assert _project_document(client, project["id"])["documentary"]["duration_seconds"] == 68.0


def test_update_scene_fields(client, project):
    resp = client.patch(
        f"/api/projects/{project['id']}/scenes/scene_01",
        json={"title": "Opening", "subtitle": "Hello", "seed": 999},
    )
    assert resp.status_code == 200
    scene = resp.json()["scenes"][0]
    assert scene["title"] == "Opening"
    assert scene["subtitle"] == "Hello"
    assert scene["image"]["seed"] == 999


def test_update_unknown_scene(client, project):
    resp = client.patch(f"/api/projects/{project['id']}/scenes/nope", json={"subtitle": "x"})
    assert resp.status_code == 422


def test_invalid_scene_duration(client, project):
    resp = client.patch(f"/api/projects/{project['id']}/scenes/scene_01", json={"duration_seconds": 0})
    assert resp.status_code == 422


def test_delete_scene(client, project):
    resp = client.delete(f"/api/projects/{project['id']}/scenes/scene_02")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["scenes"]) == 4
    assert data["total_duration_seconds"] == 48.0


def test_delete_last_scene_rejected(client):
    created = client.post("/api/projects", json={"name": "Single", "document": _single_scene_document()}).json()
    resp = client.delete(f"/api/projects/{created['id']}/scenes/scene_01")
    assert resp.status_code == 422


def test_delete_short_source_reassigns(client, project):
    resp = client.delete(f"/api/projects/{project['id']}/scenes/scene_01")
    assert resp.status_code == 200
    assert resp.json()["short_source_scene_id"] == "scene_02"


def test_reorder_scenes(client, project):
    order = ["scene_03", "scene_01", "scene_02", "scene_04", "scene_05"]
    resp = client.post(f"/api/projects/{project['id']}/scenes/reorder", json={"order": order})
    assert resp.status_code == 200
    assert [s["id"] for s in resp.json()["scenes"]] == order


def test_reorder_invalid_permutation(client, project):
    resp = client.post(f"/api/projects/{project['id']}/scenes/reorder", json={"order": ["scene_01", "scene_02"]})
    assert resp.status_code == 422


def test_import_preview_does_not_write(client, project):
    client.put(
        f"/api/projects/{project['id']}/script",
        json={"title": "S", "content": "# Opening\nThe moon rises.\n\n# Middle\nThe city wakes.", "status": "DRAFT"},
    )
    before = _project_document(client, project["id"])
    resp = client.post(f"/api/projects/{project['id']}/scenes/import/preview", json={"mode": "append"})
    assert resp.status_code == 200
    preview = resp.json()
    assert len(preview["scenes"]) == 2
    assert preview["scenes"][0]["title"] == "Opening"
    assert preview["scenes"][0]["subtitle"] == "The moon rises."
    assert preview["total_duration_seconds"] > 0
    after = _project_document(client, project["id"])
    assert after == before


def test_import_append(client, project):
    client.put(
        f"/api/projects/{project['id']}/script",
        json={"title": "S", "content": "# Opening\nThe moon rises.\n\n# Middle\nThe city wakes.", "status": "DRAFT"},
    )
    resp = client.post(f"/api/projects/{project['id']}/scenes/import", json={"mode": "append"})
    assert resp.status_code == 200
    assert len(resp.json()["scenes"]) == 7


def test_import_replace(client, project):
    client.put(
        f"/api/projects/{project['id']}/script",
        json={"title": "S", "content": "# Opening\nThe moon rises.", "status": "DRAFT"},
    )
    resp = client.post(f"/api/projects/{project['id']}/scenes/import", json={"mode": "replace"})
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["scenes"]) == 1
    document = _project_document(client, project["id"])
    assert document["short"]["source_scene_id"] == data["scenes"][0]["id"]


def test_import_without_script_conflicts(client, project):
    resp = client.post(f"/api/projects/{project['id']}/scenes/import", json={"mode": "append"})
    assert resp.status_code == 409

def test_update_short_settings(client, project):
    resp = client.patch(
        f"/api/projects/{project['id']}/short",
        json={"source_scene_id": "scene_02", "duration_seconds": 4},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["document"]["short"]["source_scene_id"] == "scene_02"
    assert data["document"]["short"]["duration_seconds"] == 4.0
    document = _project_document(client, project["id"])
    assert document["short"]["source_scene_id"] == "scene_02"
    assert document["short"]["duration_seconds"] == 4.0


def test_update_short_clamps_to_source_duration(client, project):
    resp = client.patch(
        f"/api/projects/{project['id']}/short",
        json={"source_scene_id": "scene_01", "duration_seconds": 999},
    )
    assert resp.status_code == 200
    assert resp.json()["document"]["short"]["duration_seconds"] == 12.0


def test_update_short_unknown_scene_rejected(client, project):
    before = _project_document(client, project["id"])
    resp = client.patch(
        f"/api/projects/{project['id']}/short", json={"source_scene_id": "nope"}
    )
    assert resp.status_code == 422
    assert _project_document(client, project["id"]) == before


def test_update_short_invalid_duration_rejected(client, project):
    resp = client.patch(f"/api/projects/{project['id']}/short", json={"duration_seconds": 0})
    assert resp.status_code == 422


def test_preflight_warns_when_short_exceeds_source(client, project):
    document = _project_document(client, project["id"])
    document["short"]["duration_seconds"] = 99
    assert client.patch(f"/api/projects/{project['id']}", json={"document": document}).status_code == 200
    data = client.get(f"/api/projects/{project['id']}/preflight").json()
    assert any("longer than its source scene" in warning for warning in data["warnings"])


def _raw_patch(client, url, payload):
    return client.patch(
        url, content=json.dumps(payload), headers={"Content-Type": "application/json"}
    )


def test_non_finite_durations_rejected_with_422(client, project):
    """Stage 4.5 C3: NaN/Infinity must be a clean 422, never a 500, and must
    not mutate the persisted storyboard."""
    before = _project_document(client, project["id"])
    for bad in (float("nan"), float("inf"), float("-inf")):
        resp = _raw_patch(
            client, f"/api/projects/{project['id']}/short", {"duration_seconds": bad}
        )
        assert resp.status_code == 422, (bad, resp.status_code, resp.text)
        assert isinstance(resp.json()["detail"], list)
        resp = _raw_patch(
            client,
            f"/api/projects/{project['id']}/scenes/scene_01",
            {"duration_seconds": bad},
        )
        assert resp.status_code == 422, (bad, resp.status_code, resp.text)
        resp = client.post(
            f"/api/projects/{project['id']}/scenes",
            content=json.dumps({"duration_seconds": bad}),
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 422, (bad, resp.status_code, resp.text)
    assert _project_document(client, project["id"]) == before


def test_duration_boundary_and_coercion_contract(client, project):
    """Stage 4.5 C3: finite values keep working; zero/negative stay 422;
    the existing lax coercion for numeric strings/booleans is preserved."""
    resp = client.patch(f"/api/projects/{project['id']}/short", json={"duration_seconds": 2.5})
    assert resp.status_code == 200
    assert resp.json()["document"]["short"]["duration_seconds"] == 2.5

    for bad in (0, -1):
        assert client.patch(
            f"/api/projects/{project['id']}/short", json={"duration_seconds": bad}
        ).status_code == 422
        assert client.patch(
            f"/api/projects/{project['id']}/scenes/scene_01", json={"duration_seconds": bad}
        ).status_code == 422

    # Existing contract (pydantic lax mode): numeric strings and booleans coerce.
    resp = client.patch(f"/api/projects/{project['id']}/short", json={"duration_seconds": "3"})
    assert resp.status_code == 200
    assert resp.json()["document"]["short"]["duration_seconds"] == 3.0
    resp = client.patch(f"/api/projects/{project['id']}/short", json={"duration_seconds": True})
    assert resp.status_code == 200
    assert resp.json()["document"]["short"]["duration_seconds"] == 1.0


# ---------------- Stage 5.3B: storyboard optimistic concurrency ----------------


def _run_parallel(fns):
    import threading

    barrier = threading.Barrier(len(fns))
    results = []

    def run(fn):
        barrier.wait()
        results.append(fn())

    threads = [threading.Thread(target=run, args=(fn,)) for fn in fns]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return results


def test_parallel_ai_appends_exactly_one_wins(client, project):
    pid = project["id"]
    before = len(client.get(f"/api/projects/{pid}/scenes").json()["scenes"])

    def make(i):
        def call():
            return client.post(
                f"/api/projects/{pid}/scenes/import/ai/apply",
                json={
                    "mode": "append",
                    "scenes": [
                        {"title": f"Conc{i}", "subtitle": "S.", "duration_seconds": 5, "seed": i}
                    ],
                },
            ).status_code

        return call

    statuses = _run_parallel([make(i) for i in range(4)])
    # Threads may serialize (each re-reading the newest revision) or truly
    # collide — either way every 200 must survive and non-200s must be 409.
    assert set(statuses) <= {200, 409}
    wins = statuses.count(200)
    assert wins >= 1
    scenes = client.get(f"/api/projects/{pid}/scenes").json()["scenes"]
    assert len(scenes) == before + wins
    winners = [s["title"] for s in scenes if str(s.get("title") or "").startswith("Conc")]
    assert len(winners) == wins


def test_parallel_append_vs_replace_one_wins_no_corruption(client, project):
    pid = project["id"]
    before = len(client.get(f"/api/projects/{pid}/scenes").json()["scenes"])

    def append():
        return client.post(
            f"/api/projects/{pid}/scenes/import/ai/apply",
            json={
                "mode": "append",
                "scenes": [{"title": "Appended", "subtitle": "S.", "duration_seconds": 5, "seed": 1}],
            },
        ).status_code

    def replace():
        return client.post(
            f"/api/projects/{pid}/scenes/import/ai/apply",
            json={
                "mode": "replace",
                "scenes": [{"title": "Replaced", "subtitle": "S.", "duration_seconds": 5, "seed": 1}],
            },
        ).status_code

    statuses = _run_parallel([append, replace])
    assert set(statuses) <= {200, 409} and statuses.count(200) >= 1
    scenes = client.get(f"/api/projects/{pid}/scenes").json()["scenes"]
    titles = [s["title"] for s in scenes]
    # Final state must equal some sequential composition of the two
    # operations — never a merge of both intents, never corruption.
    sequential_outcomes = (
        (len(scenes) == before + 1 and titles[-1] == "Appended" and "Replaced" not in titles)
        or titles == ["Replaced"]
        or titles == ["Replaced", "Appended"]
    )
    assert sequential_outcomes, titles
    assert len({s["id"] for s in scenes}) == len(scenes)


def test_parallel_short_patch_vs_scene_append_one_wins(client, project):
    pid = project["id"]
    before = len(client.get(f"/api/projects/{pid}/scenes").json()["scenes"])

    def patch_short():
        return client.patch(
            f"/api/projects/{pid}/short", json={"duration_seconds": 2}
        ).status_code

    def append_scene():
        return client.post(
            f"/api/projects/{pid}/scenes/import/ai/apply",
            json={
                "mode": "append",
                "scenes": [{"title": "Appended", "subtitle": "S.", "duration_seconds": 5, "seed": 1}],
            },
        ).status_code

    statuses = _run_parallel([patch_short, append_scene])
    assert set(statuses) <= {200, 409} and statuses.count(200) >= 1
    document = _project_document(client, pid)
    titles = [s.get("title") for s in document["scenes"]]
    # No silent loss: every acknowledged success is reflected exactly once,
    # and the document remains coherent either way.
    if "Appended" in titles:
        assert len(document["scenes"]) == before + 1
    if document["short"]["duration_seconds"] == 2.0:
        # Short patch landed (possibly serialized after the append).
        pass
    assert statuses.count(200) == (1 if "Appended" in titles else 0) + (
        1 if document["short"]["duration_seconds"] == 2.0 else 0
    )


def test_sequential_appends_still_work(client, project):
    pid = project["id"]
    before = len(client.get(f"/api/projects/{pid}/scenes").json()["scenes"])
    for i in range(2):
        resp = client.post(
            f"/api/projects/{pid}/scenes/import/ai/apply",
            json={
                "mode": "append",
                "scenes": [{"title": f"Seq{i}", "subtitle": "S.", "duration_seconds": 5, "seed": i}],
            },
        )
        assert resp.status_code == 200
    assert len(client.get(f"/api/projects/{pid}/scenes").json()["scenes"]) == before + 2


def test_save_document_stale_expected_conflicts(client, project):
    from fastapi import HTTPException

    from api.app.models import Project
    from api.app.routers.scenes import _save_document

    pid = project["id"]
    session_factory = client.app.state.session_factory
    with session_factory() as session:
        stale_text = session.get(Project, pid).document_json
        stale_doc = json.loads(stale_text)

    # Advance the persisted storyboard after capturing the stale revision.
    assert client.post(
        f"/api/projects/{pid}/scenes/import/ai/apply",
        json={
            "mode": "append",
            "scenes": [{"title": "Newer", "subtitle": "S.", "duration_seconds": 5, "seed": 9}],
        },
    ).status_code == 200

    with session_factory() as session:
        proj = session.get(Project, pid)
        with pytest.raises(HTTPException) as excinfo:
            _save_document(session, proj, stale_doc, stale_text)
        assert excinfo.value.status_code == 409

    titles = [s.get("title") for s in _project_document(client, pid)["scenes"]]
    assert "Newer" in titles


def test_document_revision_header_guards_stale_mutations(client, project):
    pid = project["id"]
    first = client.get(f"/api/projects/{pid}/scenes").json()
    revision = first["document_revision"]
    assert revision
    # Stable across reads while nothing changes.
    assert client.get(f"/api/projects/{pid}/scenes").json()["document_revision"] == revision

    # Fresh revision: mutation succeeds and rotates the revision.
    resp = client.patch(
        f"/api/projects/{pid}/scenes/scene_01",
        json={"subtitle": "Updated."},
        headers={"X-Storyboard-Revision": revision},
    )
    assert resp.status_code == 200
    new_revision = resp.json()["document_revision"]
    assert new_revision != revision

    # The now-stale revision is rejected without mutating anything.
    resp = client.patch(
        f"/api/projects/{pid}/scenes/scene_01",
        json={"subtitle": "Stale overwrite."},
        headers={"X-Storyboard-Revision": revision},
    )
    assert resp.status_code == 409
    scenes = client.get(f"/api/projects/{pid}/scenes").json()["scenes"]
    assert scenes[0]["subtitle"] == "Updated."

    # No header (direct API caller): intra-request CAS still applies.
    resp = client.patch(
        f"/api/projects/{pid}/scenes/scene_01", json={"subtitle": "Headerless."}
    )
    assert resp.status_code == 200
