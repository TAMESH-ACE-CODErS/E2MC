"""Storyboard / document input model and validation (Stage 0)."""

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from ..errors import DocumentError

SCHEMA_VERSION = 1
VALID_AUDIO_SOURCES = ("generated",)
DOCUMENTARY_SIZE = (1920, 1080)
SHORT_SIZE = (1080, 1920)
# Scene ids become parts of render file names, so they must be filesystem-safe.
SCENE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# Generous limits: ~90 minutes of scenes, long-form narration text.
MAX_SCENES = 1000
MAX_SUBTITLE_CHARS = 5000
MAX_SCENE_TITLE_CHARS = 200


def _is_positive_number(value) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value > 0
    )


@dataclass(frozen=True)
class ImageSpec:
    type: str  # "generated" | "local"
    width: int = 0
    height: int = 0
    seed: int = 0
    path: Optional[str] = None

    @classmethod
    def generated(cls, width: int, height: int, seed: int) -> "ImageSpec":
        return cls(type="generated", width=width, height=height, seed=seed)

    @classmethod
    def local(cls, path: str) -> "ImageSpec":
        return cls(type="local", path=path)


@dataclass
class Scene:
    id: str
    duration_seconds: float
    image: ImageSpec
    subtitle: Optional[str]
    start_seconds: float = 0.0
    end_seconds: float = 0.0


@dataclass
class Documentary:
    output_path: str
    width: int
    height: int
    duration_seconds: float


@dataclass
class Short:
    output_path: str
    width: int
    height: int
    duration_seconds: float
    source_scene_id: str


@dataclass
class Audio:
    source: str
    duration_seconds: float


@dataclass
class Document:
    schema_version: int
    project: str
    documentary: Documentary
    short: Short
    audio: Audio
    scenes: List[Scene] = field(default_factory=list)

    @property
    def scene_ids(self) -> List[str]:
        return [s.id for s in self.scenes]

    @property
    def total_scene_duration(self) -> float:
        return sum(s.duration_seconds for s in self.scenes)


def _fail(message: str) -> None:
    raise DocumentError(message)


def _validate_image(raw) -> ImageSpec:
    if not isinstance(raw, dict):
        _fail("Scene image must be an object.")
    itype = raw.get("type")
    if itype not in ("generated", "local"):
        _fail(f"Unsupported image type: {itype!r}.")
    if itype == "generated":
        width = raw.get("width")
        height = raw.get("height")
        seed = raw.get("seed")
        if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
            _fail("Generated image requires positive integer width/height.")
        if not isinstance(seed, int):
            _fail("Generated image requires integer seed.")
        return ImageSpec.generated(width, height, seed)
    path = raw.get("path")
    if not isinstance(path, str) or not path.strip():
        _fail("Local image requires a non-empty path.")
    return ImageSpec.local(path)


def _validate_document(raw) -> Document:
    if not isinstance(raw, dict):
        _fail("Document root must be a JSON object.")
    if raw.get("schema_version") != SCHEMA_VERSION:
        _fail(f"Unsupported schema_version: {raw.get('schema_version')!r}. Expected {SCHEMA_VERSION}.")
    project = raw.get("project")
    if not isinstance(project, str) or not project.strip():
        _fail("Document requires a non-empty 'project' string.")

    doc_raw = raw.get("documentary")
    if not isinstance(doc_raw, dict):
        _fail("Document requires a 'documentary' object.")
    output_path = doc_raw.get("output_path")
    if not isinstance(output_path, str) or not output_path.strip():
        _fail("Documentary requires a non-empty 'output_path'.")
    width = doc_raw.get("width")
    height = doc_raw.get("height")
    duration = doc_raw.get("duration_seconds")
    if width != DOCUMENTARY_SIZE[0] or height != DOCUMENTARY_SIZE[1]:
        _fail(f"Stage 0 documentary must be {DOCUMENTARY_SIZE[0]}x{DOCUMENTARY_SIZE[1]}.")
    if not _is_positive_number(duration):
        _fail("Documentary requires positive 'duration_seconds'.")

    short_raw = raw.get("short")
    if not isinstance(short_raw, dict):
        _fail("Document requires a 'short' object.")
    short_path = short_raw.get("output_path")
    if not isinstance(short_path, str) or not short_path.strip():
        _fail("Short requires a non-empty 'output_path'.")
    short_width = short_raw.get("width")
    short_height = short_raw.get("height")
    short_duration = short_raw.get("duration_seconds")
    short_source = short_raw.get("source_scene_id")
    if short_width != SHORT_SIZE[0] or short_height != SHORT_SIZE[1]:
        _fail(f"Stage 0 short must be {SHORT_SIZE[0]}x{SHORT_SIZE[1]} vertical.")
    if not _is_positive_number(short_duration):
        _fail("Short requires positive 'duration_seconds'.")
    if not isinstance(short_source, str) or not short_source:
        _fail("Short requires a 'source_scene_id'.")

    audio_raw = raw.get("audio")
    if not isinstance(audio_raw, dict):
        _fail("Document requires an 'audio' object.")
    audio_source = audio_raw.get("source")
    audio_duration = audio_raw.get("duration_seconds")
    if audio_source not in VALID_AUDIO_SOURCES:
        _fail(f"Unsupported audio source: {audio_source!r}.")
    if not _is_positive_number(audio_duration):
        _fail("Audio requires positive 'duration_seconds'.")

    scenes_raw = raw.get("scenes")
    if not isinstance(scenes_raw, list) or len(scenes_raw) == 0:
        _fail("Document requires a non-empty 'scenes' array.")
    if len(scenes_raw) > MAX_SCENES:
        _fail(f"Document has too many scenes ({len(scenes_raw)}); the limit is {MAX_SCENES}.")
    scenes: List[Scene] = []
    seen_ids = set()
    total = 0.0
    for idx, s in enumerate(scenes_raw):
        if not isinstance(s, dict):
            _fail(f"Scene at index {idx} must be an object.")
        sid = s.get("id")
        if not isinstance(sid, str) or not sid.strip():
            _fail(f"Scene at index {idx} requires a non-empty 'id'.")
        if not SCENE_ID_PATTERN.fullmatch(sid):
            _fail(f"Scene id {sid!r} is invalid: use 1-64 characters of letters, digits, '_' or '-'.")
        if sid in seen_ids:
            _fail(f"Duplicate scene id: {sid!r}.")
        seen_ids.add(sid)
        dur = s.get("duration_seconds")
        if not _is_positive_number(dur):
            _fail(f"Scene {sid!r} requires positive 'duration_seconds'.")
        image = _validate_image(s.get("image"))
        subtitle = s.get("subtitle")
        if subtitle is not None:
            if not isinstance(subtitle, str):
                _fail(f"Scene {sid!r} subtitle must be a string.")
            if len(subtitle) > MAX_SUBTITLE_CHARS:
                _fail(f"Scene {sid!r} subtitle exceeds {MAX_SUBTITLE_CHARS} characters.")
        scene_title = s.get("title")
        if scene_title is not None:
            if not isinstance(scene_title, str) or len(scene_title) > MAX_SCENE_TITLE_CHARS:
                _fail(f"Scene {sid!r} title must be a string of at most {MAX_SCENE_TITLE_CHARS} characters.")
        scenes.append(Scene(id=sid, duration_seconds=float(dur), image=image, subtitle=subtitle))
        total += float(dur)

    if abs(total - float(doc_raw["duration_seconds"])) > 1e-6:
        _fail(f"Sum of scene durations ({total}) does not match documentary duration ({doc_raw['duration_seconds']}).")

    if short_source not in seen_ids:
        _fail(f"Short source_scene_id {short_source!r} does not match any scene id.")

    return Document(
        schema_version=SCHEMA_VERSION,
        project=project,
        documentary=Documentary(
            output_path=output_path,
            width=DOCUMENTARY_SIZE[0],
            height=DOCUMENTARY_SIZE[1],
            duration_seconds=float(doc_raw["duration_seconds"]),
        ),
        short=Short(
            output_path=short_path,
            width=SHORT_SIZE[0],
            height=SHORT_SIZE[1],
            duration_seconds=float(short_raw["duration_seconds"]),
            source_scene_id=short_source,
        ),
        audio=Audio(source=audio_source, duration_seconds=float(audio_duration)),
        scenes=scenes,
    )


def load_document(path) -> Document:
    p = Path(path)
    if not p.exists():
        raise DocumentError(f"Document not found: {p}")
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise DocumentError(f"Invalid JSON in {p}: {exc}") from exc
    doc = _validate_document(raw)
    t = 0.0
    for s in doc.scenes:
        s.start_seconds = t
        s.end_seconds = t + s.duration_seconds
        t += s.duration_seconds
    return doc
