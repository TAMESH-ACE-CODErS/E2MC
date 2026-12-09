import shutil

import pytest

from e2mc import config
from e2mc.errors import DocumentError, VerifyError
from e2mc.render import ffmpeg as ffmpeg_module
from e2mc.sources import document as document_model
from e2mc.verify import ffprobe as ffprobe_module
from e2mc.cli import render_document


@pytest.mark.skipif(shutil.which("ffprobe") is None, reason="FFmpeg/ffprobe not installed")
def test_full_render_and_verify(tmp_path, monkeypatch, sample_doc_path):
    monkeypatch.setattr(config, "WORK_DIR", tmp_path)
    doc = document_model.load_document(str(sample_doc_path))
    exports_dir = tmp_path / "exports"
    exports_dir.mkdir()
    work_dir = tmp_path / "work"
    summary = render_document(str(sample_doc_path), doc, work_dir, exports_dir)
    assert summary["skipped"] is False
    final_doc = exports_dir / "documentary_60s.mp4"
    final_short = exports_dir / "short_vertical.mp4"
    assert final_doc.exists() and final_short.exists()
    ffprobe_module.verify_output(final_doc, doc.documentary.width, doc.documentary.height, doc.documentary.duration_seconds)
    ffprobe_module.verify_output(final_short, doc.short.width, doc.short.height, doc.short.duration_seconds)
    assert not list(work_dir.glob("*.subtitle.txt")), "subtitle temp files must be cleaned up"


@pytest.mark.skipif(shutil.which("ffprobe") is None, reason="FFmpeg/ffprobe not installed")
def test_duplicate_render_is_idempotent(tmp_path, monkeypatch, sample_doc_path):
    monkeypatch.setattr(config, "WORK_DIR", tmp_path)
    doc = document_model.load_document(str(sample_doc_path))
    exports_dir = tmp_path / "exports"
    exports_dir.mkdir()
    work_dir = tmp_path / "work"
    first = render_document(str(sample_doc_path), doc, work_dir, exports_dir)
    second = render_document(str(sample_doc_path), doc, work_dir, exports_dir)
    assert first["skipped"] is False
    assert second["skipped"] is True


def test_verify_rejects_corrupt_output(tmp_path):
    p = tmp_path / "corrupt.mp4"
    p.write_bytes(b"not a video at all")
    with pytest.raises(VerifyError):
        ffprobe_module.verify_output(p, 1920, 1080)


def test_edge_tts_audio_source_rejected(tmp_path):
    doc = {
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
        "audio": {"source": "edge-tts", "duration_seconds": 60},
        "scenes": [
            {
                "id": "scene_01",
                "duration_seconds": 12,
                "image": {"type": "generated", "width": 1920, "height": 1080, "seed": 11},
                "subtitle": "First light over the ridge.",
            }
        ],
    }
    p = tmp_path / "doc.json"
    p.write_text(__import__("json").dumps(doc), encoding="utf-8")
    with pytest.raises(DocumentError):
        document_model.load_document(str(p))
