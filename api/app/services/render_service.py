"""Wrap the Stage 0 media engine for the API. Rendering is never reimplemented here."""

import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from e2mc.cli import render_document
from e2mc.sources import document as document_model

logger = logging.getLogger("e2mc.render")


class RenderResult:
    def __init__(self, documentary: str, short: str) -> None:
        self.documentary = documentary
        self.short = short


def validate_document(document: dict) -> None:
    """Validate a storyboard using the Stage 0 document loader."""
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(document, f)
        tmp = Path(f.name)
    try:
        document_model.load_document(tmp)
    finally:
        tmp.unlink(missing_ok=True)


def _file_record(path: Path) -> dict:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"name": path.name, "size_bytes": path.stat().st_size, "sha256": digest.hexdigest()}


def _write_manifest(exports_dir: Path, project_id: str, job_id: str | None, summary: dict, document: dict) -> None:
    """Best-effort render manifest; never fail a verified render over metadata."""
    try:
        documentary = Path(summary["documentary"])
        short = Path(summary["short"])
        payload = {
            "job_id": job_id,
            "project_id": project_id,
            "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "documentary": _file_record(documentary),
            "short": _file_record(short),
            "config": {
                "scene_count": len(document.get("scenes") or []),
                "documentary_duration_seconds": (document.get("documentary") or {}).get("duration_seconds"),
                "short_duration_seconds": (document.get("short") or {}).get("duration_seconds"),
                "short_source_scene_id": (document.get("short") or {}).get("source_scene_id"),
            },
        }
        tmp = exports_dir / ".manifest.json.tmp"
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, exports_dir / "manifest.json")
    except OSError:
        logger.warning("Could not write render manifest for project %s job %s", project_id, job_id, exc_info=True)


def render_project(
    project_id: str,
    project_dir: Path,
    document: dict,
    job_id: str | None = None,
) -> RenderResult:
    """Render a project's storyboard through the Stage 0 engine.

    When ``job_id`` is supplied, outputs go into a job-scoped directory so a new
    render can never overwrite a previous render's verified files.
    """
    project_dir.mkdir(parents=True, exist_ok=True)
    work_dir = project_dir / "work"
    exports_dir = project_dir / "exports" / job_id if job_id else project_dir / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    storyboard_path = project_dir / "storyboard.json"
    storyboard_path.write_text(json.dumps(document, indent=2), encoding="utf-8")

    doc = document_model.load_document(storyboard_path)
    summary = render_document(storyboard_path, doc, work_dir, exports_dir)
    _write_manifest(exports_dir, project_id, job_id, summary, document)
    return RenderResult(summary["documentary"], summary["short"])
