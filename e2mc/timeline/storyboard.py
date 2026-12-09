"""Storyboard timeline helpers (Stage 0)."""

from typing import List

from ..errors import DocumentError
from ..sources import document as document_model
from ..sources.document import Document, Scene


def ordered_scenes(doc: Document) -> List[Scene]:
    return sorted(doc.scenes, key=lambda s: s.start_seconds)


def get_scene(doc: Document, scene_id: str) -> Scene:
    for s in doc.scenes:
        if s.id == scene_id:
            return s
    raise DocumentError(f"Unknown scene id: {scene_id!r}.")


def get_short_source(doc: Document):
    return get_scene(doc, doc.short.source_scene_id)
