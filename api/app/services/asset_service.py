"""Asset metadata, reconciliation, thumbnails and safe deletion.

Uploaded files remain the source of truth on disk. The ``assets`` table is an
index over them, so a missing or legacy file can always be reconciled without a
destructive migration.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Optional

from PIL import Image
from sqlalchemy.orm import Session

from ..models import Asset, Job, Project
from ..schemas import AssetOut

ALLOWED_FORMATS = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}
THUMBNAILS_SUBDIR = "thumbnails"
THUMBNAIL_SIZE = (480, 480)
ACTIVE_JOB_STATUSES = ("QUEUED", "RUNNING")

# Check-then-delete is serialized in the supported single-process deployment.
_delete_lock = threading.Lock()


class AssetError(Exception):
    """Base asset error surfaced as a 409/422 by the router."""


class AssetInUseError(AssetError):
    def __init__(self, message: str, scene_ids: Optional[list[str]] = None) -> None:
        super().__init__(message)
        self.scene_ids = scene_ids or []


class AssetNotFoundError(AssetError):
    pass


def assets_dir(projects_dir: Path, project_id: str) -> Path:
    return projects_dir / project_id / "assets"


def thumbnails_dir(projects_dir: Path, project_id: str) -> Path:
    return projects_dir / project_id / THUMBNAILS_SUBDIR


def safe_asset_name(filename: str) -> str:
    """Reject separators, traversal and empty names before touching disk."""
    if not filename or filename in {".", ".."}:
        raise AssetNotFoundError("Asset not found.")
    if "/" in filename or "\\" in filename or Path(filename).name != filename:
        raise AssetNotFoundError("Asset not found.")
    return filename


def read_image_metadata(path: Path) -> Optional[dict]:
    """Return format/dimensions for a usable image, or None when unreadable."""
    try:
        with Image.open(path) as img:
            fmt = img.format
            width, height = img.size
            img.verify()
    except Exception:  # noqa: BLE001 - any decode failure means unusable
        return None
    if fmt not in ALLOWED_FORMATS:
        return None
    return {"format": fmt, "width": width, "height": height, "size_bytes": path.stat().st_size}


def usage_for(project: Project) -> dict[str, list[str]]:
    """Map stored asset filenames to the scene ids that reference them."""
    try:
        document = json.loads(project.document_json)
    except (TypeError, ValueError):
        return {}
    usage: dict[str, list[str]] = {}
    for scene in document.get("scenes") or []:
        if not isinstance(scene, dict):
            continue
        image = scene.get("image") or {}
        if image.get("type") != "local":
            continue
        name = Path(str(image.get("path") or "")).name
        if name:
            usage.setdefault(name, []).append(str(scene.get("id") or ""))
    return usage


def reconcile(session: Session, projects_dir: Path, project_id: str) -> None:
    """Index asset files that predate the table or lost their row. Idempotent."""
    directory = assets_dir(projects_dir, project_id)
    if not directory.is_dir():
        return
    known = {row[0] for row in session.query(Asset.filename).filter(Asset.project_id == project_id)}
    added = False
    for path in sorted(directory.iterdir()):
        if not path.is_file() or path.name.startswith("."):
            continue
        if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
            continue
        if path.name in known:
            continue
        meta = read_image_metadata(path)
        if meta is None:
            continue
        session.add(
            Asset(
                project_id=project_id,
                filename=path.name,
                original_name=path.name,
                format=meta["format"],
                width=meta["width"],
                height=meta["height"],
                size_bytes=meta["size_bytes"],
            )
        )
        added = True
    if added:
        session.commit()


def asset_out(asset: Asset, projects_dir: Path, used_by: Optional[list[str]] = None) -> AssetOut:
    path = assets_dir(projects_dir, asset.project_id) / asset.filename
    return AssetOut(
        id=asset.id,
        filename=asset.filename,
        original_name=asset.original_name or asset.filename,
        format=asset.format,
        width=asset.width,
        height=asset.height,
        path=str(path),
        media_ref=f"{asset.project_id}/assets/{asset.filename}",
        size_bytes=asset.size_bytes,
        created_at=asset.created_at,
        used_by_scene_ids=used_by or [],
        missing=not path.is_file(),
    )


def _thumbnail_path(projects_dir: Path, project_id: str, filename: str) -> Path:
    return thumbnails_dir(projects_dir, project_id) / f"{safe_asset_name(filename)}.jpg"


def generate_thumbnail(projects_dir: Path, project_id: str, filename: str) -> Optional[Path]:
    """Create (or reuse) a JPEG thumbnail outside the assignable assets folder."""
    name = safe_asset_name(filename)
    source = assets_dir(projects_dir, project_id) / name
    if not source.is_file():
        return None
    thumb_dir = thumbnails_dir(projects_dir, project_id)
    thumb = _thumbnail_path(projects_dir, project_id, name)
    if thumb.is_file() and thumb.stat().st_mtime >= source.stat().st_mtime:
        return thumb
    try:
        thumb_dir.mkdir(parents=True, exist_ok=True)
        tmp = thumb_dir / f".{thumb.name}.tmp"
        with Image.open(source) as img:
            rgb = img.convert("RGB")
            rgb.thumbnail(THUMBNAIL_SIZE)
            rgb.save(tmp, "JPEG", quality=82)
        os.replace(tmp, thumb)
    except Exception:  # noqa: BLE001 - thumbnails are best effort
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    return thumb


def thumbnail_for(projects_dir: Path, project_id: str, filename: str) -> Optional[Path]:
    name = safe_asset_name(filename)
    thumb = _thumbnail_path(projects_dir, project_id, name)
    if thumb.is_file():
        return thumb
    return generate_thumbnail(projects_dir, project_id, name)


def delete_asset(session: Session, project: Project, asset: Asset, projects_dir: Path) -> None:
    """Delete an unused asset, its thumbnail and its row.

    Raises ``AssetInUseError`` when a scene references the asset or a render is
    still running, so a deleted file can never break an in-flight job.
    """
    with _delete_lock:
        scene_ids = usage_for(project).get(asset.filename, [])
        if scene_ids:
            raise AssetInUseError("Asset is assigned to scenes.", scene_ids)

        active = (
            session.query(Job)
            .filter(Job.project_id == project.id, Job.status.in_(ACTIVE_JOB_STATUSES))
            .first()
        )
        if active is not None:
            raise AssetInUseError("A render is in progress for this project.")

        name = safe_asset_name(asset.filename)
        targets = [
            assets_dir(projects_dir, project.id) / name,
            _thumbnail_path(projects_dir, project.id, name),
            # Thumbnails from earlier builds were keyed by stem; clean those too.
            thumbnails_dir(projects_dir, project.id) / f"{Path(name).stem}.jpg",
        ]
        for target in targets:
            try:
                target.unlink(missing_ok=True)
            except OSError as exc:
                raise AssetInUseError("Asset file is in use by another process.") from exc

        session.delete(asset)
        session.commit()
