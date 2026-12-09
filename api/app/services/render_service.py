"""Wrap the Stage 0 media engine for the API. Rendering is never reimplemented here."""

import json
from pathlib import Path

from e2mc.cli import render_document
from e2mc.sources import document as document_model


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


def render_project(project_id: str, project_dir: Path, document: dict) -> RenderResult:
    """Render a project's storyboard through the Stage 0 engine."""
    project_dir.mkdir(parents=True, exist_ok=True)
    work_dir = project_dir / "work"
    exports_dir = project_dir / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    storyboard_path = project_dir / "storyboard.json"
    storyboard_path.write_text(json.dumps(document, indent=2), encoding="utf-8")

    doc = document_model.load_document(storyboard_path)
    summary = render_document(storyboard_path, doc, work_dir, exports_dir)
    return RenderResult(summary["documentary"], summary["short"])
