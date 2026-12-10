import json

import pytest

from e2mc.errors import DocumentError
from e2mc.sources import document as document_model


def _base_doc() -> dict:
    return {
        "schema_version": 1,
        "project": "E2MC Sample Documentary",
        "documentary": {
            "output_path": "exports/documentary_60s.mp4",
            "width": 1920,
            "height": 1080,
            "duration_seconds": 60,
        },
        "short": {
            "output_path": "exports/short_vertical.mp4",
            "width": 1080,
            "height": 1920,
            "duration_seconds": 6,
            "source_scene_id": "scene_01",
        },
        "audio": {"source": "generated", "duration_seconds": 60},
        "scenes": [
            {
                "id": "scene_01",
                "duration_seconds": 12,
                "image": {"type": "generated", "width": 1920, "height": 1080, "seed": 11},
                "subtitle": "First light over the ridge.",
            }
        ],
    }


def test_load_valid_document(sample_doc_path):
    doc = document_model.load_document(str(sample_doc_path))
    assert doc.schema_version == 1
    assert doc.documentary.width == 1920
    assert doc.documentary.height == 1080
    assert doc.short.width == 1080
    assert doc.short.height == 1920
    assert len(doc.scenes) == 5
    assert abs(doc.total_scene_duration - 60.0) < 1e-6


def test_load_missing_file_raises(tmp_path):
    with pytest.raises(DocumentError):
        document_model.load_document(str(tmp_path / "missing.json"))


def test_load_invalid_json_raises(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("{not json", encoding="utf-8")
    with pytest.raises(DocumentError):
        document_model.load_document(str(p))


def test_load_wrong_schema_version_raises(tmp_path):
    doc = _base_doc()
    doc["schema_version"] = 2
    p = tmp_path / "doc.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(DocumentError):
        document_model.load_document(str(p))


def test_load_missing_scenes_raises(tmp_path):
    doc = _base_doc()
    doc["scenes"] = []
    p = tmp_path / "doc.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(DocumentError):
        document_model.load_document(str(p))


def test_load_zero_duration_scene_raises(tmp_path):
    doc = _base_doc()
    doc["scenes"][0]["duration_seconds"] = 0
    p = tmp_path / "doc.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(DocumentError):
        document_model.load_document(str(p))


def test_load_scene_duration_mismatch_raises(tmp_path):
    doc = _base_doc()
    doc["documentary"]["duration_seconds"] = 61
    p = tmp_path / "doc.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(DocumentError):
        document_model.load_document(str(p))


def test_load_unknown_short_source_raises(tmp_path):
    doc = _base_doc()
    doc["short"]["source_scene_id"] = "scene_99"
    p = tmp_path / "doc.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(DocumentError):
        document_model.load_document(str(p))


def test_load_invalid_audio_source_raises(tmp_path):
    doc = _base_doc()
    doc["audio"]["source"] = "openai"
    p = tmp_path / "doc.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(DocumentError):
        document_model.load_document(str(p))


def test_load_unsupported_image_type_raises(tmp_path):
    doc = _base_doc()
    doc["scenes"][0]["image"]["type"] = "unsupported"
    p = tmp_path / "doc.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(DocumentError):
        document_model.load_document(str(p))


@pytest.mark.parametrize(
    "bad_id",
    [
        "..\\..\\pwned",
        "../../pwned",
        "..\\..\\..\\pwned",
        "scene/01",
        "scene\\01",
        "scene 01",
        "scene:01",
        "scène",
        "a" * 65,
        "scene.mp4",
    ],
)
def test_load_unsafe_scene_id_raises(tmp_path, bad_id):
    doc = _base_doc()
    doc["scenes"][0]["id"] = bad_id
    p = tmp_path / "doc.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(DocumentError):
        document_model.load_document(str(p))


def test_load_oversized_subtitle_raises(tmp_path):
    doc = _base_doc()
    doc["scenes"][0]["subtitle"] = "x" * (document_model.MAX_SUBTITLE_CHARS + 1)
    p = tmp_path / "doc.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(DocumentError):
        document_model.load_document(str(p))


def test_load_too_many_scenes_raises(tmp_path):
    doc = _base_doc()
    scene = doc["scenes"][0]
    doc["scenes"] = [dict(scene, id=f"s{i}") for i in range(document_model.MAX_SCENES + 1)]
    p = tmp_path / "doc.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(DocumentError):
        document_model.load_document(str(p))


def test_load_infinite_duration_raises(tmp_path):
    doc = _base_doc()
    doc["documentary"]["duration_seconds"] = float("inf")
    p = tmp_path / "doc.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(DocumentError):
        document_model.load_document(str(p))


def test_load_oversized_scene_title_raises(tmp_path):
    doc = _base_doc()
    doc["scenes"][0]["title"] = "t" * (document_model.MAX_SCENE_TITLE_CHARS + 1)
    p = tmp_path / "doc.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(DocumentError):
        document_model.load_document(str(p))


@pytest.mark.parametrize("good_id", ["scene_01", "Scene-2", "a", "a" * 64, "SCENE123"])
def test_load_safe_scene_ids_accepted(tmp_path, good_id):
    doc = _base_doc()
    doc["documentary"]["duration_seconds"] = 12
    doc["scenes"][0]["id"] = good_id
    doc["short"]["source_scene_id"] = good_id
    p = tmp_path / "doc.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    loaded = document_model.load_document(str(p))
    assert loaded.scenes[0].id == good_id
