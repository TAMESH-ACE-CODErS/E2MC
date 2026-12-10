"""Structured scene operations over the Stage 0 storyboard document.

The storyboard JSON stays the single source of truth for production structure.
Every mutation goes through this service, which re-applies the Stage 0
invariants before the router validates and persists the document.
"""

import copy
import re
from typing import List, Optional

from e2mc.errors import DocumentError

WORDS_PER_SECOND = 2.5
DEFAULT_SCENE_SECONDS = 6.0
MAX_SUBTITLE_CHARS = 90


def _first_sentence(text: str) -> str:
    text = " ".join(text.split())
    if not text:
        return ""
    match = re.search(r"(?<=[.!?])\s", text)
    sentence = text[: match.start() + 1] if match else text
    if len(sentence) > MAX_SUBTITLE_CHARS:
        cut = sentence[:MAX_SUBTITLE_CHARS].rsplit(" ", 1)[0]
        sentence = cut + "…"
    return sentence


def split_script_sections(content: str) -> List[tuple[Optional[str], str]]:
    """Split a script into (heading, text) sections.

    Markdown headings define sections. A script without headings is split on
    blank lines instead.
    """
    lines = content.splitlines()
    has_heading = any(line.strip().startswith("#") for line in lines)

    if not has_heading:
        blocks = [b.strip() for b in re.split(r"\n\s*\n", content) if b.strip()]
        return [(None, block) for block in blocks]

    sections: List[tuple[Optional[str], str]] = []
    heading: Optional[str] = None
    buffer: List[str] = []
    for line in lines:
        if line.strip().startswith("#"):
            if heading is not None or buffer:
                sections.append((heading, "\n".join(buffer).strip()))
            heading = line.strip().lstrip("#").strip() or None
            buffer = []
        else:
            buffer.append(line)
    if heading is not None or buffer:
        sections.append((heading, "\n".join(buffer).strip()))
    return [(h, t) for h, t in sections if h or t]


class StoryboardService:
    def __init__(self, document: dict):
        self.document = copy.deepcopy(document)

    # ---------- helpers ----------

    @property
    def scenes(self) -> List[dict]:
        return self.document["scenes"]

    def find(self, scene_id: str) -> dict:
        for scene in self.scenes:
            if scene.get("id") == scene_id:
                return scene
        raise DocumentError(f"Unknown scene id: {scene_id!r}.")

    def _next_scene_id(self) -> str:
        existing = {s["id"] for s in self.scenes}
        n = 1
        while f"scene_{n:02d}" in existing:
            n += 1
        return f"scene_{n:02d}"

    # ---------- operations ----------

    def add_scene(
        self,
        title: Optional[str] = None,
        subtitle: Optional[str] = None,
        duration_seconds: float = DEFAULT_SCENE_SECONDS,
        seed: Optional[int] = None,
    ) -> dict:
        index = len(self.scenes) + 1
        scene = {
            "id": self._next_scene_id(),
            "duration_seconds": float(duration_seconds),
            "image": {
                "type": "generated",
                "width": self.document["documentary"]["width"],
                "height": self.document["documentary"]["height"],
                "seed": int(seed) if seed is not None else 100 + index,
            },
            "subtitle": subtitle or "",
        }
        if title:
            scene["title"] = title
        self.scenes.append(scene)
        return scene

    def update_scene(
        self,
        scene_id: str,
        title: Optional[str] = None,
        subtitle: Optional[str] = None,
        duration_seconds: Optional[float] = None,
        seed: Optional[int] = None,
        image_path: Optional[str] = None,
    ) -> dict:
        scene = self.find(scene_id)
        if title is not None:
            scene["title"] = title
        if subtitle is not None:
            scene["subtitle"] = subtitle
        if duration_seconds is not None:
            scene["duration_seconds"] = float(duration_seconds)
        if seed is not None:
            image = scene.get("image") or {}
            if image.get("type") != "generated":
                image = {
                    "type": "generated",
                    "width": self.document["documentary"]["width"],
                    "height": self.document["documentary"]["height"],
                }
            image["seed"] = int(seed)
            scene["image"] = image
        if image_path is not None:
            scene["image"] = {"type": "local", "path": image_path}
        return scene

    def delete_scene(self, scene_id: str) -> None:
        if len(self.scenes) <= 1:
            raise DocumentError("Cannot delete the last scene.")
        self.find(scene_id)
        self.document["scenes"] = [s for s in self.scenes if s["id"] != scene_id]

    def update_short(
        self,
        source_scene_id: Optional[str] = None,
        duration_seconds: Optional[float] = None,
    ) -> dict:
        """Change which scene the short is cut from and for how long."""
        short = self.document["short"]
        if source_scene_id is not None:
            self.find(source_scene_id)
            short["source_scene_id"] = source_scene_id
        if duration_seconds is not None:
            short["duration_seconds"] = float(duration_seconds)
        return short

    def reorder(self, order: List[str]) -> None:
        ids = [s["id"] for s in self.scenes]
        if sorted(order) != sorted(ids) or len(set(order)) != len(order):
            raise DocumentError("Reorder must be a permutation of the current scene ids.")
        by_id = {s["id"]: s for s in self.scenes}
        self.document["scenes"] = [by_id[scene_id] for scene_id in order]

    def normalize(self) -> dict:
        """Re-apply Stage 0 invariants after a mutation."""
        total = round(sum(float(s["duration_seconds"]) for s in self.scenes), 3)
        self.document["documentary"]["duration_seconds"] = total
        self.document["audio"]["duration_seconds"] = total

        ids = [s["id"] for s in self.scenes]
        short = self.document["short"]
        if short.get("source_scene_id") not in ids:
            short["source_scene_id"] = ids[0]
        source = next(s for s in self.scenes if s["id"] == short["source_scene_id"])
        short["duration_seconds"] = round(
            min(float(short.get("duration_seconds") or 6.0), float(source["duration_seconds"])), 3
        )
        return self.document


def propose_scenes_from_script(
    content: str,
    existing_ids: List[str],
    width: int,
    height: int,
) -> List[dict]:
    """Build proposed scenes from script sections without touching the document."""
    sections = split_script_sections(content)
    taken = set(existing_ids)
    proposed: List[dict] = []
    counter = 1
    for index, (heading, text) in enumerate(sections, start=1):
        words = len(text.split()) or 1
        duration = max(3.0, round(words / WORDS_PER_SECOND, 1))
        while f"scene_{counter:02d}" in taken:
            counter += 1
        scene_id = f"scene_{counter:02d}"
        taken.add(scene_id)
        counter += 1
        scene = {
            "id": scene_id,
            "duration_seconds": duration,
            "image": {"type": "generated", "width": width, "height": height, "seed": 200 + index},
            "subtitle": _first_sentence(text),
        }
        if heading:
            scene["title"] = heading
        proposed.append(scene)
    return proposed
