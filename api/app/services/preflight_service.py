"""Production preflight: derive readiness from the actual render pipeline requirements."""

import json
from pathlib import Path

from PIL import Image

from e2mc.render.ffmpeg import get_ffmpeg, get_ffprobe
from e2mc.sources.document import Document, load_document

SUPPORTED_IMAGE_FORMATS = {"PNG", "JPEG", "WEBP"}


class PreflightResult:
    def __init__(self, ready, blocking, warnings, scenes):
        self.ready = ready
        self.blocking = blocking
        self.warnings = warnings
        self.scenes = scenes

    def to_dict(self) -> dict:
        return {
            "ready": self.ready,
            "blocking": self.blocking,
            "warnings": self.warnings,
            "scenes": self.scenes,
        }


def _check_image(path: Path) -> str | None:
    if not path.exists() or not path.is_file():
        return "Image file is missing."
    try:
        with Image.open(path) as img:
            img.verify()
        with Image.open(path) as img:
            if img.format not in SUPPORTED_IMAGE_FORMATS:
                return f"Unsupported image format: {img.format}."
    except Exception:  # noqa: BLE001 - any failure means unusable
        return "Image file is corrupt or unreadable."
    return None


def run_preflight(document: dict, project_dir: Path) -> PreflightResult:
    """Reuse the Stage 0 loader so readiness matches what rendering actually requires."""
    blocking: list[str] = []
    warnings: list[str] = []
    scenes_out: list[dict] = []

    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(document, f)
        tmp = Path(f.name)
    try:
        loaded: Document = load_document(tmp)
    except Exception as exc:  # noqa: BLE001 - invalid storyboard blocks production
        return PreflightResult(
            ready=False,
            blocking=[f"Storyboard is invalid: {exc}"],
            warnings=[],
            scenes=[],
        )
    finally:
        tmp.unlink(missing_ok=True)

    if not get_ffmpeg():
        blocking.append("FFmpeg is not available.")
    if not get_ffprobe():
        blocking.append("FFprobe is not available.")

    short_source = next((s for s in loaded.scenes if s.id == loaded.short.source_scene_id), None)
    if short_source is not None and loaded.short.duration_seconds > short_source.duration_seconds + 1e-6:
        warnings.append(
            f"Short duration ({loaded.short.duration_seconds}s) is longer than its source scene "
            f"{short_source.id} ({short_source.duration_seconds}s); it will extend beyond the scene."
        )

    assets_dir = (project_dir / "assets").resolve()
    for scene in loaded.scenes:
        issues: list[str] = []
        status = "READY"
        image = scene.image
        if image.type == "local":
            path = Path(image.path or "")
            if not path.is_absolute():
                status = "INVALID_CONFIGURATION"
                issues.append("Image path must be absolute.")
            else:
                problem = _check_image(path)
                if problem:
                    status = "MISSING_VISUAL"
                    issues.append(problem)
                try:
                    path.resolve().relative_to(assets_dir)
                except ValueError:
                    warnings.append(
                        f"Scene {scene.id} uses an image outside the project storage; re-upload it from Production."
                    )
        if not (scene.subtitle or "").strip():
            warnings.append(f"Scene {scene.id} has no subtitle.")

        for issue in issues:
            blocking.append(f"Scene {scene.id}: {issue}")
        scenes_out.append({"id": scene.id, "status": status, "issues": issues})

    return PreflightResult(
        ready=not blocking,
        blocking=blocking,
        warnings=warnings,
        scenes=scenes_out,
    )
